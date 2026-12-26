"""HarfBuzz provider: speaks provider-protocol@1 for font previews, shaping and measurement."""
import importlib.metadata
import json
import math
import os
import re
import struct
import sys
import unicodedata
import zlib

import uharfbuzz as hb

PROVIDER = "harfbuzz"


def _layout(inp, text, direction):
    with open(inp, "rb") as f:
        data = f.read()
    if data[:4] in (b"wOFF", b"wOF2"):
        raise ValueError("WOFF and WOFF2 fonts cannot be read here, convert to TTF or OTF with font.convert.desktop")
    blob = hb.Blob(data)
    face = hb.Face(blob)
    if not face.glyph_count:
        raise ValueError("font contains no readable glyphs")
    font = hb.Font(face)
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    if direction in ("ltr", "rtl"):
        buf.direction = direction
    else:
        kinds = {unicodedata.bidirectional(char) for char in text}
        # The digits of a number read left to right in every script. Single Arabic digits in a row are read from the right.
        row = "AN" in kinds and len(text.split()) > 1 and all(len(part) == 1 for part in text.split())
        if not kinds & {"R", "AL"} and not row:
            buf.direction = "ltr"
    hb.shape(font, buf)
    return font, buf


def _shape(inp, text, font_size, direction):
    font, buf = _layout(inp, text, direction)
    upm = font.face.upem or 1000
    scale = float(font_size) / float(upm)
    infos = buf.glyph_infos
    positions = buf.glyph_positions or ()
    extents = font.get_font_extents(buf.direction)
    glyphs = []
    pen_x = 0.0
    for info, pos in zip(infos, positions):
        x_adv = pos.x_advance * scale
        y_adv = pos.y_advance * scale
        x_off = pos.x_offset * scale
        y_off = pos.y_offset * scale
        glyphs.append({
            "glyph_id": int(info.codepoint),
            "cluster": int(info.cluster),
            "x": round(pen_x + x_off, 3),
            "y": round(y_off, 3),
            "x_advance": round(x_adv, 3),
            "y_advance": round(y_adv, 3),
            "x_offset": round(x_off, 3),
            "y_offset": round(y_off, 3),
        })
        pen_x += x_adv
    asc = round(extents.ascender * scale, 3)
    desc = round(extents.descender * scale, 3)
    line_gap = round(extents.line_gap * scale, 3)
    line_height = round((extents.ascender - extents.descender + extents.line_gap) * scale, 3)
    return {
        "text": text,
        "font_size": float(font_size),
        "units_per_em": int(upm),
        "direction": str(buf.direction),
        "width": round(pen_x, 3),
        "height": max(0.0, line_height),
        "ascent": asc,
        "descent": desc,
        "line_gap": line_gap,
        "glyph_count": len(glyphs),
        "glyphs": glyphs,
    }


