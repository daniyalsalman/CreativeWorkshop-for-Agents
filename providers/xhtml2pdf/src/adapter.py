"""xhtml2pdf provider: speaks provider-protocol@1 for HTML and CSS to PDF conversion."""
import importlib.metadata
import json
import logging
import os
import sys
import tempfile
import threading
import unicodedata

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import textobject
from xhtml2pdf import pisa, xhtml2pdf_reportlab

logging.getLogger("xhtml2pdf").setLevel(logging.ERROR)

PROVIDER = "xhtml2pdf"


# xhtml2pdf selects its printed-page canvas internally. Limit the override to one build.
_RENDER_LOCK = threading.RLock()
_MARKED_CANVAS = xhtml2pdf_reportlab.MarkedCanvas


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

    class CheckedCanvas(_MARKED_CANVAS):
        def beginText(self, x=0, y=0, direction=None):
            return CheckedText(self, x, y, direction=direction)

    return CheckedCanvas


def _require_drawn(missing):
    if missing:
        raise ValueError(f"the PDF fonts cannot draw these characters: {''.join(sorted(missing))!r}. Remove them, or embed a font that has them with @font-face and a data:font/ttf URL")


def html_to_pdf(inp, s, out_dir):
    enc = str(s.get("encoding", "utf-8")).strip() or "utf-8"
    try:
        with open(inp, encoding=enc, errors="replace") as f:
            html_text = f.read()
    except LookupError:  # would otherwise be reported as an unimplemented capability
        raise ValueError(f"unknown encoding {enc!r}, use a name such as utf-8, utf-16 or latin-1") from None
    out = os.path.join(out_dir, "document.pdf")
    missing = set()
    with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        staged = os.path.join(tmp, "document.pdf")
        with open(staged, "wb") as dst, _RENDER_LOCK:
            original = xhtml2pdf_reportlab.MarkedCanvas
            try:
                xhtml2pdf_reportlab.MarkedCanvas = _checked_canvas(missing)
                status = pisa.CreatePDF(html_text, dest=dst, encoding=enc)
            finally:
                xhtml2pdf_reportlab.MarkedCanvas = original
        if status.err:
            raise RuntimeError(f"HTML to PDF rendering reported {status.err} error(s)")
        _require_drawn(missing)
        os.replace(staged, out)
    return {"document": {"path": out, "format": "pdf",
                         "props": {"format": "pdf", "bytes": os.path.getsize(out)}}}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap != "document.convert.html-to-pdf":
        raise LookupError(cap)
    return {"outputs": html_to_pdf(params["inputs"]["document"]["path"],
                                   params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    try:
        ver = importlib.metadata.version("xhtml2pdf")
    except Exception:
        ver = "0.2.29"
    return {"provider": PROVIDER, "upstream_version": ver,
            "bindings": ["document.convert.html-to-pdf@1"]}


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
            resp = _error(rid, "provider.unsupported", f"xhtml2pdf does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is valid HTML")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
