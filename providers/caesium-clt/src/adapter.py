"""caesium-clt provider: speaks provider-protocol@1 via the single prebuilt caesiumclt binary."""
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import zlib

PROVIDER = "caesium-clt"


def _bin():
    name = "caesiumclt.exe" if os.name == "nt" else "caesiumclt"
    bin_dir = os.environ.get("CW_BIN_DIR") or os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "bin")
    exe = os.path.join(bin_dir, name)
    if not os.path.isfile(exe):
        exe = shutil.which(name) or exe
    return exe


def _version():
    proc = subprocess.run([_bin(), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"(\d+\.\d+\.\d+)", proc.stdout or proc.stderr or "")
    return m.group(1) if m else "1.5.0"


def _png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", head[16:24])
    return None


def _chunks(data):
    """Split a PNG or WebP file into its chunks, each a (name, whole chunk) pair."""
    png = data[:8] == b"\x89PNG\r\n\x1a\n"
    if not png and (data[:4] != b"RIFF" or data[8:12] != b"WEBP"):
        return []
    found, at = [], 8 if png else 12
    while at + 8 <= len(data):
        if png:
            size, name = struct.unpack_from(">I4s", data, at)
            end = at + 12 + size
        else:
            name, size = struct.unpack_from("<4sI", data, at)
            end = at + 8 + size + size % 2
        if end > len(data):
            raise ValueError("truncated image chunk")
        found.append((name, data[at:end]))
        at = end
    return found


def _profile_chunk(path):
    """The colour profile caesium drops from PNG and WebP. JPEG keeps its own."""
    with open(path, "rb") as f:
        header = f.read(12)
        if header[:8] == b"\x89PNG\r\n\x1a\n":
            wanted = b"iCCP"
        elif header[:4] == b"RIFF" and header[8:] == b"WEBP":
            wanted = b"ICCP"
        else:
            return b""
        f.seek(0)
        return next((chunk for name, chunk in _chunks(f.read()) if name == wanted), b"")


def _png_space(profile):
    """Only the first 20 uncompressed bytes are needed to read the ICC colour space."""
    name, _, payload = profile[8:-4].partition(b"\0")
    if 1 <= len(name) <= 79 and payload.startswith(b"\0"):
        try:
            header = zlib.decompressobj().decompress(payload[1:], 20)
        except zlib.error as exc:
            raise ValueError("invalid PNG colour profile") from exc
        if len(header) == 20:
            return header[16:20]
    raise ValueError("invalid PNG colour profile")


def _restore_profile(path, profile):
    """Put the colour profile back, or wide-gamut photos look dull. The compressed pixels are not touched.

    caesium also misplaces a profile it was told to keep in a transparent or animated WebP, which makes the file
    unreadable, and does not announce the metadata it kept, so the WebP header is always written anew.
    """
    if not profile and not path.lower().endswith(".webp"):
        return
    with open(path, "rb") as f:
        data = f.read()
    chunks = [(name, chunk) for name, chunk in _chunks(data) if name not in (b"iCCP", b"ICCP")]
    if not chunks:
        return
    name, first = chunks[0]
    if name == b"IHDR":
        if not profile:
            return
        space = _png_space(profile)
        if space != (b"GRAY" if first[17] in (0, 4) else b"RGB "):  # reduced to gray, which an RGB profile cannot describe
            return
        data = data[:8] + first + profile + b"".join(chunk for _, chunk in chunks[1:])
    else:
        kept = dict(chunks)
        if name == b"VP8X":
            size, alpha = first[12:18], first[8] >> 4 & 1
        elif not profile:                           # a plain WebP holds nothing but the picture
            return
        else:
            if name == b"VP8L":
                bits = struct.unpack_from("<I", first, 9)[0]
                width, height = bits & 0x3FFF, bits >> 14 & 0x3FFF
            else:
                width, height = ((side & 0x3FFF) - 1 for side in struct.unpack_from("<HH", first, 14))
            size, alpha = width.to_bytes(3, "little") + height.to_bytes(3, "little"), 0
        alpha |= b"ALPH" in kept or b"VP8L" in kept and kept[b"VP8L"][12] >> 4 & 1
        flags = (bool(profile) << 5 | alpha << 4 | (b"EXIF" in kept) << 3 | (b"XMP " in kept) << 2
                 | (b"ANIM" in kept) << 1)
        body = (b"WEBPVP8X" + struct.pack("<II", 10, flags) + size + profile
                + b"".join(chunk for name, chunk in chunks if name != b"VP8X"))
        data = b"RIFF" + struct.pack("<I", len(body)) + body
    with open(path, "wb") as f:
        f.write(data)


def _run_compress(inp, args, out_dir, max_size=0):
    stage = os.path.join(out_dir, "_stage")
    os.makedirs(stage, exist_ok=True)
    proc = subprocess.run([_bin(), "--json"] + args + ["-o", stage, inp],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip()
        if "Unable to compute the base path for the files." in msg:
            if os.path.getsize(inp) == 0:
                raise RuntimeError("input file is empty (0 bytes)")
            raise RuntimeError("could not read the input image. Check for damage or try a PNG or JPEG file.")
        raise RuntimeError(f"caesiumclt failed (exit {proc.returncode}): {msg[-400:]}")
    # A decoder error can still exit zero. Only skipped files can safely reuse the input.
    report = json.loads(proc.stdout)
    for item in report["files"]:
        if item["status"] == "error":
            raise RuntimeError(f"caesiumclt failed: {item['message']}")
    files = [os.path.join(stage, f) for f in sorted(os.listdir(stage)) if os.path.isfile(os.path.join(stage, f))]
    try:
        if not files and not report["summary"]["skipped"]:
            raise RuntimeError("caesiumclt produced no output image")
        src = files[0] if files else inp
        if files:
            _restore_profile(src, _profile_chunk(inp))
        # The encoder can return its smallest image even when it misses the target.
        if max_size and os.path.getsize(src) > max_size:
            raise ValueError(f"cannot fit the image within {max_size} bytes. Increase max_size or resize it first")
        ext = os.path.splitext(src)[1].lower().lstrip(".") or "png"
        out = os.path.join(out_dir, f"compressed.{ext}")
        if files:
            shutil.move(src, out)
        else:
            shutil.copyfile(inp, out)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    fmt = "jpeg" if ext == "jpg" else ext
    before = os.path.getsize(inp)
    after = os.path.getsize(out)
    props = {
        "format": fmt,
        "bytes_before": before,
        "bytes_after": after,
        "saved_percent": round((1.0 - after / max(1, before)) * 100.0, 2),
    }
    if fmt == "png":
        sz = _png_size(out)
        if sz:
            props["width"], props["height"] = sz
    return {"image": {"path": out, "format": fmt, "props": props}}


def compress_lossy(inp, s, out_dir):
    quality = int(s.get("quality", 78))
    max_size = int(s.get("max_size", 0))
    if max_size > 0:                    # leave room for the profile that is put back, and its WebP header
        profile = _profile_chunk(inp)
        args = ["--max-size", str(max(1, max_size - len(profile) - 18) if profile else max_size)]
    else:
        args = ["-q", str(quality)]
    args.append("--exif" if s.get("keep_metadata", False) else "--keep-orientation")
    return _run_compress(inp, args, out_dir, max_size)


def compress_optimize(inp, s, out_dir):
    args = ["--lossless"]
    args.append("--exif" if s.get("keep_metadata", False) else "--keep-orientation")
    return _run_compress(inp, args, out_dir)


def animated_optimize(inp, s, out_dir):
    args = ["--lossless"] if s.get("lossless", False) else ["-q", str(int(s.get("quality", 80)))]
    return _run_compress(inp, args, out_dir)


HANDLERS = {
    "image.compress.lossy": compress_lossy,
    "image.compress.optimize": compress_optimize,
    "image.animated.optimize": animated_optimize,
}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap not in HANDLERS:
        raise LookupError(cap)
    return {"outputs": HANDLERS[cap](params["inputs"]["image"]["path"],
                                     params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": _version(),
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
            resp = _error(rid, "provider.unsupported", f"caesium-clt does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a supported image")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
