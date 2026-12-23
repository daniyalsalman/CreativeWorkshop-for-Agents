"""PyMuPDF provider: speaks provider-protocol@1 for permanent PDF redaction."""
import html
import io
import json
import math
import os
import re
import shutil
import sys
from urllib.parse import unquote, unquote_plus

import fitz
from fitz import mupdf

PROVIDER = "pymupdf"


def _parse_rgb(hex_color):
    h = str(hex_color or "#000000").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", h):
        raise ValueError(f"fill must be a hex colour such as #000000, got {hex_color!r}")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def _drop(first, delete, match):
    """Delete every annotation or form field in the chain that matches, returning how many."""
    item, dropped = first, 0
    while item:
        if match(item):
            item, dropped = delete(item), dropped + 1
        else:
            item = item.next
    return dropped


def _clear_value(doc, xref):
    """Empty a form field's value, including on parent fields that outlive the deleted widget."""
    visited = set()
    while xref and xref not in visited:
        visited.add(xref)
        for key in ("V", "DV", "RV", "Opt", "TU"):
            if doc.xref_get_key(xref, key)[0] != "null":
                doc.xref_set_key(xref, key, "null")
        kind, value = doc.xref_get_key(xref, "Parent")
        xref = int(value.split()[0]) if kind == "xref" else 0


def _texts(obj, seen):
    """Every piece of text in a PDF object and what it refers to, stopping at pages, notes and form fields."""
    number = mupdf.pdf_to_num(obj)
    if number in seen:
        return
    if number:
        seen.add(number)
    if mupdf.pdf_is_string(obj):
        yield mupdf.pdf_to_text_string(obj)
    elif mupdf.pdf_is_array(obj):
        for i in range(mupdf.pdf_array_len(obj)):
            yield from _texts(mupdf.pdf_array_get(obj, i), seen)
    elif mupdf.pdf_is_dict(obj):
        if any(mupdf.pdf_dict_gets(obj, key).m_internal for key in ("Parent", "Rect", "MediaBox", "FT")):
            return
        if mupdf.pdf_is_stream(obj):   # a long script is stored as a stream
            yield mupdf.pdf_load_stream(obj).fz_buffer_extract().decode("latin-1")
        for i in range(mupdf.pdf_dict_len(obj)):
            value = mupdf.pdf_dict_get_val(obj, i)
            if mupdf.pdf_is_name(value) and mupdf.pdf_to_name(mupdf.pdf_dict_get_key(obj, i)) == "D":
                yield mupdf.pdf_to_name(value)
            else:
                yield from _texts(value, seen)


def _target_texts(obj):
    """What a link or bookmark says and where it leads, also decoded: an address may be written jane%20roe or jane+roe."""
    seen, found = set(), []
    for key in ("A", "PA", "AA", "Dest", "Contents"):
        value = mupdf.pdf_dict_gets(obj, key)
        if value.m_internal:
            found += [mupdf.pdf_to_name(value)] if mupdf.pdf_is_name(value) else _texts(value, seen)
    return found + [decode(text) for text in found for decode in (unquote, unquote_plus)]


def _drop_links(pdf, page, mentions):
    """Delete the links that mention a term, returning how many. page.delete_link skips links written inside the page."""
    annots, dropped = mupdf.pdf_dict_gets(mupdf.pdf_load_object(pdf, page.xref), "Annots"), 0
    for i in reversed(range(mupdf.pdf_array_len(annots))):
        link = mupdf.pdf_array_get(annots, i)
        if mupdf.pdf_to_name(mupdf.pdf_dict_gets(link, "Subtype")) == "Link" and mentions(*_target_texts(link)):
            # Empty it as well: the structure of a tagged PDF can still refer to the link.
            while mupdf.pdf_dict_len(link):
                mupdf.pdf_dict_del(link, mupdf.pdf_dict_get_key(link, 0))
            mupdf.pdf_array_delete(annots, i)
            dropped += 1
    return dropped


