"""ImageHash provider: speaks provider-protocol@1 for perceptual image hashing."""
import json
import os
import sys

import imagehash
from PIL import Image, ImageOps

PROVIDER = "imagehash"


def _to_8bit(image):
    """Scale 16-bit grays to 8-bit; Pillow's own convert() clips them to white."""
    if not image.mode.startswith("I;16"):
        return image
    samples = image.convert("I")
    transparent = samples.info.pop("transparency", None)
    image = samples.point(lambda value: (value + 128) / 257).convert("L")
    if transparent is not None:
        alpha = [255] * 65536
        alpha[transparent] = 0
        image.putalpha(samples.point(alpha, "L"))
    return image


def perceptual_hash(inp, s, out_dir):
    size = int(s.get("hash_size", 8))
    if size not in (4, 8, 16, 32):
        raise ValueError("hash_size must be 4, 8, 16 or 32 for wavelet hashing")
    with Image.open(inp) as im:
        im.load()
        im = _to_8bit(ImageOps.exif_transpose(im))      # hash a photo the way viewers show it
        if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
            # hashing drops alpha, so flatten onto grey to keep black and white artwork visible
            rgba = im.convert("RGBA")
            im = Image.alpha_composite(Image.new("RGBA", rgba.size, (128, 128, 128, 255)), rgba)
        data = {
            "hash_size": size,
            "phash": str(imagehash.phash(im, hash_size=size)),
            "dhash": str(imagehash.dhash(im, hash_size=size)),
            "ahash": str(imagehash.average_hash(im, hash_size=size)),
            "whash": str(imagehash.whash(im, hash_size=size)),
        }
    out = os.path.join(out_dir, "hashes.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return {"hashes": {"path": out, "format": "json", "props": data}}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap != "image.analyze.perceptual-hash":
        raise LookupError(cap)
    return {"outputs": perceptual_hash(params["inputs"]["image"]["path"],
                                       params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": getattr(imagehash, "__version__", "5.0.3"),
            "bindings": ["image.analyze.perceptual-hash@1"]}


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
            resp = _error(rid, "provider.unsupported", f"imagehash does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a valid image")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
