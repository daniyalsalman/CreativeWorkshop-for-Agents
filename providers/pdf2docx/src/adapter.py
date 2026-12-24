"""pdf2docx provider: speaks provider-protocol@1 for PDF to editable Word (DOCX) conversion."""
import contextlib
import importlib.metadata
import io
import json
import math
import os
import sys
from collections import Counter

import fitz
from pdf2docx import Converter
from pdf2docx.converter import ConversionException, MakedocxException
from pdf2docx.page.RawPageFactory import RawPageFactory
from pdf2docx.page.RawPageFitz import RawPageFitz

PROVIDER = "pdf2docx"
SLANTED = 10  # degrees away from the rest of the page
RIGHT, DOWN, LEFT, UP = range(4)  # reading directions, in quarter turns clockwise


def _visible_text(page):
    """The page's text blocks, without the invisible text that OCR puts over a scan."""
    flags = fitz.TEXT_MEDIABOX_CLIP | fitz.TEXT_CID_FOR_UNKNOWN_UNICODE
    blocks = []
    for block in page.get_text("rawdict", flags=flags)["blocks"]:
        lines = []
        for line in block["lines"]:
            spans = [span for span in line["spans"] if span["chars"]
                     and span["char_flags"] & (fitz.mupdf.FZ_STEXT_FILLED | fitz.mupdf.FZ_STEXT_STROKED)]
            if spans:
                lines.append({**line, "spans": spans})
        if lines:
            blocks.append({**block, "lines": lines})
    return blocks


def _angle(line, rotation):
    """How far a line is turned clockwise on the page as shown, in degrees."""
    x, y = line["dir"]
    return math.degrees(math.atan2(y, x)) + rotation


def _length(line):
    return sum(len(span["chars"]) for span in line["spans"])


def _off_axis(angle):
    return angle - 90 * round(angle / 90)


def _turn_upright(page):
    """Turn a page whose text mostly reads sideways or upside down, so that it becomes normal paragraphs in Word."""
    turns = Counter()
    for block in _visible_text(page):
        for line in block["lines"]:
            turns[round(_angle(line, page.rotation) / 90) % 4] += _length(line)
    if not turns:
        return
    turn, letters = turns.most_common(1)[0]
    # A few words next to a picture, such as a photo credit, say nothing about which way up the picture is.
    if turn != RIGHT and (letters >= 100 or not page.get_images()):
        page.set_rotation((page.rotation - 90 * turn) % 360)


def _box(line):
    box = fitz.Rect(line["spans"][0]["chars"][0]["bbox"])
    for span in line["spans"]:
        for char in span["chars"]:
            box |= fitz.Rect(char["bbox"])
    return box


def _middle(box):
    return (box.tl + box.br) / 2


def _straighten(line, tilt, angle, middle):
    """Turn a line back by its tilt around a point, and give each letter an upright box again.

    PDF readers report the box around a tilted letter, which is larger than the letter.
    """
    back = fitz.Matrix(-tilt)
    direction = math.radians(angle - tilt)
    along = fitz.Point(round(math.cos(direction)), round(math.sin(direction)))
    up = fitz.Point(along.y, -along.x)
    cos, sin = math.cos(math.radians(tilt)), abs(math.sin(math.radians(tilt)))
    for span in line["spans"]:
        top, bottom = span["ascender"] * span["size"], span["descender"] * span["size"]
        for char in span["chars"]:
            origin = (fitz.Point(char["origin"]) - middle) * back + middle
            outer = fitz.Rect(char["bbox"])
            width = max(0.1, ((outer.width if along.x else outer.height) - (top - bottom) * sin) / cos)
            char["origin"] = tuple(origin)
            char["bbox"] = tuple(fitz.Rect(origin + up * top, origin + up * top).include_point(
                origin + along * width + up * bottom))


def _half_turn(lines):
    """Turn lines that belong together upside down, so that they keep their order."""
    box = _box(lines[0])
    for line in lines[1:]:
        box |= _box(line)
    double = box.tl + box.br
    for line in lines:
        for span in line["spans"]:
            for char in span["chars"]:
                x0, y0, x1, y1 = char["bbox"]
                char["bbox"] = (double.x - x1, double.y - y1, double.x - x0, double.y - y0)


def _rules(page):
    """The straight lines drawn on a page, such as the borders of a table."""
    rules = []
    for drawing in page.get_cdrawings():
        for item in drawing["items"]:
            if item[0] == "l":
                rules.append(fitz.Rect(item[1], item[1]).include_point(item[2]))
            elif item[0] == "re":
                x0, y0, x1, y1 = item[1]
                rules += [fitz.Rect(x0, y0, x1, y0), fitz.Rect(x0, y1, x1, y1),
                          fitz.Rect(x0, y0, x0, y1), fitz.Rect(x1, y0, x1, y1)]
    return rules