def _find(page, term):
    """Where the page says a term, also outside the visible area."""
    text = page.get_textpage(clip=fitz.INFINITE_RECT(), flags=(fitz.TEXTFLAGS_SEARCH | fitz.TEXT_IGNORE_ACTUALTEXT) & ~fitz.TEXT_MEDIABOX_CLIP)
    return page.search_for(term, textpage=text)


def _stream_mentions(obj, mentions):
    if mupdf.pdf_is_array(obj):     # a form's XML may come in parts
        return any(_stream_mentions(mupdf.pdf_array_get(obj, i), mentions) for i in range(mupdf.pdf_array_len(obj)))
    if not mupdf.pdf_is_stream(obj):
        return False
    data = mupdf.pdf_load_stream(obj).fz_buffer_extract()
    for code in ("utf-8", "utf-16-le", "utf-16-be"):
        decoded = data.decode(code, "replace")
        if mentions(decoded, html.unescape(decoded)):
            return True
    return False


def _spoken_text(data, pdf):
    """Read marked-content properties as PDF tokens, including quoted strings and intervening comments."""
    if not re.search(rb"/(?:ActualText|Alt|E)\b|/[^\s/]*#[0-9A-Fa-f]{2}", data):
        return
    source = mupdf.fz_open_buffer(mupdf.fz_new_buffer_from_copied_data(data))
    lex = mupdf.PdfLexbuf(mupdf.PDF_LEXBUF_SMALL)
    while mupdf.fz_tell(source) < len(data):
        token = mupdf.pdf_lex(source, lex)
        if token == mupdf.PDF_TOK_EOF:
            break
        if token == mupdf.PDF_TOK_KEYWORD:
            pos = mupdf.fz_tell(source)
            if data[pos - lex.m_internal.len:pos] == b"ID":   # skip inline picture bytes
                end = re.compile(rb"\sEI(?=\s|$)").search(data, pos)
                if not end:
                    raise ValueError("cannot read the end of an inline PDF picture")
                mupdf.fz_seek(source, end.end(), 0)
        if token != mupdf.PDF_TOK_OPEN_DICT:
            continue
        start = mupdf.fz_tell(source) - 2
        props = mupdf.pdf_parse_dict(pdf, source, lex)
        end = mupdf.fz_tell(source)
        if mupdf.pdf_lex(source, lex) != mupdf.PDF_TOK_KEYWORD:
            continue
        pos = mupdf.fz_tell(source)
        if data[pos - lex.m_internal.len:pos] in (b"BDC", b"DP"):
            yield start, end, props


def _drop_spoken_text(doc, pdf, xrefs, terms):
    """Remove matching descriptions, including a phrase split across consecutive marked spans."""
    if not terms:
        return 0
    changed, streams = {}, {}
    words = {key: [] for key in ("ActualText", "Alt", "E")}
    for xref in dict.fromkeys(xrefs):
        data = doc.xref_stream(xref) or b""
        for start, end, props in _spoken_text(data, pdf):
            for key, pieces in words.items():
                obj = mupdf.pdf_dict_gets(props, key)
                if mupdf.pdf_is_string(obj):
                    pieces.append((mupdf.pdf_to_text_string(obj).casefold(), xref, start, end, props))
                    streams[xref] = data
    for key, pieces in words.items():
        text = "".join(piece[0] for piece in pieces)
        for term in terms:
            needle = term.casefold()
            if not needle or needle not in text:
                continue
            match, offset = text.find(needle), 0
            for piece, xref, start, end, props in pieces:
                while match != -1 and match + len(needle) <= offset:
                    match = text.find(needle, match + 1)
                offset += len(piece)
                if match == -1:
                    break
                if match < offset:
                    mupdf.pdf_dict_dels(props, key)
                    changed.setdefault(xref, {})[start] = (end, props)
    for xref, edits in changed.items():
        data, parts, done = streams[xref], [], 0
        for start, (end, props) in sorted(edits.items()):
            parts.extend((data[done:start], fitz.JM_object_to_buffer(props, 1, 1).fz_buffer_extract()))
            done = end
        doc.update_stream(xref, b"".join(parts) + data[done:])
    return sum(map(len, changed.values()))


