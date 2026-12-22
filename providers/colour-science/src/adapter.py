"""Colour provider: speaks provider-protocol@1 for 3D LUT creation, conversion, and image LUT grading."""
import io
import json
import os
import sys

import colour
import numpy as np
from PIL import Image, ImageCms, ImageOps

PROVIDER = "colour-science"


def _build_preset_lut(preset, size=17, strength=1.0):
    lut = colour.LUT3D(size=int(size), name=f"CreativeWorkshop-{preset}")
    t = lut.table.copy()
    r, g, b = t[..., 0], t[..., 1], t[..., 2]
    if preset == "warm":
        graded = np.stack([
            np.clip(r * 1.07 + 0.02, 0.0, 1.0),
            np.clip(g * 1.01 + 0.005, 0.0, 1.0),
            np.clip(b * 0.90, 0.0, 1.0),
        ], axis=-1)
    elif preset == "cool":
        graded = np.stack([
            np.clip(r * 0.91, 0.0, 1.0),
            np.clip(g * 0.99 + 0.005, 0.0, 1.0),
            np.clip(b * 1.08 + 0.02, 0.0, 1.0),
        ], axis=-1)
    elif preset == "film":
        # Gentle S-curve with slightly lifted shadows and warm highlights.
        s_curve = 0.04 + 0.92 * (3 * t * t - 2 * t * t * t) * 0.45 + 0.55 * (0.04 + 0.92 * t)
        graded = np.stack([
            np.clip(s_curve[..., 0] * 1.03, 0.0, 1.0),
            np.clip(s_curve[..., 1] * 1.00, 0.0, 1.0),
            np.clip(s_curve[..., 2] * 0.95 + 0.015, 0.0, 1.0),
        ], axis=-1)
    elif preset == "fade":
        graded = np.clip(0.08 + 0.84 * t, 0.0, 1.0)
    elif preset == "high-contrast":
        graded = np.clip((t - 0.5) * 1.32 + 0.5, 0.0, 1.0)
    elif preset == "identity":
        graded = t
    else:
        raise ValueError(f"invalid LUT preset {preset!r}")
    alpha = max(0.0, min(1.0, float(strength)))
    lut.table = np.clip((1.0 - alpha) * t + alpha * graded, 0.0, 1.0)
    return lut


def lut_create(inp, s, out_dir):
    with open(inp, encoding="utf-8") as f:
        overrides = json.load(f)
    if not isinstance(overrides, dict):
        raise ValueError("LUT spec must be a JSON object")
    preset = overrides.get("preset", s.get("preset", "warm"))
    size = overrides.get("size", s.get("size", 17))
    strength = overrides.get("strength", s.get("strength", 1.0))
    if type(size) is not int or not 2 <= size <= 65:
        raise ValueError("size must be an integer between 2 and 65")
    if type(strength) not in (int, float) or not 0 <= strength <= 1:
        raise ValueError("strength must be a number between 0 and 1")
    lut = _build_preset_lut(preset, size=size, strength=strength)
    out = os.path.join(out_dir, f"{preset}.cube")
    colour.write_LUT(lut, out)
    return {"lut": {"path": out, "format": "cube",
                    "props": {"format": "cube", "preset": preset, "size": size,
                              "bytes": os.path.getsize(out)}}}


def lut_convert(inp, s, out_dir):
    fmt = str(s.get("format", "cube")).lower()
    target_size = int(s.get("size", 0))
    lut = colour.read_LUT(inp)
    if target_size >= 2 and isinstance(lut, colour.LUT3D) and lut.size != target_size:
        grid = colour.LUT3D.linear_table(target_size, lut.domain)
        lut = colour.LUT3D(table=lut.apply(grid), name=lut.name, domain=lut.domain)
    is_3d = isinstance(lut, colour.LUT3D)
    if (fmt == "spi3d" and not is_3d) or (fmt == "spi1d" and is_3d):
        raise ValueError(f"{fmt} cannot hold a {'3D' if is_3d else '1D'} LUT: choose cube or csp")
    out = os.path.join(out_dir, f"converted.{fmt}")
    colour.write_LUT(lut, out)
    size = int(getattr(lut, "size", 0))
    return {"lut": {"path": out, "format": fmt,
                    "props": {"format": fmt, "size": size, "bytes": os.path.getsize(out)}}}


def _to_srgb(im):
    """LUTs expect sRGB values, and the result is saved without a profile, so convert a photo that has one."""
    icc = im.info.get("icc_profile")
    kind = "CMYK" if im.mode == "CMYK" else "L" if im.mode in ("1", "L", "LA") else "RGB"
    if not icc or icc[16:20] != {"CMYK": b"CMYK", "L": b"GRAY", "RGB": b"RGB "}[kind]:
        return im.convert("RGB")
    profile = ImageCms.ImageCmsProfile(io.BytesIO(icc))
    return ImageCms.profileToProfile(im.convert(kind), profile, ImageCms.createProfile("sRGB"), outputMode="RGB")


def apply_lut(inp, s, out_dir):
    lut_path = str(s.get("lut_path") or "").strip()
    preset = str(s.get("preset", "warm"))
    strength = max(0.0, min(1.0, float(s.get("strength", 1.0))))
    lut = colour.read_LUT(lut_path) if lut_path else _build_preset_lut(preset, size=17, strength=1.0)
    with Image.open(inp) as im:
        im.load()
        ImageOps.exif_transpose(im, in_place=True)
        if im.mode.startswith("I;16"):  # Pillow's convert() clips 16-bit grays to white
            im = im.convert("I").point(lambda value: (value + 128) / 257).convert("L")
        has_alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
        rgba = im.convert("RGBA") if has_alpha else None
        rgb_img = _to_srgb(im)
        arr = np.asarray(rgb_img, dtype=np.float64) / 255.0
        graded = np.clip(lut.apply(arr), 0.0, 1.0)
        mixed = np.clip((1.0 - strength) * arr + strength * graded, 0.0, 1.0)
        out_u8 = np.rint(mixed * 255.0).astype(np.uint8)
        result = Image.fromarray(out_u8, mode="RGB")
        if has_alpha:
            result = result.convert("RGBA")
            result.putalpha(rgba.getchannel("A"))
    out = os.path.join(out_dir, "graded.png")
    result.save(out, "PNG")
    return {"image": {"path": out, "format": "png",
                      "props": {"width": result.width, "height": result.height, "format": "png",
                                "preset": preset if not lut_path else os.path.basename(lut_path)}}}


HANDLERS = {
    "color.lut.create": ("spec", lut_create),
    "color.lut.convert": ("lut", lut_convert),
    "image.adjust.apply-lut": ("image", apply_lut),
}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap not in HANDLERS:
        raise LookupError(cap)
    port, fn = HANDLERS[cap]
    return {"outputs": fn(params["inputs"][port]["path"],
                          params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": getattr(colour, "__version__", "0.4.7"),
            "bindings": [f"{k}@1" for k in HANDLERS]}


METHODS = {"describe": describe, "invoke": invoke}


def _error(request_id, code, message, fix):
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32000, "message": message,
                      "data": {"code": code, "message": message, "fix": fix}}}


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        req = json.loads(line)
        rid = req.get("id")
        method = METHODS.get(req.get("method"))
        try:
            if method is None:
                resp = _error(rid, "protocol.unknown-method", f"unknown method {req.get('method')!r}", "use describe or invoke")
            else:
                resp = {"jsonrpc": "2.0", "id": rid, "result": method(req.get("params") or {})}
        except LookupError as exc:
            resp = _error(rid, "provider.unsupported", f"colour-science does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input LUT or image is valid")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
