"""xhtml2pdf provider: speaks provider-protocol@1 for HTML and CSS to PDF conversion."""
import base64
import importlib.metadata
import io
import json
import logging
import os
import re
import sys
import tempfile
import threading
import unicodedata
from urllib.parse import urlsplit

from PIL import Image
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import textobject
from xhtml2pdf import context, files, parser, pisa, tags, xhtml2pdf_reportlab
from xhtml2pdf.config.resources import ResourceAccessPolicy
from xhtml2pdf.util import getSize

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


class MissingResource(ValueError):
    """The PDF would lose an image or styling that the page uses."""


def _is_required(uri):
    if not uri or uri.startswith("#"):
        return False
    link = urlsplit(uri)
    # A font has a fallback, and characters the fallback cannot draw are refused separately.
    return link.hostname != "fonts.googleapis.com" and not link.path.lower().endswith(
        (".ttf", ".otf", ".ttc", ".woff", ".woff2", ".eot", ".pfb"))


def _checked_files(unloaded):
    """Collect the files a page uses that could not be loaded. The renderer only logs them."""
    def get_file(uri, *args, **kwargs):
        uri = str(uri).strip()
        if uri[:5].lower() == "data:":
            uri = "data:" + uri[5:]     # the renderer knows only the lowercase spelling
        file = files.getFile(uri, *args, **kwargs)
        load = file.instance.get_data

        def get_data():
            data = load()
            if data is None and _is_required(uri):
                unloaded[uri] = None
            return data

        file.instance.get_data = get_data
        return file

    return get_file


def _href(node):
    return node.getAttribute("href") or node.getAttribute("xlink:href")


def _svg_tag(undrawn):
    """Draws <svg> elements as the images they would be in files of their own. The renderer only prints their labels."""
    shared = {}

    def complete(svg, c):
        """Bring in what the drawing uses from the rest of the page."""
        page = svg.ownerDocument
        svg.setAttribute("xmlns", "http://www.w3.org/2000/svg")
        svg.setAttribute("xmlns:xlink", "http://www.w3.org/1999/xlink")
        styles = "".join(child.data for style in page.getElementsByTagName("style")
                         for child in style.childNodes if child.nodeType == child.TEXT_NODE)
        if styles:
            style = page.createElement("style")
            style.appendChild(page.createTextNode(styles))
            svg.insertBefore(style, svg.firstChild)
        own = {node.getAttribute("id") for node in svg.getElementsByTagName("*")}
        uses = svg.getElementsByTagName("use")
        while uses:
            link = _href(uses.pop())
            target = shared.get(link[1:]) if link.startswith("#") else None
            if link[1:] in own:
                continue
            if target is None:
                undrawn.add(f"<use> {link}")
                return False
                continue
            defs = page.createElement("defs")
            defs.appendChild(target.cloneNode(True))
            svg.insertBefore(defs, svg.firstChild)
            own.update(node.getAttribute("id") for node in defs.getElementsByTagName("*"))
            uses += defs.getElementsByTagName("use")
        for image in svg.getElementsByTagName("image"):
            data = c.getFile(_href(image)).getData()
            if not data:
                image.parentNode.removeChild(image)
            else:
                png = io.BytesIO()
                with Image.open(io.BytesIO(data)) as im:
                    im.convert("RGBA").save(png, "PNG")
                image.setAttribute("xlink:href", "data:image/png;base64," + base64.b64encode(png.getvalue()).decode())
                if image.hasAttribute("href"):
                    image.removeAttribute("href")

        return True

    class InlineSvg(tags.pisaTag):
        def start(self, c):
            svg = self.node
            if not shared:
                shared.update((node.getAttribute("id"), node.cloneNode(True)) for drawing in svg.ownerDocument.getElementsByTagName("svg")
                              for node in drawing.getElementsByTagName("*") if node.hasAttribute("id"))
            # A zero-size drawing only holds definitions for others.
            if "0" not in (svg.getAttribute("width").strip(), svg.getAttribute("height").strip()):
                self.draw(svg, c)
            while svg.firstChild:       # its labels are not page text
                svg.removeChild(svg.firstChild)

        def draw(self, svg, c):
            if svg.getElementsByTagName("foreignObject"):       # HTML inside a drawing
                undrawn.add("<foreignObject>")
                return
            try:
                if not complete(svg, c):
                    return
                color = c.frag.textColor.hexval().replace("0x", "#") if c.frag.textColor else "#000000"
                # Replace paint values only. Labels and IDs may literally contain "currentColor".
                paint = re.compile(r"((?:^|[;{])\s*(?:fill|stroke|stop-color|color)\s*:)\s*currentcolor\b", re.I)
                for node in [svg, *svg.getElementsByTagName("*")]:
                    for attr in ("fill", "stroke", "color", "stop-color"):
                        if node.getAttribute(attr).strip().lower() == "currentcolor":
                            node.setAttribute(attr, color)
                    if node.hasAttribute("style"):
                        node.setAttribute("style", paint.sub(r"\g<1>" + color, node.getAttribute("style")))
                    if node.tagName == "style":
                        for child in node.childNodes:
                            if child.nodeType == child.TEXT_NODE:
                                child.data = paint.sub(r"\g<1>" + color, child.data)
                data = svg.toxml().encode("utf-8")
                drawing = xhtml2pdf_reportlab.svg2rlg(io.BytesIO(data), resolve_entities=False)
                if drawing is None:
                    raise ValueError("unreadable drawing")
            except Exception:
                undrawn.add("<svg>")
                return
            if not drawing.width or not drawing.height:
                return
            # The renderer would size the drawing by its contents and distort it.
            width, height = (getSize(size or 0) for size in (c.frag.width, c.frag.height))
            if not width and not height:    # percentages count as unset
                width = drawing.width
            c.frag.width = width or height * drawing.width / drawing.height
            c.frag.height = height or width * drawing.height / drawing.width
            source = c.getFile("data:image/svg+xml;base64," + base64.b64encode(data).decode())
            tags.pisaTagIMG(svg, parser.AttrContainer(src=source, align=None, width=None, height=None)).start(c)

    return InlineSvg