def _drop_destinations(pdf, mentions):
    """Remove matching destination keys without blanking or reordering the names used by other links."""
    catalog = mupdf.pdf_dict_gets(mupdf.pdf_trailer(pdf), "Root")
    legacy = mupdf.pdf_dict_gets(catalog, "Dests")
    removed, seen = 0, set()
    for i in reversed(range(mupdf.pdf_dict_len(legacy))):
        key = mupdf.pdf_dict_get_key(legacy, i)
        if mentions(mupdf.pdf_to_name(key)):
            mupdf.pdf_dict_del(legacy, key)
            removed += 1

    def prune(node):
        nonlocal removed
        number = mupdf.pdf_to_num(node)
        if number:
            if number in seen:
                raise ValueError("the PDF has a repeated destination tree node")
            seen.add(number)
        names, kids = (mupdf.pdf_dict_gets(node, key) for key in ("Names", "Kids"))
        for i in reversed(range(0, mupdf.pdf_array_len(names), 2)):
            if mentions(mupdf.pdf_to_text_string(mupdf.pdf_array_get(names, i))):
                mupdf.pdf_array_delete(names, i + 1)
                mupdf.pdf_array_delete(names, i)
                removed += 1
        first = last = None
        if mupdf.pdf_array_len(names):
            first = mupdf.pdf_array_get(names, 0)
            last = mupdf.pdf_array_get(names, mupdf.pdf_array_len(names) - 2)
        for i in reversed(range(mupdf.pdf_array_len(kids))):
            child = prune(mupdf.pdf_array_get(kids, i))
            if child:
                first = child[0]
                if last is None:
                    last = child[1]
            else:
                mupdf.pdf_array_delete(kids, i)
        if first is None:
            return None
        bounds = mupdf.pdf_dict_gets(node, "Limits")
        if mupdf.pdf_array_len(bounds) == 2:
            mupdf.pdf_array_put(bounds, 0, first)
            mupdf.pdf_array_put(bounds, 1, last)
        return first, last

    dictionary = mupdf.pdf_dict_gets(catalog, "Names")
    tree = mupdf.pdf_dict_gets(dictionary, "Dests")
    if tree.m_internal and not prune(tree):
        mupdf.pdf_dict_dels(dictionary, "Dests")
    return removed


def _blank_texts(pdf, mentions):
    """Visit the live object graph once, so unused slots and circular page references are harmless."""
    trailer = mupdf.pdf_trailer(pdf)
    pending = [mupdf.pdf_dict_gets(trailer, key) for key in ("Root", "Info")]
    blanked, seen = 0, set()
    while pending:
        obj = pending.pop()
        number = mupdf.pdf_to_num(obj)
        if number:
            if number in seen:
                continue
            seen.add(number)
        if mupdf.pdf_is_array(obj):
            for i in range(mupdf.pdf_array_len(obj)):
                value = mupdf.pdf_array_get(obj, i)
                if mupdf.pdf_is_string(value):
                    if mentions(mupdf.pdf_to_text_string(value)):
                        mupdf.pdf_array_put(obj, i, mupdf.pdf_new_text_string(""))
                        blanked += 1
                else:
                    pending.append(value)
        elif mupdf.pdf_is_dict(obj):
            for i in reversed(range(mupdf.pdf_dict_len(obj))):
                key = mupdf.pdf_dict_get_key(obj, i)
                value = mupdf.pdf_dict_get(obj, key)
                name = mupdf.pdf_to_name(key)
                if mupdf.pdf_is_string(value):
                    if mentions(mupdf.pdf_to_text_string(value)):
                        mupdf.pdf_dict_put(obj, key, mupdf.pdf_new_text_string(""))
                        blanked += 1
                elif name in ("Metadata", "JS", "XFA", "RC", "RV", "V", "DV", "Private") and _stream_mentions(value, mentions):
                    mupdf.pdf_dict_del(obj, key)
                    blanked += 1
                else:
                    pending.append(value)
    return blanked