def shape_measure(inp, s, out_dir):
    text = str(s.get("text", "Hello world"))
    font_size = float(s.get("font_size", 32))
    direction = str(s.get("direction", "ltr")).lower()
    shaped = _shape(inp, text, font_size, direction)
    metrics = {k: v for k, v in shaped.items() if k != "glyphs"}
    out = os.path.join(out_dir, "metrics.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(metrics, f, indent=2)
    return {"metrics": {"path": out, "format": "json",
                        "props": {"width": metrics["width"], "height": metrics["height"],
                                  "glyph_count": metrics["glyph_count"]}}}


def shape_text(inp, s, out_dir):
    text = str(s.get("text", "Hello"))
    font_size = float(s.get("font_size", 32))
    direction = str(s.get("direction", "ltr")).lower()
    shaped = _shape(inp, text, font_size, direction)
    out = os.path.join(out_dir, "shaped.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(shaped, f, indent=2)
    return {"glyphs": {"path": out, "format": "json",
                       "props": {"width": shaped["width"], "glyph_count": shaped["glyph_count"],
                                 "direction": shaped["direction"]}}}


def _rasterize(font, buf, size, padding):
    scale = size / (font.face.upem or 1000)
    raster = hb.RasterDraw()
    xs, ys = [], []
    pen = 0
    for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
        if not info.codepoint:
            raise ValueError("the font is missing characters from the sample text")
        x, y = pen + pos.x_offset, pos.y_offset
        pen += pos.x_advance
        box = font.get_glyph_extents(info.codepoint)
        if not box or not box.width or not box.height:
            continue
        left, top = x + box.x_bearing, y + box.y_bearing
        xs.extend((left, left + box.width))
        ys.extend((top, top + box.height))
        raster.transform = (scale, 0, 0, -scale, x * scale, -y * scale)
        if not raster.draw_glyph_or_fail(font, info.codepoint):
            raise ValueError("the font has no drawable outline for a character")
    if not xs:
        raise ValueError("sample text has no visible outlines")
    left = math.floor(min(xs) * scale) - padding
    top = math.floor(-max(ys) * scale) - padding
    width = math.ceil(max(xs) * scale) + padding - left
    height = math.ceil(-min(ys) * scale) + padding - top
    if max(width, height) > 16384 or width * height > 8_388_608:
        raise ValueError("preview too large, reduce the text length, font size or padding")
    raster.extents = hb.RasterExtents(left, top, width, height, 0)
    image = raster.render()
    if image is None:
        raise ValueError("could not render the font preview")
    return image


def _rgb(value, name):
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise ValueError(f"{name} needs a six-digit hex code such as #224488")
    return bytes.fromhex(value[1:])


def _save_png(path, image, ink, paper):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    if paper is None:
        paper, ink = ink + b"\x00", ink + b"\xff"
    colors = [bytes((a * fg + (255 - a) * bg + 127) // 255 for fg, bg in zip(ink, paper))
              for a in range(256)]
    pixels = image.buffer
    size = image.extents
    header = struct.pack(">IIBBBBB", size.width, size.height, 8, 6 if len(ink) == 4 else 2, 0, 0, 0)
    raw = bytearray()
    for start in range(0, size.height * size.stride, size.stride):
        raw.append(0)
        raw.extend(b"".join(colors[a] for a in pixels[start:start + size.width]))
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", header))
        f.write(chunk(b"IDAT", zlib.compress(raw)))
        f.write(chunk(b"IEND", b""))


def _script(char):
    buf = hb.Buffer()
    buf.add_str(char)
    buf.guess_segment_properties()
    return buf.script


def render_text(inp, s, out_dir):
    text = s.get("text", "ABC")
    if len(text) > 256 or not text.strip() or text.splitlines() != [text]:
        raise ValueError("provide one line of visible text up to 256 characters")
    directions = {unicodedata.bidirectional(char) for char in text}
    if directions & {"R", "AL"} and directions & {"L", "EN", "AN"}:
        raise ValueError("mixed-direction text is unsupported, preview each writing direction separately")
    scripts = {_script(char) for char in set(text)}
    if len(scripts - {None}) > 1:
        raise ValueError("mixed-script text is unsupported, preview each script separately")
    ink = _rgb(s.get("color", "#111111"), "color")
    background = s.get("background", "#ffffff")
    paper = None if background == "transparent" else _rgb(background, "background")
    font, buf = _layout(inp, text, s.get("direction", "auto"))
    image = _rasterize(font, buf, s.get("font_size", 96), s.get("padding", 24))
    path = os.path.join(out_dir, "preview.png")
    _save_png(path, image, ink, paper)
    props = {"width": image.extents.width, "height": image.extents.height, "has_alpha": paper is None,
             "glyph_count": len(buf.glyph_infos), "direction": str(buf.direction)}
    return {"image": {"path": path, "format": "png", "props": props}}


HANDLERS = {
    "font.render.text": render_text,
    "font.shape.measure": shape_measure,
    "font.shape.text": shape_text,
}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap not in HANDLERS:
        raise LookupError(cap)
    return {"outputs": HANDLERS[cap](params["inputs"]["font"]["path"],
                                     params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    try:
        ver = importlib.metadata.version("uharfbuzz")
    except Exception:
        ver = "0.57.0"
    return {"provider": PROVIDER, "upstream_version": ver,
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
            resp = _error(rid, "provider.unsupported", f"harfbuzz does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a valid font file")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
