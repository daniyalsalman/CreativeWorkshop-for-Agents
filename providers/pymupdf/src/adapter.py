"""PyMuPDF provider: speaks provider-protocol@1 for permanent PDF redaction."""
import html
import io
import json
import math
import os
import re
import shutil
import sys
import zlib
from urllib.parse import unquote, unquote_plus

import fitz
from fitz import mupdf
from PIL import Image, ImageChops, ImageOps

PROVIDER = "pymupdf"
fitz.set_messages(stream=sys.stderr)    # MuPDF prints warnings about damaged files, which must not mix with the replies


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


def _picture_usage(doc):
    """Find each picture's lowest displayed resolution and the masks shared by several pictures.
    Pictures with the same pixel size count as one: telling them apart means decoding every one of them."""
    pictures, lowest, owners = {}, {}, {}
    for page in doc:
        for image in page.get_images(full=True):
            xref, mask = image[:2]
            pictures[xref] = image[2:4]
            if mask:
                owners.setdefault(mask, set()).add(xref)
        for info in page.get_image_info():
            a, b, c, d = info["transform"][:4]
            across, down = math.hypot(a, b), math.hypot(c, d)
            if across and down:
                size = info["width"], info["height"]
                lowest[size] = min(lowest.get(size, math.inf), 72 * size[0] / across, 72 * size[1] / down)
    resolutions = {xref: lowest[size] for xref, size in pictures.items() if size in lowest}
    return resolutions, {mask for mask, refs in owners.items() if len(refs) > 1 or mask in pictures}


def _can_shrink(doc, xref):
    """Leave pictures alone when averaging their pixels would change what they mean: scans in pure black and
    white, stencils, and pictures where one exact color is see-through or the numbers are read in a special way.
    Decode may turn a picture into its negative, which is how Photoshop stores print photos."""
    def key(name):
        return doc.xref_get_key(xref, name)
    space = key("ColorSpace")[1]
    if key("ColorSpace")[0] == "xref":
        space = doc.xref_object(int(space.split()[0]), compressed=True)
    usual_range = re.fullmatch(r"null|\[\s*(0(\.0*)? 1(\.0*)?\s*)+\]|\[\s*(1(\.0*)? 0(\.0*)?\s*)+\]", key("Decode")[1])
    return (key("BitsPerComponent")[1] == "8" and key("ImageMask")[1] != "true" and key("Mask")[0] != "array" and usual_range
            and re.match(r"/Device(Gray|RGB|CMYK)|\[\s*/ICCBased|\[\s*/Cal(Gray|RGB)", space))


def _shrink_picture(doc, xref, scale, quality, shared_masks):
    """Replace a picture's pixels and nothing else, so the page around it cannot change."""
    kind, value = doc.xref_get_key(xref, "SMask")
    mask = int(value.split()[0]) if kind == "xref" else 0
    if not _can_shrink(doc, xref) or (mask and doc.xref_get_key(mask, "Matte")[0] != "null"):
        return      # with a matte, the picture and its see-through layer must stay the same size
    _replace_pixels(doc, xref, scale, lambda picture: picture.tobytes("jpeg", jpg_quality=quality), "/DCTDecode")
    # A shared mask would be scaled repeatedly, even when its other owner needs full resolution.
    if mask and mask not in shared_masks and _can_shrink(doc, mask):
        # JPEG would leave specks around the edges, so the see-through layer is stored exactly.
        _replace_pixels(doc, mask, scale, lambda picture: zlib.compress(picture.samples, 9), "/FlateDecode")


def _replace_pixels(doc, xref, scale, encode, name):
    try:
        picture = fitz.Pixmap(doc, xref)
    except Exception:       # a damaged picture: keep it as it is, like the readers that skip it
        return
    if picture.alpha:       # its own transparency would be lost
        return
    width, height = (max(1, round(side * scale)) for side in (picture.width, picture.height))
    data = encode(fitz.Pixmap(picture, width, height, None))
    if len(data) < len(doc.xref_stream_raw(xref)):
        doc.update_stream(xref, data, compress=False)
        # Decode is dropped because the pixels read above already have it applied
        for key, value in (("Filter", name), ("DecodeParms", "null"), ("Decode", "null"),
                           ("Width", str(width)), ("Height", str(height))):
            doc.xref_set_key(xref, key, value)


