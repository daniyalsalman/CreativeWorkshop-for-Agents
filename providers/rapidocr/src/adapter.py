"""rapidocr provider: offline image OCR and searchable PDF generation using PP-OCRv4 ONNX."""
import json
import os
import sys

import fitz
import numpy as np
from PIL import ExifTags, Image, ImageOps
from rapidocr_onnxruntime import RapidOCR

_OCR = None


def _engine():
    global _OCR
    if _OCR is None:
        _OCR = RapidOCR()
    return _OCR


def _load(path):
    """Hand the engine what it misreads as an upright 8-bit image.

    It ignores the EXIF orientation tag, so boxes would not fit what viewers show, reads CMYK as RGBA,
    and clips 16-bit grey to white.
    """
    with Image.open(path) as im:
        tagged = im.getexif().get(ExifTags.Base.Orientation, 1) != 1
        if tagged:
            im = ImageOps.exif_transpose(im)
        if im.mode == "CMYK":
            return im.convert("RGB")
        if im.mode.startswith("I;16"):
            return Image.fromarray((np.asarray(im) >> 8).astype(np.uint8))
        return im if tagged else path


def _run_ocr(image_input, min_confidence):
    result, _ = _engine()(image_input)
    items = []
    if not result:
        return items
    for box, text, score in result:
        conf = float(score)
        if conf < min_confidence:
            continue
        pts = [[round(float(x), 1), round(float(y), 1)] for x, y in box]
        items.append({"text": str(text), "confidence": round(conf, 4), "box": pts})
    return items


def invoke(params):
    cap = params["capability"]
    s = params.get("settings") or {}
    out_dir = params["output_dir"]

    if cap == "image.analyze.text@1":
        src = params["inputs"]["image"]["path"]
        fmt = str(s.get("format", "json")).lower()
        min_conf = float(s.get("min_confidence", 0.2))
        items = _run_ocr(_load(src), min_conf)
        full_text = "\n".join(item["text"] for item in items)
        if fmt == "txt":
            out = os.path.join(out_dir, "ocr.txt")
            with open(out, "w", encoding="utf-8", newline="\n") as f:
                f.write(full_text + ("\n" if full_text else ""))
            return {"outputs": {"result": {"path": out, "format": "txt",
                                           "props": {"lines": len(items), "characters": len(full_text)}}}}
        out = os.path.join(out_dir, "ocr.json")
        payload = {"text": full_text, "lines": items, "line_count": len(items)}
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        return {"outputs": {"result": {"path": out, "format": "json",
                                       "props": {"lines": len(items), "characters": len(full_text)}}}}

    if cap == "document.ocr.searchable-pdf@1":
        src = params["inputs"]["document"]["path"]
        dpi = int(s.get("dpi", 200))
        min_conf = float(s.get("min_confidence", 0.2))
        doc = fitz.open(src)
        total_lines = 0
        try:
            scale = 72.0 / float(dpi)
            for page in doc:
                pix = page.get_pixmap(dpi=dpi, alpha=False)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                items = _run_ocr(arr, min_conf)
                for item in items:
                    pts = item["box"]
                    xs = [p[0] for p in pts]
                    ys = [p[1] for p in pts]
                    x0 = min(xs) * scale
                    y1 = max(ys) * scale
                    box_h = max(4.0, (max(ys) - min(ys)) * scale)
                    # OCR boxes are in the displayed page; insert_text wants unrotated coordinates.
                    page.insert_text(
                        fitz.Point(x0, y1) * page.derotation_matrix,
                        item["text"],
                        rotate=page.rotation,
                        # Helvetica stores anything beyond Latin-1 as dots.
                        fontname="helv" if all(ord(c) < 256 for c in item["text"]) else "china-s",
                        fontsize=max(4.0, min(72.0, box_h * 0.85)),
                        render_mode=3,
                    )
                    total_lines += 1
            out = os.path.join(out_dir, "searchable.pdf")
            pages = len(doc)
            doc.save(out, deflate=True, garbage=3)
        finally:
            doc.close()
        return {"outputs": {"document": {"path": out, "format": "pdf",
                                         "props": {"pages": pages, "ocr_lines": total_lines}}}}

    raise ValueError(f"unsupported capability: {cap}")


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        req = json.loads(line)
        rid = req.get("id")
        try:
            method = req.get("method")
            if method == "describe":
                res = {"provider": 'rapidocr', "upstream_version": '1.4.4', "bindings": ['image.analyze.text@1', 'document.ocr.searchable-pdf@1']}
            elif method == "invoke":
                res = invoke(req.get("params") or {})
            elif method == "shutdown":
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"ok": True}}) + "\n")
                sys.stdout.flush()
                return
            else:
                raise ValueError(f"unknown method: {method}")
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": res}) + "\n")
        except Exception as exc:
            err = {"code": -32000, "message": str(exc),
                   "data": {"code": "rapidocr.failed", "message": str(exc), "fix": ""}}
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "error": err}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