def _picture_pages(doc):
    """Notice rotated and tiled scans too. A printed page number does not make the image searchable."""
    pages = []
    for n, page in enumerate(doc, start=1):
        area = page.rect * page.derotation_matrix
        boxes = {tuple(fitz.Rect(info["bbox"]) & area) for info in page.get_image_info()}
        if sum(abs(fitz.Rect(box)) for box in boxes) <= abs(area) / 2:
            continue
        if not any(span["type"] == 3 and span["chars"] and any(fitz.Rect(box).intersects(span["bbox"]) for box in boxes)
                   for span in page.get_texttrace()):
            pages.append(n)
    return pages


def _has_attachments(doc):
    owners = [doc.pdf_catalog()] + [doc.page_xref(i) for i in range(len(doc))]
    return (doc.embfile_count() > 0
            or any(doc.xref_get_key(xref, "AF")[0] != "null" for xref in owners)
            or any(a.type[0] == fitz.PDF_ANNOT_FILE_ATTACHMENT for page in doc for a in page.annots()))


def _require_unlocked(doc):
    if doc.needs_pass:
        raise ValueError("this PDF is password-protected; run document.pdf.decrypt on it first")


def pdf_redact(inp, s, out_dir):
    terms = [t.strip() for t in str(s.get("terms") or "").split(",") if t.strip()]
    box_str = str(s.get("box") or "").strip()
    page_num = int(s.get("page", 0))
    fill = _parse_rgb(s.get("fill", "#000000"))

    rect = None
    if box_str:
        parts = [float(x.strip()) for x in box_str.split(",")]
        if len(parts) != 4 or not all(math.isfinite(v) for v in parts):
            raise ValueError("box must contain four finite coordinates (x0,y0,x1,y1)")
        rect = fitz.Rect(parts)

    def mentions(*values):
        return any(t.casefold() in str(v or "").casefold() for t in terms for v in values)

    out = os.path.join(out_dir, "redacted.pdf")
    redactions = 0
    with fitz.open(inp) as doc:
        _require_unlocked(doc)
        page_count = len(doc)
        if rect is not None and not 0 <= page_num <= page_count:
            raise ValueError(f"box page {page_num} out of bounds for {page_count}-page PDF")
        if terms and _has_attachments(doc):
            raise ValueError("this PDF has files attached, which cannot be searched for the terms; "
                             "remove the attachments and try again")
        pdf = mupdf.pdf_document_from_fz_document(doc.this)
        for layer in range(mupdf.pdf_count_layers(pdf)):
            mupdf.pdf_enable_layer(pdf, layer, 1)   # hidden layers are not searched; the file keeps its own setting
        unsearchable = _picture_pages(doc) if terms else []
        missing = [n for n in unsearchable if rect is None or page_num not in (0, n)]
        if missing:
            where = f"page {missing[0]} is a picture" if len(missing) == 1 else f"pages {', '.join(map(str, missing))} are pictures"
            raise ValueError(f"{where} whose words cannot be searched; cover them with box instead")
        for idx, page in enumerate(doc, start=1):
            changed = boxed = False
            spoken_terms = list(terms)
            for term in terms:
                for hit in _find(page, term):
                    page.add_redact_annot(hit, fill=fill)
                    redactions += 1
                    changed = True
            if rect is not None and (page_num == 0 or page_num == idx):
                if not rect.intersects(page.rect * page.derotation_matrix):
                    raise ValueError(f"box must cover a nonempty area on page {idx}")
                # Include the underlying glyphs and their accessibility text where the box cuts through a word.
                for flags in (fitz.TEXTFLAGS_WORDS, fitz.TEXTFLAGS_WORDS | fitz.TEXT_IGNORE_ACTUALTEXT):
                    spoken_terms.extend(word[4] for word in page.get_text("words", flags=flags)
                                        if rect.intersects(fitz.Rect(word[:4])))
                page.add_redact_annot(rect, fill=fill)
                redactions += 1
                changed = boxed = True
            if changed:
                page.apply_redactions()
            contents = page.get_contents() + [form[0] for form in page.get_xobjects()]
            hidden = _drop_spoken_text(doc, pdf, contents, spoken_terms)
            if not changed:
                redactions += hidden
            if changed or hidden:
                for copy in ("Thumb", "PieceInfo"):  # a small picture of the page, and an app's private copy
                    mupdf.pdf_dict_dels(mupdf.pdf_load_object(pdf, page.xref), copy)
            redactions += _drop_links(pdf, page, mentions)
            # Notes and form values are stored outside the page text, so redaction marks leave them in place.
            redactions += _drop(page.first_annot, page.delete_annot, lambda a: (
                mentions(*a.info.values()) or (boxed and rect.intersects(a.rect))))
            doomed = {w.xref for w in page.widgets()
                      if mentions(w.field_value, w.field_label, w.choice_values) or (boxed and rect.intersects(w.rect))}
            for xref in doomed:
                _clear_value(doc, xref)
            redactions += _drop(page.first_widget, page.delete_widget, lambda w: w.xref in doomed)
        for i, (entry, xref) in enumerate(zip(doc.get_toc(), doc.get_outline_xrefs())):
            if mentions(entry[1]):
                doc.set_toc_item(i, title="[redacted]")
                redactions += 1
            if mentions(*_target_texts(mupdf.pdf_load_object(pdf, xref))):
                doc.set_toc_item(i, kind=fitz.LINK_NONE)
                redactions += 1
        hidden = {k: "" for k, v in doc.metadata.items() if k not in ("format", "encryption") and mentions(v)}
        if hidden:
            doc.set_metadata({**doc.metadata, **hidden})
            redactions += len(hidden)
        if mentions(doc.get_xml_metadata()):
            doc.del_xml_metadata()
            redactions += 1
        if terms:
            # Picture descriptions, field names, scripts, custom properties and so on
            redactions += _drop_destinations(pdf, mentions)
            redactions += _blank_texts(pdf, mentions)
        for idx, page in enumerate(doc, start=1):
            if terms and (mentions(page.get_text()) or any(_find(page, term) for term in terms)):
                raise ValueError(f"page {idx} still has a term that could not be removed; cover it with box instead")
        doc.save(out, garbage=4, deflate=True)
    return {"document": {"path": out, "format": "pdf",
                         "props": {"format": "pdf", "pages": page_count, "redactions": redactions,
                                   "unsearchable_pages": unsearchable,
                                   "bytes": os.path.getsize(out)}}}