def pdf_compress(inp, s, out_dir):
    dpi = int(s.get("dpi", 144))
    quality = int(s.get("jpeg_quality", 75))
    deflate = bool(s.get("deflate", True))
    out = os.path.join(out_dir, "compressed.pdf")
    bytes_in = os.path.getsize(inp)
    with fitz.open(inp) as doc:
        _require_unlocked(doc)
        page_count = len(doc)
        resolutions, shared_masks = _picture_usage(doc)
        for xref, shown in resolutions.items():
            if xref not in shared_masks and shown > dpi + 18:    # a smaller gain is not worth the lost detail
                _shrink_picture(doc, xref, dpi / shown, quality, shared_masks)
        doc.save(out, garbage=4, deflate=deflate)
    if os.path.getsize(out) > bytes_in:
        shutil.copyfile(inp, out)
    return {"document": {"path": out, "format": "pdf",
                         "props": {"format": "pdf", "pages": page_count,
                                   "bytes_in": bytes_in, "bytes": os.path.getsize(out)}}}


def _bake_for_print(doc):
    # show_pdf_page imports page content only. Bake appearances on the in-memory
    # source, excluding screen-only notes and fields that bake would also draw.
    pdf = mupdf.pdf_document_from_fz_document(doc.this)
    printable = False
    for index in range(len(doc)):
        page = mupdf.pdf_load_object(pdf, doc.page_xref(index))
        annots = mupdf.pdf_dict_gets(page, "Annots")
        for i in reversed(range(mupdf.pdf_array_len(annots))):
            annot = mupdf.pdf_array_get(annots, i)
            flags = mupdf.pdf_to_int(mupdf.pdf_dict_gets(annot, "F"))
            if flags & fitz.PDF_ANNOT_IS_PRINT and not flags & fitz.PDF_ANNOT_IS_HIDDEN:
                printable = True
            else:
                mupdf.pdf_array_delete(annots, i)
    if printable:
        doc.bake(annots=True, widgets=True)


def pdf_interleave(inp, s, out_dir, backs):
    order = s.get("back_order", "same")
    if order not in ("same", "reversed"):
        raise ValueError("back_order must be same or reversed")
    out = os.path.join(out_dir, "interleaved.pdf")
    with fitz.open(inp) as front, fitz.open(backs) as back, fitz.open() as result:
        for side, doc in (("fronts", front), ("backs", back)):
            _require_unlocked(doc)
            if not doc.is_pdf or not len(doc):
                raise ValueError(f"{side} must be a PDF with at least one page")
            if doc.get_ocgs():
                raise ValueError(f"the {side} PDF has layers. Export a flat copy to preserve visibility")
        if len(front) - len(back) not in (0, 1):
            raise ValueError(f"Found {len(front)} front pages and {len(back)} back pages. "
                             "Check for missed scans. Only the last front may lack a back")

        # Keep shared fonts and images available until the last copy from each file.
        for i in range(len(front)):
            result.insert_pdf(front, from_page=i, to_page=i, final=i == len(front) - 1)
            if i < len(back):
                j = len(back) - 1 - i if order == "reversed" else i
                result.insert_pdf(back, from_page=j, to_page=j, final=i == len(back) - 1)
        result.save(out, deflate=True, no_new_id=True)
        props = {"format": "pdf", "pages": len(result), "front_pages": len(front),
                 "back_pages": len(back), "bytes": os.path.getsize(out)}
    return {"document": {"path": out, "format": "pdf", "props": props}}


