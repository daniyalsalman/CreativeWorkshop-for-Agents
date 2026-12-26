"""ThorVG provider: speaks provider-protocol@1 and renders Lottie animations to frames."""
import io
import json
import os
import sys
import tempfile
import zipfile

import thorvg_python as tvg
from PIL import Image, ImageColor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lottie_file  # noqa: E402
from lottie_file import Stop  # noqa: E402

PROVIDER = "thorvg"
MOST_PIXELS = 8192 * 8192
LONGEST = 60 * 60       # seconds


def render_frames(path, settings, out_dir):
    background = _background(settings["background"])
    lottie, pictures = lottie_file.read(path)
    fps, width = settings["fps"], settings["width"] or max(1, round(lottie["w"]))
    height = max(1, round(lottie["h"] * (width / lottie["w"] if settings["width"] else 1)))
    seconds = (lottie["op"] - lottie["ip"]) / lottie["fr"]
    if width * height > MOST_PIXELS or seconds > LONGEST:
        raise Stop("animation.too-large", f"at {width} by {height} pixels and {seconds:.0f} seconds this is too much to draw",
                   "choose a smaller width; an animation longer than an hour is probably damaged")
    count = max(1, round(seconds * fps))
    out, seen = os.path.join(out_dir, "frames.zip"), False
    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        staged = os.path.join(work, "frames.zip")
        with zipfile.ZipFile(staged, "w") as archive:      # PNG is compressed already
            for number, frame in enumerate(_draw(lottie, pictures, width, height, count, lottie["fr"] / fps), 1):
                seen = seen or frame.getbbox() is not None
                if background:
                    frame = Image.alpha_composite(Image.new("RGBA", frame.size, background), frame)
                data = io.BytesIO()
                frame.save(data, "PNG", compress_level=3)
                archive.writestr(zipfile.ZipInfo(f"frame_{number:05d}.png"), data.getvalue())
        if not seen:
            raise Stop("animation.nothing-drawn", "nothing in the animation was visible in any frame",
                       "check in a Lottie player that it shows something, and export it again")
        os.replace(staged, out)
    return {"frames": {"path": out, "format": "zip", "props": {
        "frames": count, "fps": fps, "width": width, "height": height, "duration_sec": round(seconds, 3)}}}


def _background(value):
    if value.strip().lower() == "transparent":
        return None
    try:
        return ImageColor.getcolor(value.strip(), "RGBA")
    except ValueError:
        raise Stop("settings.unknown-color", f"{value!r} is not a colour",
                   "use a hex colour such as #ffffff, or transparent") from None


def _draw(lottie, pictures, width, height, count, step):
    """Yield the animation as pictures, moving on by a step of its own frames each time."""
    engine = tvg.Engine()
    _check(engine.init(threads=0))
    _check_pictures(engine, pictures)
    animation, canvas = tvg.LottieAnimation(engine), tvg.SwCanvas(engine)
    picture = animation.get_picture()
    lottie = {**lottie, "op": lottie["op"] + 1}     # ThorVG stands still during the last frame, so let that be a spare one
    _check(picture.load_data(json.dumps(lottie).encode(), "lottie", None, copy=True))
    _check(picture.set_size(width, height))
    _check(canvas.set_target(width, height, cs=tvg.Colorspace.ABGR8888S))
    _check(canvas.add(picture))
    for index in range(count):
        animation.set_frame(index * step)       # answers with an error when it is on that frame already
        _check(canvas.update())
        _check(canvas.draw(True))
        _check(canvas.sync())
        yield canvas.get_pillow()


def _check_pictures(engine, pictures):
    """ThorVG leaves out a picture it cannot read without a word, so let it try each one first."""
    unreadable = [name for name, data in pictures
                  if tvg.Picture(engine).load_data(data, "", None, copy=True) != tvg.Result.SUCCESS]
    if unreadable:
        raise Stop("animation.unreadable-picture", f"pictures in the animation are damaged or of an unknown kind: {', '.join(unreadable)}",
                   "export it again with its images as PNG or JPEG")


def _check(result):
    if result != tvg.Result.SUCCESS:
        raise RuntimeError(f"ThorVG could not draw the animation: {result.name}")


HANDLERS = {"animation.render.frames": render_frames}


def invoke(params):
    capability = params["capability"].split("@")[0]
    if capability not in HANDLERS:
        raise Stop("provider.unsupported", f"ThorVG does not implement {capability}", "check machine.yaml bindings")
    return {"outputs": HANDLERS[capability](params["inputs"]["animation"]["path"], params["settings"], params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": tvg.__version__,
            "bindings": [f"{name}@1" for name in HANDLERS]}


METHODS = {"describe": describe, "invoke": invoke}


def _error(request_id, code, message, fix, rpc_code=-32000):
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": rpc_code, "message": message, "data": {"code": code, "message": message, "fix": fix}}}


def _reply(line):
    try:
        request = json.loads(line)
    except (ValueError, RecursionError):
        return _error(None, "protocol.parse-error", "invalid JSON", "send one JSON object per line", -32700)
    request_id = request.get("id") if isinstance(request, dict) else None
    if not isinstance(request, dict) or not isinstance(request.get("method"), str):
        return _error(request_id, "protocol.invalid-request", "missing or invalid method",
                      "send a JSON object with a method name", -32600)
    method = METHODS.get(request["method"])
    if method is None:
        return _error(request_id, "protocol.unknown-method", f"unknown method {request['method']!r}",
                      "use describe or invoke", -32601)
    try:
        return {"jsonrpc": "2.0", "id": request_id, "result": method(request.get("params") or {})}
    except Stop as exc:
        return _error(request_id, exc.code, str(exc), exc.fix)
    except Exception as exc:
        return _error(request_id, "provider.failed", f"{type(exc).__name__}: {exc}",
                      "check that the input is a Lottie animation")


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        sys.stdout.write(json.dumps(_reply(line)) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