def pdf_compress(inp, s, out_dir):
    dpi = int(s.get("dpi", 144))
    quality = int(s.get("jpeg_quality", 75))
    deflate = bool(s.get("deflate", True))
    out = os.path.join(out_dir, "compressed.pdf")
    bytes_in = os.path.getsize(inp)
    with fitz.open(inp) as doc:
        _require_unlocked(doc)
        page_count = len(doc)
        if hasattr(doc, "rewrite_images"):
            try:
                doc.rewrite_images(dpi_threshold=max(dpi + 18, 72), dpi_target=dpi, quality=quality)
            except Exception:
                pass
        doc.save(out, garbage=4, deflate=deflate, clean=True)
    return {"document": {"path": out, "format": "pdf",
                         "props": {"format": "pdf", "pages": page_count,
                                   "bytes_in": bytes_in, "bytes": os.path.getsize(out)}}}


def vector_to_svg(inp, s, out_dir):
    page_num = max(1, int(s.get("page", 1)))
    text_as_path = bool(s.get("text_as_path", True))
    out = os.path.join(out_dir, "page.svg")
    with fitz.open(inp) as doc:
        _require_unlocked(doc)
        if page_num > len(doc):
            raise ValueError(f"PDF has only {len(doc)} page(s); requested page {page_num}")
        svg = doc[page_num - 1].get_svg_image(text_as_path=text_as_path)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(svg)
    return {"vector": {"path": out, "format": "svg",
                       "props": {"format": "svg", "page": page_num, "bytes": os.path.getsize(out)}}}