def pdf_booklet(inp, s, out_dir):
    paper = s.get("paper", "a4")
    binding = s.get("binding", "left")
    margin_mm = s.get("margin_mm", 5)
    if paper not in ("a3", "a4", "a5", "us-letter", "us-legal"):
        raise ValueError("paper must be a3, a4, a5, us-letter or us-legal")
    if binding not in ("left", "right"):
        raise ValueError("binding must be left or right")
    if type(margin_mm) not in (int, float) or not 0 <= margin_mm <= 50:
        raise ValueError("margin_mm must be a number between 0 and 50")

    width, height = fitz.paper_size(paper.removeprefix("us-") + "-l")
    margin = margin_mm * 72 / 25.4
    half = width / 2
    slots = [fitz.Rect(x + margin, margin, x + half - margin, height - margin)
             for x in (0, half)]
    if binding == "right":
        slots.reverse()

    out = os.path.join(out_dir, "booklet.pdf")
    with fitz.open(inp) as source, fitz.open() as booklet:
        _require_unlocked(source)
        if not source.is_pdf or not len(source):
            raise ValueError("a booklet needs a PDF with at least one page")
        # show_pdf_page copies the artwork without the document's layer visibility settings.
        if source.get_ocgs():
            raise ValueError("this PDF has layers that could reveal hidden artwork when printed. "
                             "Export a flat PDF with only the artwork you want to print")
        _bake_for_print(source)
        blanks = -len(source) % 4
        total = len(source) + blanks
        # Work inwards from the covers. Each sheet has a front and a back.
        for low in range(0, total // 2, 2):
            high = total - 1 - low
            for pair in ((high, low), (low + 1, high - 1)):
                side = booklet.new_page(width=width, height=height)
                for slot, index in zip(slots, pair):
                    if index >= len(source):
                        continue
                    page = source[index]
                    # Import the unrotated crop box, then apply the clockwise
                    # display rotation in the placement (positive is counterclockwise).
                    rotation = page.rotation
                    if rotation:
                        page.set_rotation(0)
                    side.show_pdf_page(slot, source, index, rotate=-rotation)
        booklet.save(out, deflate=True, no_new_id=True)
    return {"document": {"path": out, "format": "pdf",
                         "props": {"format": "pdf", "pages": total // 2, "sheets": total // 4,
                                   "blank_pages": blanks, "bytes": os.path.getsize(out)}}}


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


def _unique_answers(pairs):
    result = {}
    for name, value in pairs:
        # JSON distinguishes booleans from numbers, including inside multi-select lists.
        if name in result and json.dumps(result[name], sort_keys=True) != json.dumps(value, sort_keys=True):
            raise ValueError(f"field {name!r} has more than one answer")
        result[name] = value
    return result


def _answers(path):
    """Accept named answers or an edited export. An omitted answer leaves the field alone."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f, object_pairs_hook=_unique_answers)
    except json.JSONDecodeError as exc:
        raise ValueError(f"the data file is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError('the data file must map field names to values, such as {"full_name": "Jane Roe"}')
    forms = data.get("forms")
    if isinstance(forms, list) and (forms or "header" in data) and all(isinstance(form, dict) for form in forms):
        fields = (field for form in forms for group in form.values() if isinstance(group, list) for field in group)
        data = _unique_answers((field["name"], field.get("values", field.get("value"))) for field in fields
                               if isinstance(field, dict) and field.get("name") and ("values" in field or "value" in field))
    if not data:
        raise ValueError("the data file has no values to fill in")
    return data


def _text_value(name, value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError(f"field {name!r} takes text or a number, got {json.dumps(value, ensure_ascii=False)}")
    return str(value)


def _load_options(doc, page, field):
    """PyMuPDF loses label/value pairs when the widget inherits its choices."""
    if doc.xref_get_key(field.xref, "Opt")[0] != "null":
        return
    owner = _owner(doc, field)
    kind, options = doc.xref_get_key(owner, "Opt")
    if kind != "null":
        doc.xref_set_key(field.xref, "Opt", options)
        try:
            field.choice_values = page.load_widget(field.xref).choice_values
        finally:
            doc.xref_set_key(field.xref, "Opt", "null")


def _choice_value(name, field, value):
    """The chosen row numbers and the values to store; a choice may be named by its label or its stored value."""
    values = value if isinstance(value, list) else [] if value == "" else [value]
    values = [_text_value(name, v) for v in values]
    options = [(o, o) if isinstance(o, str) else tuple(o) for o in field.choice_values or []]
    if len(values) > 1 and not field.field_flags & fitz.PDF_CH_FIELD_IS_MULTI_SELECT:
        raise ValueError(f"field {name!r} takes one choice, got {len(values)}")
    rows = []
    for v in values:
        matches = [i for i, option in enumerate(options) if v in option]
        if len(matches) > 1:
            raise ValueError(f"field {name!r} has more than one choice matching {v!r}")
        row = matches[0] if matches else None
        if row is None:
            if field.field_type == fitz.PDF_WIDGET_TYPE_COMBOBOX and field.field_flags & fitz.PDF_CH_FIELD_IS_EDIT:
                return [], [v]
            raise ValueError(f"field {name!r} has no choice {v!r}. Its choices are: {', '.join(o[1] for o in options)}")
        if row not in rows:
            rows.append(row)
    rows.sort()
    return rows, [options[row][0] for row in rows]


def _plain(name):
    """A state's name as people read it: a space is stored as #20."""
    return re.sub("#([0-9a-fA-F]{2})", lambda m: chr(int(m[1], 16)), str(name))


def _state(button):
    """The name of a button's on state, which is Yes for a box that has no drawing yet."""
    return _plain(button.on_state()) if (button.button_states() or {}).get("normal") else "Yes"


def _button_value(name, fields, value):
    """The state to switch on, or False for none."""
    states = list(dict.fromkeys(_state(f) for f in fields))
    if value is False or value == "" or value == "Off":
        return False
    if isinstance(value, str) and value in states:
        return value
    if fields[0].field_type == fitz.PDF_WIDGET_TYPE_CHECKBOX and len(states) == 1:
        if value is True:
            return states[0]
        raise ValueError(f"field {name!r} is a checkbox: use true or false, got {value!r}")
    raise ValueError(f"field {name!r} has no choice {value!r}. Its choices are: {', '.join(map(str, states))}")


def _owner(doc, field):
    """The object that holds the field's value: boxes that share one name keep it on their parent."""
    xref, seen = field.xref, set()
    while doc.xref_get_key(xref, "T")[0] == "null" and doc.xref_get_key(xref, "Parent")[0] == "xref":
        if xref in seen:
            raise ValueError("the PDF form has a circular field reference")
        seen.add(xref)
        xref = int(doc.xref_get_key(xref, "Parent")[1].split()[0])
    return xref


def _switch(doc, field, on):
    """Turn a button on or off. PyMuPDF stores the choice as text, but readers expect the name of a state."""
    if doc.xref_get_key(field.xref, "AP/N")[0] == "null":    # no tick was ever drawn for this box
        field.field_value = on
        field.update()
    pdf = fitz._as_pdf_document(doc)
    button = mupdf.pdf_new_indirect(pdf, field.xref, 0)
    owner = mupdf.pdf_new_indirect(pdf, _owner(doc, field), 0)
    looks = mupdf.pdf_dict_getp(button, "AP/N")
    names = [mupdf.pdf_dict_get_key(looks, i) for i in range(mupdf.pdf_dict_len(looks))]
    state = next((n for n in names if mupdf.pdf_to_name(n) != "Off"), None) if on else None
    state = state or mupdf.pdf_new_name("Off")
    mupdf.pdf_dict_puts(button, "AS", state)
    mupdf.pdf_dict_dels(button, "V")
    mupdf.pdf_dict_puts(owner, "V", state)


def _look(doc, field):
    kind, value = doc.xref_get_key(field.xref, "AP/N")
    return int(value.split()[0]) if kind == "xref" else 0


def _size(doc, field):
    """The width and height the text runs in. On the page the two are swapped when the field is turned sideways."""
    left, bottom, right, top = map(float, re.findall(r"-?[\d.]+", doc.xref_get_key(_look(doc, field), "BBox")[1]))
    return right - left, top - bottom


def _by_fallback(doc, field):
    """Whether MuPDF had to fetch another font for some letters, which it lays out in its own way."""
    return b"\n1 0 0 -1 " in doc.xref_stream(_look(doc, field))


def _keep_style(doc, field, flags, size):
    """Leave the field as its author made it, so that it behaves the same when someone types in it."""
    doc.xref_set_key(field.xref, "Ff", str(flags))
    style = doc.xref_get_key(field.xref, "DA")[1]
    doc.xref_set_key(field.xref, "DA", fitz.get_pdf_str(re.sub(r"\S+ Tf", f"{size:g} Tf", style)))


def _spills(doc, field):
    """Whether some of the drawn text falls outside the field, where readers cut it off without a word."""
    width, _ = _size(doc, field)
    # MuPDF can use a second, narrower clip inside the field for fallback fonts.
    # Both rectangles share the same horizontal axis in the upright appearance.
    left, right = 1, width - 1
    stream = doc.xref_stream(_look(doc, field))
    for x, w in re.findall(rb"(-?[\d.]+) -?[\d.]+ ([\d.]+) [\d.]+ re\s+W\s+n", stream):
        # Right-to-left glyph positioning can round a few hundredths of a point below the inset.
        left = max(left, float(x) - 0.05)
        right = min(right, float(x) + float(w))
    deep = 0.45 if _by_fallback(doc, field) else 0.22       # how far letters reach below their line, as a part of the size
    with fitz.open() as scratch:        # on a page of its own the text is upright, and nothing is cut off
        page = scratch.new_page()
        pdf = fitz._as_pdf_document(scratch)
        look = mupdf.pdf_graft_object(pdf, mupdf.pdf_new_indirect(fitz._as_pdf_document(doc), _look(doc, field), 0))
        mupdf.pdf_dict_dels(look, "Matrix")
        scratch.xref_set_key(page.xref, "Resources", f"<</XObject<</Look {mupdf.pdf_to_num(look)} 0 R>>>>")
        contents = scratch.get_new_xref()
        scratch.update_object(contents, "<<>>")
        scratch.update_stream(contents, b"/Look Do", new=True)
        scratch.xref_set_key(page.xref, "Contents", f"{contents} 0 R")
        for span in scratch[0].get_texttrace():
            for code, _, (x, y), box in span["chars"]:
                if not chr(code).isspace() and (min(x, box[0]) < left or max(x, box[2]) > right
                                                or page.rect.height - y < 1 + deep * span["size"]):
                    return True
    return False


def _center_single_line(doc, field):
    """Center a fallback line after layout. A wrapped answer still needs a smaller font."""
    look = _look(doc, field)
    stream = doc.xref_stream(look)
    if len(set(re.findall(rb"1 0 0 -1 \S+ (\S+) Tm", stream))) > 1:
        return False
    height = _size(doc, field)[1]
    up = (height - 1.35 * field.text_fontsize) / 2 - 2
    doc.update_stream(look, re.sub(rb"(\n1 0 0 -1 \S+) \S+ cm", lambda m: b"%s %.3f cm" % (m[1], height - up),
                                   stream, count=1))
    return True


def _shrink_to_fit(doc, field, *, center=False):
    while (center and not _center_single_line(doc, field)) or _spills(doc, field):
        if field.text_fontsize and field.text_fontsize <= 4:
            raise ValueError(f"the answer for {field.field_name!r} cannot fit. Use shorter text, or more lines if the field allows them")
        field.text_fontsize = max(4, (field.text_fontsize or 12) * 0.9)
        field.update()


def _draw_text(doc, field, value):
    """With a fallback font MuPDF draws one line too low, or at size 0, but it lays out several lines well."""
    field.field_value = value
    field.update()
    flags, size, (width, height) = field.field_flags, field.text_fontsize, _size(doc, field)
    several, fallback = flags & fitz.PDF_TX_FIELD_IS_MULTILINE, _by_fallback(doc, field)
    if value.encode("cp1252", "ignore").decode("cp1252") == value:
        if several:
            _shrink_to_fit(doc, field)
            _keep_style(doc, field, flags, size)
        elif value:
            # Leave room for the inset on both sides. Restore the original style for subsequent typing.
            try:
                length = fitz.get_text_length(value, fontname=field.text_font or "Helv", fontsize=1)
            except ValueError:  # a custom font has no built-in metrics
                length = fitz.get_text_length(value, fontsize=1)
            fit = min((width - 4) / max(length, 1), (height - 2.5) / 1.35)
            if fit < min(4, size or 4):
                raise ValueError(f"the answer for {field.field_name!r} cannot fit. Use shorter text")
            if size and fit < size:
                field.text_fontsize = fit
                field.update()
            # Font metrics can underestimate the actual width, especially for accents.
            _shrink_to_fit(doc, field)
            _keep_style(doc, field, flags, size)
        return
    # letters reach about 0.9 of the size above the line they stand on and 0.45 below it
    field.text_fontsize = size or 12 if several else max(4, min(size or 12, (height - 2.5) / 1.35))
    if fallback:
        field.field_flags = flags | fitz.PDF_TX_FIELD_IS_MULTILINE
    field.update()
    _shrink_to_fit(doc, field, center=fallback and not several)
    _keep_style(doc, field, flags, size)


def _draw_list(doc, field, rows, values):
    """MuPDF draws a list from its first row and marks nothing, so draw the part with the choice and mark it."""
    choices, size, flags = field.choice_values, field.text_fontsize, field.field_flags
    options = doc.xref_get_key(field.xref, "Opt")
    field.field_value = values[0] if values else ""
    field.text_fontsize = size or 12
    field.update()
    width, height = _size(doc, field)
    step = field.text_fontsize * (1.2 if _by_fallback(doc, field) else 1.116)
    first = max(0, rows[0] - max(1, int((height - 2) / step)) + 1) if rows else 0
    field.choice_values = choices[first:]
    field.update()
    fallback = _by_fallback(doc, field)
    step = field.text_fontsize * (1.2 if fallback else 1.116)
    top = height - 2 - (0 if fallback else step * 0.25)
    marks = b"".join(b"%.3f %.3f %.3f %.3f re f\n" % (1, top - step * (row - first + 1), width - 2, step) for row in rows)
    look = _look(doc, field)
    doc.update_stream(look, doc.xref_stream(look).replace(b"\nW\nn\n", b"\nW\nn\nq .6 .757 .855 rg\n" + marks + b"Q\n", 1))
    field.choice_values = choices
    doc.xref_set_key(field.xref, "Opt", options[1])
    _keep_style(doc, field, flags, size)
    stored, owner = [fitz.get_pdf_str(v) for v in values], _owner(doc, field)
    doc.xref_set_key(owner, "V", stored[0] if len(stored) == 1 else f"[{''.join(stored)}]" if stored else "null")
    doc.xref_set_key(owner, "I", f"[{' '.join(map(str, rows))}]" if rows else "null")
    doc.xref_set_key(owner, "TI", str(first))


def _formula(doc, field):
    """The script that works out a field from the others, or None."""
    for xref in (field.xref, _owner(doc, field)):
        if doc.xref_get_key(xref, "AA/C")[0] != "null":
            kind, script = doc.xref_get_key(xref, "AA/C/JS")
            return doc.xref_stream(int(script.split()[0])).decode("utf-8", "replace") if kind == "xref" else script
    return None


def _uses(formula, changed):
    """Whether a formula reads one of the changed fields. One that cannot be followed is assumed to."""
    text = r"""("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')"""
    formula = re.sub(r"/\*.*?\*/", " ", formula, flags=re.S)
    names = [name[1:-1] for name in re.findall(rf"getField\(\s*{text}\s*\)", formula)]
    rest = re.sub(rf"getField\(\s*{text}\s*\)", " ", formula)
    simple = rf"AFSimple_Calculate\(\s*{text}\s*,\s*(?:new\s+Array\s*\(\s*|\[\s*)?({text}(?:\s*,\s*{text})*)\s*[)\]]?\s*\)"
    for call in re.finditer(simple, rest):
        for quoted in re.findall(text, call[2]):
            names += [quoted[1:-1], *(name.strip() for name in quoted[1:-1].split(","))]
    rest = re.sub(simple, " ", rest)
    if "\\" in "".join(names) or set(re.findall(r"[^\W\d]\w*|[\"']", rest)) - {"event", "value", "this", "AFMakeNumber", "Number"}:
        return True
    return any(field == name or field.startswith(name + ".") for name in names for field in changed)


def _outdated(formulas, changed):
    """The totals that the changed answers make wrong, also through other totals, unless they have a new value too."""
    reached, before = set(changed), None
    while before != reached:
        before = set(reached)
        reached |= {name for name, formula in formulas.items() if name not in reached and _uses(formula, reached)}
    return [name for name in formulas if name in reached and name not in changed]


def _check_form(doc):
    """Refuse a rewrite if it would invalidate a signature or split two representations of a form."""
    catalog = doc.pdf_catalog()
    if doc.xref_get_key(catalog, "AcroForm/XFA")[0] != "null":
        raise ValueError("this form has XFA data. Use a PDF with only AcroForm fields to preserve the other answers")
    if doc.xref_get_key(catalog, "Perms/DocMDP")[0] != "null":
        raise ValueError("this PDF is signed, and filling it in would break the signature")
    pdf = mupdf.pdf_document_from_fz_document(doc.this)
    fields = mupdf.pdf_dict_getp(mupdf.pdf_load_object(pdf, catalog), "AcroForm/Fields")
    # A signature can be on a parent or have no page annotation at all.
    pending, seen = [(fields, "")], set()
    while pending:
        group, inherited = pending.pop()
        for i in range(mupdf.pdf_array_len(group)):
            field = mupdf.pdf_array_get(group, i)
            xref = mupdf.pdf_to_num(field)
            if xref:
                if xref in seen:
                    raise ValueError("the PDF form has repeated or circular field references")
                seen.add(xref)
            kind = mupdf.pdf_to_name(mupdf.pdf_dict_gets(field, "FT")) or inherited
            if kind == "Sig" and mupdf.pdf_dict_gets(field, "V").m_internal:
                raise ValueError("this PDF is signed, and filling it in would break the signature")
            kids = mupdf.pdf_dict_gets(field, "Kids")
            if kids.m_internal:
                pending.append((kids, kind))


def pdf_fill_form(inp, s, out_dir, data):
    answers = _answers(data)
    with fitz.open(inp) as doc:
        _require_unlocked(doc)
        _check_form(doc)
        choices = (fitz.PDF_WIDGET_TYPE_COMBOBOX, fitz.PDF_WIDGET_TYPE_LISTBOX)
        fields = {}
        pages = list(doc)    # a field stops working once its page is let go
        for page in pages:
            for field in page.widgets():
                if field.field_type == fitz.PDF_WIDGET_TYPE_SIGNATURE:
                    if doc.xref_get_key(field.xref, "V")[0] != "null":
                        raise ValueError("this PDF is signed, and filling it in would break the signature")
                elif field.field_type != fitz.PDF_WIDGET_TYPE_BUTTON:
                    if field.field_name in answers and field.field_type in choices:
                        _load_options(doc, page, field)
                    fields.setdefault(field.field_name, []).append(field)
        if not fields:
            raise ValueError("this PDF has no form fields to fill in")
        unknown = [name for name in answers if name not in fields]
        if unknown:
            raise ValueError(f"this form has no field named {', '.join(map(repr, unknown))}. "
                             f"Its fields are: {', '.join(fields)}")
        buttons = (fitz.PDF_WIDGET_TYPE_CHECKBOX, fitz.PDF_WIDGET_TYPE_RADIOBUTTON)
        texts = (fitz.PDF_WIDGET_TYPE_TEXT, fitz.PDF_WIDGET_TYPE_COMBOBOX)
        formulas = {name: next(filter(None, (_formula(doc, f) for f in group)), None)
                    for name, group in fields.items() if group[0].field_type in texts}
        formulas = {name: formula for name, formula in formulas.items() if formula is not None}
        plan, changed = [], []
        for name, value in answers.items():
            group = fields[name]
            field, rows = group[0], []
            if any(f.field_type != field.field_type for f in group):
                raise ValueError(f"field {name!r} has copies of different types")
            if field.field_type in buttons:
                value = _button_value(name, group, value)
                same = all((_plain(f.field_value) == _state(f)) == (value == _state(f)) for f in group)
            elif field.field_type in choices:
                rows, value = _choice_value(name, field, value)
                for other in group[1:]:
                    if other.choice_values != field.choice_values or _choice_value(name, other, value) != (rows, value):
                        raise ValueError(f"field {name!r} has copies with different choices")
                current = [f.field_value for f in group]
                same = all(value == (v if isinstance(v, list) else [v] if v else []) for v in current)
            else:
                value = _text_value(name, value)
                same = all(value == (f.field_value or "") for f in group)
                for copy in group:
                    if copy.text_maxlen and len(value) > copy.text_maxlen:
                        raise ValueError(f"field {name!r} holds {copy.text_maxlen} characters at most, got {len(value)}")
            if field.field_type == fitz.PDF_WIDGET_TYPE_TEXT and any(f.field_flags & fitz.PDF_TX_FIELD_IS_PASSWORD for f in group):
                if same:
                    continue
                raise ValueError(f"field {name!r} is a password, which anyone could read in the filled PDF. Leave it out")
            if any(f.field_flags & fitz.PDF_FIELD_IS_READ_ONLY for f in group):
                if same:
                    continue
                if name not in formulas:    # people cannot type in a total, but the form itself changes it
                    raise ValueError(f"field {name!r} is read-only in this form")
            plan.append((name, group, rows, value))
            if not same:
                changed.append(name)
        outdated = _outdated(formulas, changed)
        if outdated and s.get("totals", "check") != "leave":
            raise ValueError(f"this form works out {', '.join(map(repr, outdated))} from other answers, which is not done here, so "
                             "the old value would be wrong. Give the new value as well, or set totals to leave")
        for name, group, rows, value in plan:
            # switch the old button off before the new one on: they share one stored value
            for field in sorted(group, key=lambda f: f.field_type in buttons and _state(f) == value):
                if field.field_type in buttons:
                    _switch(doc, field, value is not False and _state(field) == value)
                elif field.field_type == fitz.PDF_WIDGET_TYPE_LISTBOX:
                    _draw_list(doc, field, rows, value)
                elif field.field_type == fitz.PDF_WIDGET_TYPE_COMBOBOX:
                    # the page shows the choice's label, which may differ from the value the form stores
                    label = field.choice_values[rows[0]] if rows else value[0] if value else ""
                    owner = _owner(doc, field)
                    options = doc.xref_get_key(field.xref, "Opt")[1]
                    _draw_text(doc, field, label if isinstance(label, str) else label[1])
                    doc.xref_set_key(field.xref, "Opt", options)
                    doc.xref_set_key(owner, "V", fitz.get_pdf_str(value[0]) if value else "null")
                    doc.xref_set_key(owner, "I", f"[{rows[0]}]" if rows else "null")
                else:
                    _draw_text(doc, field, value)
        out = os.path.join(out_dir, "document.pdf")
        doc.save(out, garbage=3, deflate=True, encryption=fitz.PDF_ENCRYPT_KEEP, no_new_id=True)
        count = len(doc)
    props = {"format": "pdf", "pages": count, "filled": len(plan), "bytes": os.path.getsize(out)}
    if outdated:
        props["totals_not_updated"] = outdated
    return {"document": {"path": out, "format": "pdf", "props": props}}


def _compare_image(page, dpi, size):
    # Render the displayed crop, including rotation, annotations and form values.
    # Align the top left corners without stretching either page.
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False, annots=True)
    image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    if image.size == size:
        return image
    padded = Image.new("RGB", size, "white")
    padded.paste(image)
    return padded