def _belong_together(line, other, rules):
    """Whether two lines follow each other closely, with no table border between them."""
    a, b = _box(line), _box(other)
    gap = max(max(a.x0, b.x0) - min(a.x1, b.x1), max(a.y0, b.y0) - min(a.y1, b.y1))
    if gap > line["spans"][0]["size"] / 2:
        return False
    path = fitz.Rect(_middle(a), _middle(a)).include_point(_middle(b))
    return not any(rule.x0 <= path.x1 and rule.x1 >= path.x0 and rule.y0 <= path.y1 and rule.y1 >= path.y0
                   for rule in rules)


class _Page(RawPageFitz):
    """pdf2docx keeps only the lines that run exactly to the right or upwards, so all others are turned first."""

    def _preprocess_text(self, **settings):
        page = self.page_engine
        blocks, rotation = _visible_text(page), page.rotation
        tilts = Counter()
        for block in blocks:
            for line in block["lines"]:
                tilts[round(_off_axis(_angle(line, rotation)), 2)] += _length(line)
        page_tilt = tilts.most_common(1)[0][0] if tilts else 0
        turned, slanted = {DOWN: [], LEFT: []}, []
        for block in blocks:
            for line in block["lines"]:
                angle = _angle(line, rotation)
                tilt = _off_axis(angle - page_tilt) + page_tilt
                if abs(tilt - page_tilt) > SLANTED:
                    slanted.append((block, line, angle))
                    continue
                if abs(tilt) > 1e-6:
                    level = abs(tilt - page_tilt) < 0.05
                    around = page.rect * page.derotation_matrix if level else _box(line)
                    _straighten(line, tilt, angle - rotation, _middle(around))
                turn = round((angle - tilt) / 90) % 4
                if turn in turned:
                    turned[turn].append(line)
                self._point(line, UP if turn in (DOWN, UP) else RIGHT)
        self._turn_back(turned)
        self._keep_slanted(blocks, slanted)
        for block in blocks:
            for line in block["lines"]:
                for span in line["spans"]:
                    span["bbox"] = tuple(_box({"spans": [span]}))
        return [block for block in blocks if block["lines"]]

    def _point(self, line, turn):
        """Set the reading direction. pdf2docx adds the rotation of the page to it."""
        turn -= self.page_engine.rotation // 90
        line["dir"] = ((1, 0), (0, 1), (-1, 0), (0, -1))[turn % 4]

    def _turn_back(self, turned):
        rules = _rules(self.page_engine) if any(turned.values()) else []
        for lines in turned.values():
            group = []
            for line in lines:
                if group and not _belong_together(group[-1], line, rules):
                    _half_turn(group)
                    group = []
                group.append(line)
            if group:
                _half_turn(group)

    def _keep_slanted(self, blocks, slanted):
        """Level slanted labels. One lying across other text, such as a watermark, would break that text up."""
        rotation = self.page_engine.rotation
        ids = {id(line) for _, line, _ in slanted}
        taken = [_box(line) for block in blocks for line in block["lines"] if id(line) not in ids]
        for block, line, angle in slanted:
            _straighten(line, angle, angle - rotation, _middle(_box(line)))
            box = _box(line)
            if any(box.intersects(other) for other in taken):
                block["lines"] = [kept for kept in block["lines"] if kept is not line]
            else:
                taken.append(box)
                self._point(line, RIGHT)


RawPageFactory.MAP["PYMUPDF"] = _Page


def convert_pdf_to_docx(inp, s, out_dir):
    start_page = int(s.get("start_page", 0))
    end_page = int(s.get("end_page", 0))
    out = os.path.join(out_dir, "document.docx")
    # Redirect library progress logs off stdout so JSON-RPC stdio stays clean.
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cv = Converter(inp)
        try:
            if cv.fitz_doc.needs_pass:
                raise ValueError("this PDF is password-protected. Run document.pdf.decrypt on it first")
            end = end_page if end_page > 0 else None
            pages = len(cv.fitz_doc)
            if not range(pages)[start_page:end]:
                raise ValueError(f"start_page {start_page} and end_page {end_page} select nothing from a "
                                 f"{pages}-page PDF: start_page counts from 0 and end_page is not included")
            for number in range(pages)[start_page:end]:
                _turn_upright(cv.fitz_doc[number])
            # by default a page that fails is left out without a word
            cv.convert(out, start=start_page, end=end, ignore_page_error=False)
        except (ConversionException, MakedocxException) as exc:
            raise ValueError(f"{exc}. Use start_page and end_page to convert the other pages") from exc
        finally:
            cv.close()
    return {"document": {"path": out, "format": "docx",
                         "props": {"format": "docx", "bytes": os.path.getsize(out)}}}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap != "document.convert.pdf-to-docx":
        raise LookupError(cap)
    return {"outputs": convert_pdf_to_docx(params["inputs"]["document"]["path"],
                                           params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    try:
        ver = importlib.metadata.version("pdf2docx")
    except Exception:
        ver = "0.5.13"
    return {"provider": PROVIDER, "upstream_version": ver,
            "bindings": ["document.convert.pdf-to-docx@1"]}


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
            resp = _error(rid, "provider.unsupported", f"pdf2docx does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a valid PDF")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