def _draw_position(doc, page, ocgs):
    """Layer name → where it is first drawn in the page: earlier means lower in the stack."""
    props = doc.xref_get_key(page.xref, "Resources/Properties")
    refs = re.findall(r"/([^\s/<>]+)\s+(\d+)\s+0\s+R", props[1]) if props[0] == "dict" else []
    stream = page.read_contents()
    first = {}
    for tag, xref in refs:
        at = stream.find(f"/{tag} BDC".encode())
        name = ocgs.get(int(xref), {}).get("name")
        if name is not None and at >= 0:
            first[name] = min(at, first.get(name, at))
    return first, len(stream)


def layers_to_psd(inp, s, out_dir):
    """An Illustrator file (its PDF-compatible part) becomes a PSD with one pixel layer per Illustrator layer,
    exactly what After Effects would see. A PSD passes through untouched."""
    stem = os.path.splitext(os.path.basename(inp))[0]
    out = os.path.join(out_dir, f"{stem}.psd")
    with open(inp, "rb") as f:
        head = f.read(4)
    if head == b"8BPS":
        shutil.copyfile(inp, out)
        return {"layered": {"path": out, "format": "psd", "props": {"converted": False}}}
    from PIL import Image
    from psd_tools import PSDImage
    from psd_tools.api.layers import PixelLayer
    from psd_tools.constants import Compression
    from psd_tools.psd.image_data import ImageData
    doc = fitz.open(inp, filetype="pdf")
    if head != b"%PDF" or not doc.page_count:
        raise ValueError("this Illustrator file has no PDF-compatible copy; in Illustrator use Save As, "
                         "keep 'Create PDF Compatible File' on, and try again")
    page = doc[0]
    ocgs = doc.get_ocgs()
    layers = [u for u in doc.layer_ui_configs() if u.get("depth", 0) == 0 and u.get("type") == "checkbox"]
    if len(layers) < 2:
        raise ValueError("found no separate layers; put each body part on its own top-level Illustrator layer")
    dpi = int(s.get("dpi", 144))
    first, end = _draw_position(doc, page, ocgs)
    layers.sort(key=lambda u: first.get(u["text"], end))     # bottom of the stack first
    size = None
    psd = None
    for layer in layers:
        for u in layers:
            doc.set_layer_ui_config(u["number"], action=0 if u is layer else 2)
        pix = doc[0].get_pixmap(dpi=dpi, alpha=True)
        image = Image.frombytes("RGBA", (pix.width, pix.height), pix.samples)
        if psd is None:
            size = (pix.width, pix.height)
            psd = PSDImage.new("RGBA", size)
        box = image.getbbox()
        if not box:
            continue
        psd.append(PixelLayer.frompil(image.crop(box), psd, layer["text"], box[1], box[0]))
    psd._record.image_data = ImageData.new(psd._record.header, color=0, compression=Compression.RLE)
    psd.save(out)
    return {"layered": {"path": out, "format": "psd",
                        "props": {"converted": True, "width": size[0], "height": size[1], "layers": len(psd)}}}


HANDLERS = {
    "image.layers.to-psd": layers_to_psd,
    "document.pdf.redact": pdf_redact,
    "document.pdf.compress": pdf_compress,
    "vector.convert.to-svg": vector_to_svg,
}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap not in HANDLERS:
        raise LookupError(cap)
    inputs = params["inputs"]
    return {"outputs": HANDLERS[cap]((inputs.get("document") or next(iter(inputs.values())))["path"],
                                     params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": getattr(fitz, "version", ("1.27.2.3",))[0],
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
            resp = _error(rid, "provider.unsupported", f"pymupdf does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a valid PDF")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