def _highlight(before, after, tolerance):
    # Compare all three channels so a colour change at equal brightness still shows.
    red, green, blue = ImageChops.difference(before, after).split()
    delta = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    changed = delta.point(lambda value: 255 if value > tolerance else 0)
    if not changed.getbbox():
        return after, False
    old, new = before.convert("L"), after.convert("L")
    # Keep the surrounding page readable. Blue marks lighter pixels (ink removed),
    # orange marks darker pixels (ink added), and purple marks a change of colour.
    result = ImageOps.colorize(new, "#777777", "#ffffff")
    result.paste("#7629a5", mask=changed)
    for lighter, darker, colour in ((new, old, "#005dc2"), (old, new, "#c54d00")):
        mask = ImageChops.subtract(lighter, darker).point(lambda value: 255 if value > tolerance else 0)
        result.paste(colour, mask=ImageChops.darker(mask, changed))
    return result, True


def _comparison_page(report, number, before, after, dpi, tolerance, changed_only):
    boxes = [page.rect for page in (before, after) if page is not None]
    width, height = max(box.width for box in boxes), max(box.height for box in boxes)
    bounds = (fitz.Rect(0, 0, width, height) * fitz.Matrix(dpi / 72, dpi / 72)).irect
    size = (bounds.width, bounds.height)
    if min(size) < 1 or max(size) > 16000 or size[0] * size[1] > 16000000:
        raise ValueError(f"page {number} is too large to compare at {dpi} dpi; lower the dpi")
    if before is None or after is None:
        status = "Added" if before is None else "Removed"
        image = _compare_image(after if before is None else before, dpi, size)
        legend = "Revised page" if before is None else "Original page"
    else:
        old = _compare_image(before, dpi, size)
        new = _compare_image(after, dpi, size)
        image, changed = _highlight(old, new, tolerance)
        resized = before.rect != after.rect
        if not changed and not resized and changed_only:
            return False
        status = "Changed" if changed or resized else "Unchanged"
        legend = "Blue: lighter   Orange: darker   Purple: colour change" if changed else "No ink changes"
        if resized:
            legend += f"   |   Size: {before.rect.width:g} x {before.rect.height:g} to {after.rect.width:g} x {after.rect.height:g} pt"
    page = report.new_page(width=max(560, width), height=height + 46)
    page.insert_text((12, 17), f"Page {number} - {status}", fontname="hebo", fontsize=12)
    page.insert_text((12, 34), legend, fontsize=9)
    png = io.BytesIO()
    image.save(png, format="PNG")
    page.insert_image(fitz.Rect(0, 46, width, height + 46), stream=png.getvalue(), keep_proportion=False)
    return status != "Unchanged"