def _undrawn_tag(undrawn):
    """Stands in for elements the renderer skips. It is only created for those the page displays."""
    class Undrawn(tags.pisaTag):
        def start(self, _context):
            undrawn.add(f"<{self.node.tagName}>")

    return Undrawn


def _require_resources(missing, undrawn, log):
    if undrawn:
        raise MissingResource(f"conversion stopped because these elements would be missing from the PDF: {', '.join(sorted(undrawn))}")
    if missing:
        names = ", ".join(uri if len(uri) <= 100 else uri[:97] + "..." for uri in list(missing)[:5])
        more = f" and {len(missing) - 5} more" if len(missing) > 5 else ""
        raise MissingResource(f"conversion stopped because these files could not be loaded and would be missing from the PDF: {names}{more}")
    if any(message.startswith(("Cannot identify image", "Error in handling image"))
           for _, _, message, _ in log):
        raise MissingResource("conversion stopped because an image on the page cannot be read")


def html_to_pdf(inp, s, out_dir):
    enc = str(s.get("encoding", "utf-8")).strip() or "utf-8"
    try:
        with open(inp, encoding=enc, errors="replace") as f:
            html_text = f.read()
    except LookupError:  # would otherwise be reported as an unimplemented capability
        raise ValueError(f"unknown encoding {enc!r}, use a name such as utf-8, utf-16 or latin-1") from None
    out = os.path.join(out_dir, "document.pdf")
    missing, unloaded, undrawn = set(), {}, set()
    with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        staged = os.path.join(tmp, "document.pdf")
        with open(staged, "wb") as dst, _RENDER_LOCK:
            original = xhtml2pdf_reportlab.MarkedCanvas
            try:
                xhtml2pdf_reportlab.MarkedCanvas = _checked_canvas(missing)
                context.getFile = _checked_files(unloaded)
                parser.pisaTagSVG = _svg_tag(undrawn)
                parser.pisaTagOBJECT = parser.pisaTagEMBED = _undrawn_tag(undrawn)
                policy = ResourceAccessPolicy(allow_remote=False, base_dir=None)
                status = pisa.CreatePDF(html_text, dest=dst, encoding=enc, resource_policy=policy)
            finally:
                xhtml2pdf_reportlab.MarkedCanvas = original
                context.getFile = files.getFile
                for name in ("pisaTagSVG", "pisaTagOBJECT", "pisaTagEMBED"):
                    vars(parser).pop(name, None)
        if status.err:
            raise RuntimeError(f"HTML to PDF rendering reported {status.err} error(s)")
        _require_resources(unloaded, undrawn, status.log)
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
        except MissingResource as exc:
            resp = _error(rid, "provider.failed", str(exc),
                          "embed images as <img> tags with data: URLs and paste stylesheets into a <style> tag, or remove the links, then try again")
        except LookupError as exc:
            resp = _error(rid, "provider.unsupported", f"xhtml2pdf does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is valid HTML")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
