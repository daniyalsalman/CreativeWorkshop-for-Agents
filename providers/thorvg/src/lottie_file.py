"""Read a Lottie animation and make sure it carries everything it shows.

ThorVG leaves out pictures and letters it cannot find and still reports success, so they are looked for here first.
"""
import base64
import binascii
import json
import math
import os
import urllib.parse
import posixpath
import unicodedata
import zipfile

SCENE, PICTURE, TEXT, VIDEO = 0, 2, 5, 9        # layer types
DAMAGED = (AttributeError, KeyError, IndexError, TypeError, ValueError, OverflowError, RecursionError, zipfile.BadZipFile)


class Stop(Exception):
    """A problem the person can solve."""

    def __init__(self, code, message, fix):
        super().__init__(message)
        self.code, self.fix = code, fix


def read(path):
    """Return the animation and the bytes of each picture used by its visible layers."""
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as package:
                lottie, pictures = _unpack(package)
        else:
            with open(path, encoding="utf-8-sig") as f:
                lottie, pictures = json.load(f), {}
        size_and_time = [lottie[key] for key in ("ip", "op", "fr", "w", "h")]
        if not all(map(math.isfinite, size_and_time)) or lottie["op"] <= lottie["ip"] or min(size_and_time[2:]) <= 0:
            raise ValueError("it has no size or no length")
        layers = _shown_layers(lottie)
        embedded = _embed_pictures(lottie, layers, pictures)
        _check_letters(lottie, layers)
    except DAMAGED:
        raise Stop("animation.unreadable", "this is not a Lottie animation, or it is damaged",
                   "export it again as Lottie JSON or .lottie") from None
    return lottie, embedded


def _unpack(package):
    """The animation a .lottie file starts with, and its pictures by name. Version 2 shortened the folder names."""
    manifest = json.loads(package.read("manifest.json"))
    first = manifest.get("activeAnimationId") or manifest.get("initial", {}).get("animation") or manifest["animations"][0]["id"]
    files = {name: posixpath.split(name) for name in package.namelist()}
    animation = next((name for name, (folder, file) in files.items()
                      if folder in ("animations", "a") and file == f"{first}.json"), None)
    if animation is None:
        raise KeyError(first)
    pictures = {file: package.read(name) for name, (folder, file) in files.items() if folder in ("images", "i") and file}
    return json.loads(package.read(animation)), pictures


def _shown_layers(lottie):
    """Every layer that is shown, including those of the scenes that layers show in turn."""
    assets = {asset["id"]: asset for asset in lottie.get("assets", []) if "id" in asset}
    found, done = [], set()

    def visit(layers, inside):
        for layer in layers:
            if layer.get("hd"):
                continue
            found.append(layer)
            part = layer.get("refId")
            if layer["ty"] == VIDEO:
                raise Stop("animation.unsupported-video", "the animation has a video inside it, which cannot be drawn",
                           "remove the video layer, or export it as pictures")
            if layer["ty"] in (SCENE, PICTURE) and part not in assets:
                raise Stop("animation.missing-parts", f"a layer shows {part!r}, which is not in the file", "export the animation again")
            if layer["ty"] == SCENE:
                if part in inside:
                    raise ValueError(f"the scene {part!r} contains itself")
                if part not in done:
                    done.add(part)
                    visit(assets[part]["layers"], inside | {part})

    visit(lottie["layers"], frozenset())
    return found


def _embed_pictures(lottie, layers, pictures):
    used = {layer["refId"] for layer in layers if layer["ty"] == PICTURE}
    missing, embedded = [], []
    for asset in lottie.get("assets", []):
        if asset.get("id") not in used:
            continue
        name = posixpath.basename(asset["p"])
        if name in pictures:
            data = pictures[name]
            mime = "image/" + os.path.splitext(name)[1].lstrip(".").lower().replace("jpg", "jpeg")
        elif asset["p"].startswith("data:"):
            head, _, payload = asset["p"].partition(",")
            mime = head[5:].split(";")[0]
            try:
                data = urllib.parse.unquote_to_bytes(payload)
                if head.lower().endswith(";base64"):
                    data = base64.b64decode(data)
            except binascii.Error:
                data = b""
        else:
            missing.append(name)
            continue
        # ThorVG can read the raw picture yet omit it from the scene unless the URI is canonical.
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif data.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        asset["p"] = f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
        embedded.append((asset["id"], data))
        asset["e"] = 1      # ThorVG skips an embedded picture that is not marked as one
    if missing:
        raise Stop("animation.missing-pictures", f"the animation needs pictures that are not in the file: {', '.join(missing)}",
                   "export it again with its images included, or as .lottie")
    return embedded


def _check_letters(lottie, layers):
    """Text is drawn from the letter shapes in the file, so each letter it uses must be there."""
    fonts = {font["fName"]: (font["fFamily"], font.get("fStyle")) for font in (lottie.get("fonts") or {}).get("list", [])}
    embedded = {(glyph["fFamily"], glyph.get("style"), glyph["ch"]) for glyph in lottie.get("chars") or []}
    missing = set()
    for layer in layers:
        if layer["ty"] == TEXT:
            for words in (key["s"] for key in layer["t"]["d"]["k"]):
                family, style = fonts.get(words["f"], (words["f"], None))
                if any((family, style, char) not in embedded for char in words["t"] if _is_drawn(char)):
                    missing.add(family)
    if missing:
        raise Stop("animation.missing-font", f"the animation has text in a font that is not in the file: {', '.join(sorted(missing))}",
                   "export it again with glyphs included, or turn the text into shapes first")


def _is_drawn(char):
    """Line breaks, invisible joiners and variation selectors have no shape of their own. Private icons do."""
    return not (char.isspace() or unicodedata.category(char) in ("Cc", "Cf") or "\ufe00" <= char <= "\ufe0f")