def pdf_compare(inp, s, out_dir, revised):
    pages, dpi, tolerance = s.get("pages", "all"), s.get("dpi", 144), s.get("tolerance", 0)
    if pages not in ("all", "changed"):
        raise ValueError("pages must be all or changed")
    for name, value, low, high in (("dpi", dpi, 72, 300), ("tolerance", tolerance, 0, 255)):
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{name} must be an integer from {low} to {high}")
    out = os.path.join(out_dir, "comparison.pdf")
    with fitz.open(inp) as original, fitz.open(revised) as updated, fitz.open() as report:
        for doc in (original, updated):
            _require_unlocked(doc)
            if not doc.is_pdf or not len(doc):
                raise ValueError("both inputs must be PDFs with at least one page")
        count = max(len(original), len(updated))
        changed = 0
        for i in range(count):
            before = original[i] if i < len(original) else None
            after = updated[i] if i < len(updated) else None
            changed += _comparison_page(report, i + 1, before, after, dpi, tolerance, pages == "changed")
        if not len(report):
            page = report.new_page(width=560, height=90)
            subject = "1 page" if count == 1 else f"{count} pages"
            page.insert_text((12, 30), f"No visual differences across {subject}.", fontsize=12)
        props = {"format": "pdf", "pages": len(report), "compared_pages": count, "changed_pages": changed,
                 "added_pages": max(0, len(updated) - len(original)),
                 "removed_pages": max(0, len(original) - len(updated))}
        report.save(out, deflate=True, garbage=3, no_new_id=True)
    props["bytes"] = os.path.getsize(out)
    return {"document": {"path": out, "format": "pdf", "props": props}}


HANDLERS = {
    "image.layers.to-psd": layers_to_psd,
    "document.pdf.redact": pdf_redact,
    "document.pdf.fill-form": pdf_fill_form,
    "document.pdf.compress": pdf_compress,
    "document.pdf.compare": pdf_compare,
    "document.pdf.booklet": pdf_booklet,
    "document.pdf.interleave": pdf_interleave,
    "vector.convert.to-svg": vector_to_svg,
}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap not in HANDLERS:
        raise LookupError(cap)
    inputs = params["inputs"]
    args = [(inputs.get("document") or next(iter(inputs.values())))["path"],
            params.get("settings") or {}, params["output_dir"]]
    if cap == "document.pdf.fill-form":
        args.append(inputs["data"]["path"])
    elif cap in ("document.pdf.compare", "document.pdf.interleave"):
        port = "revised" if cap == "document.pdf.compare" else "backs"
        if not inputs.get(port, {}).get("path"):
            raise ValueError(f"supply a second PDF as {port}")
        args.append(inputs[port]["path"])
    return {"outputs": HANDLERS[cap](*args)}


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
