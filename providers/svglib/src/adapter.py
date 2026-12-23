"""svglib provider: speaks provider-protocol@1 for vector SVG to PDF conversion."""
import importlib.metadata
import json
import os
import sys
import tempfile
import unicodedata

from reportlab.graphics import renderPDF
from reportlab.graphics.shapes import Group, getPointsBounds, getRectsBounds
from reportlab.graphics.transform import transformPoints
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import textobject
from reportlab.pdfgen.canvas import Canvas
from svglib.svglib import SvgRenderer, load_svg_file

PROVIDER = "svglib"


def _checked_canvas(missing):
    """Collect unsupported characters only from text drawn on this document's canvas."""
    class CheckedText(textobject.PDFTextObject):
        def _formatText(self, text):
            if isinstance(text, bytes):
                text = text.decode("utf-8")
            font = pdfmetrics.getFont(self._fontname)
            if not getattr(font, "shapable", False):  # shaped text carries a position for every character
                # Do not require a visible glyph for zero-width formatting or emoji presentation.
                text = "".join(" " if unicodedata.category(c) == "Zs" else c for c in text
                               if unicodedata.category(c) != "Cf" and not "\ufe00" <= c <= "\ufe0f")
            if font._dynamicFont:
                missing.update(c for c in text if not font.face.charToGlyph.get(ord(c))
                               and unicodedata.category(c) not in ("Cc", "Cf"))
            elif not font._multiByte:
                for c in set(text) - {"\u25a0"}:
                    (used, code), = pdfmetrics.unicode2T1(c, [font] + font.substitutionFonts)
                    if used is font._notdefFont and code == font._notdefChar:
                        missing.add(c)
            return super()._formatText(text)

    class CheckedCanvas(Canvas):
        def beginText(self, x=0, y=0, direction=None):
            return CheckedText(self, x, y, direction=direction)

    return CheckedCanvas


def _require_drawn(missing):
    if missing:
        raise ValueError(f"the PDF fonts cannot draw these characters: {''.join(sorted(missing))!r}. Choose a font-family that has them, or convert the text to paths")


def _ink_bounds(shape):
    """ReportLab's geometric bounds omit strokes, leaving a horizontal line with no height."""
    if isinstance(shape, Group):
        bounds = getRectsBounds([_ink_bounds(child) for child in shape.contents])
        if bounds is None:
            return None
        x0, y0, x1, y1 = bounds
        corners = [(x0, y0), (x0, y1), (x1, y0), (x1, y1)]
        return getPointsBounds(transformPoints(shape.transform, corners))
    bounds = shape.getBounds()
    if bounds and getattr(shape, "strokeColor", None):
        # Lines can list their endpoints in either order.
        x0, y0, x1, y1 = bounds
        pad = shape.strokeWidth / 2
        return min(x0, x1) - pad, min(y0, y1) - pad, max(x0, x1) + pad, max(y0, y1) + pad
    return bounds


def _size_to_content(drawing):
    """Fit only the missing axes, keeping any space before the artwork."""
    left, bottom, right, top = _ink_bounds(drawing) or (0, 0, 0, 0)
    # PDF coordinates point up. With no height, svglib puts the SVG origin at y=0.
    dx = 0 if drawing.width else -min(0, left)
    dy = 0 if drawing.height else -bottom
    width = drawing.width or right + dx
    height = drawing.height or max(0, top) + dy
    if width <= 0 or height <= 0:
        raise ValueError("SVG has no size and no measurable artwork. Add width and height or a viewBox.")
    drawing.translate(dx, dy)
    drawing.width, drawing.height = width, height


def convert_pdf(inp, s, out_dir):
    root = load_svg_file(inp)
    if root is None:
        raise ValueError("could not parse SVG file")
    if root.get("viewBox"):
        # svglib has nothing to take a percentage of, so "100%" becomes 100px; let the viewBox set the size
        for name in ("width", "height"):
            if root.get(name, "").strip().endswith("%"):
                del root.attrib[name]
    drawing = SvgRenderer(inp).render(root)
    if not (drawing.width and drawing.height):
        _size_to_content(drawing)
    out = os.path.join(out_dir, "vector.pdf")
    missing = set()
    with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        staged = os.path.join(tmp, "document.pdf")
        renderPDF.drawToFile(drawing, staged, canvasMaker=_checked_canvas(missing))
        _require_drawn(missing)
        os.replace(staged, out)
    return {"document": {"path": out, "format": "pdf",
                         "props": {"format": "pdf", "width": round(float(drawing.width), 2),
                                   "height": round(float(drawing.height), 2),
                                   "bytes": os.path.getsize(out)}}}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap != "vector.convert.pdf":
        raise LookupError(cap)
    return {"outputs": convert_pdf(params["inputs"]["vector"]["path"],
                                   params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    try:
        ver = importlib.metadata.version("svglib")
    except Exception:
        ver = "2.6.0"
    return {"provider": PROVIDER, "upstream_version": ver,
            "bindings": ["vector.convert.pdf@1"]}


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
            resp = _error(rid, "provider.unsupported", f"svglib does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a valid SVG")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
