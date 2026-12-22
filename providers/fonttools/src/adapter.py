"""fontTools provider: speaks provider-protocol@1 for font conversion, subsetting, inspection, and SVG export."""
import io
import json
import os
import sys

import fontTools
from fontTools import subset as ft_subset
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.qu2cuPen import Qu2CuPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

PROVIDER = "fonttools"


def _name(font, name_id):
    table = font.get("name")
    if not table:
        return None
    rec = table.getDebugName(name_id)
    return rec


def convert_web(inp, s, out_dir):
    fmt = s.get("format", "woff2")
    out = os.path.join(out_dir, f"font.{fmt}")
    with TTFont(inp) as font:
        font.flavor = fmt
        font.save(out)
        glyphs = len(font.getGlyphOrder())
    return {"font": {"path": out, "format": fmt,
                     "props": {"format": fmt, "glyphs": glyphs, "bytes": os.path.getsize(out)}}}


def convert_desktop(inp, s, out_dir):
    with TTFont(inp) as font:
        is_otf = "CFF " in font or "CFF2" in font
        fmt = "otf" if is_otf else "ttf"
        out = os.path.join(out_dir, f"font.{fmt}")
        font.flavor = None
        font.save(out)
        glyphs = len(font.getGlyphOrder())
    return {"font": {"path": out, "format": fmt,
                     "props": {"format": fmt, "glyphs": glyphs, "bytes": os.path.getsize(out)}}}


def glyphs_to_svg(inp, s, out_dir):
    text = str(s.get("text", "ABC")) or "A"
    with TTFont(inp) as font:
        cmap = font.getBestCmap() or {}
        missing = "".join(ch for ch in dict.fromkeys(text) if ord(ch) not in cmap)
        if missing:  # a box would be drawn in their place
            raise ValueError(f"the font does not have these characters: {missing!r}. Use a font that has them")
        glyph_set = font.getGlyphSet()
        upm = int(font["head"].unitsPerEm) if "head" in font else 1000
        asc = int(font["hhea"].ascent) if "hhea" in font else round(upm * 0.8)
        desc = int(font["hhea"].descent) if "hhea" in font else -round(upm * 0.2)
        hmtx = font["hmtx"].metrics if "hmtx" in font else {}

        paths = []
        cursor_x = 0
        for ch in text:
            gname = cmap[ord(ch)]
            if gname in glyph_set:
                pen = SVGPathPen(glyph_set)
                glyph_set[gname].draw(pen)
                d = pen.getCommands()
                if d:
                    paths.append(f'  <path d="{d}" transform="translate({cursor_x}, {asc}) scale(1, -1)"/>')
                adv = hmtx.get(gname, (upm // 2, 0))[0]
            else:
                adv = upm // 2
            cursor_x += adv

    width = max(upm // 2, cursor_x)
    height = max(upm, asc - desc)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}">\n'
        + "\n".join(paths)
        + "\n</svg>\n"
    )
    out = os.path.join(out_dir, "glyphs.svg")
    with open(out, "w", encoding="utf-8") as f:
        f.write(svg)
    return {"vector": {"path": out, "format": "svg",
                       "props": {"characters": len(text), "paths": len(paths), "viewBox": f"0 0 {width} {height}"}}}


def edit_rename(inp, s, out_dir):
    family = str(s.get("family", "Custom Font")).strip()
    style = str(s.get("style", "Regular")).strip()
    full = f"{family} {style}".strip() if style.lower() != "regular" else family
    ps = "".join(c for c in f"{family}-{style}" if c.isalnum() or c == "-")[:63]
    with TTFont(inp) as font:
        fmt = font.flavor or ("otf" if ("CFF " in font or "CFF2" in font) else "ttf")
        name_table = font["name"]
        # Drop other platforms and languages too, or some systems keep showing the old name.
        for nid in (1, 2, 3, 4, 6, 16, 17, 18, 21, 22, 25):
            name_table.removeNames(nameID=nid)
        for nid, val in ((1, family), (2, style), (3, ps), (4, full), (6, ps), (16, family), (17, style)):
            name_table.setName(val, nid, 3, 1, 0x409)
        out = os.path.join(out_dir, f"renamed.{fmt}")
        font.save(out)
    return {"font": {"path": out, "format": fmt,
                     "props": {"family": family, "style": style, "format": fmt}}}


def inspect_coverage(inp, s, out_dir):
    sample = str(s.get("text", "ABC"))
    with TTFont(inp) as font:
        cmap = font.getBestCmap() or {}
        codepoints = sorted(cmap.keys())
        missing = sorted({ch for ch in sample if ord(ch) not in cmap})
        covered = sorted({ch for ch in sample if ord(ch) in cmap})
    report = {
        "codepoint_count": len(codepoints),
        "sample_checked": sample,
        "covered": covered,
        "missing": missing,
        "all_covered": len(missing) == 0,
        "codepoints_hex": [f"U+{cp:04X}" for cp in codepoints],
    }
    out = os.path.join(out_dir, "coverage.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    return {"coverage": {"path": out, "format": "json",
                         "props": {"codepoint_count": len(codepoints), "all_covered": report["all_covered"]}}}


def inspect_metadata(inp, s, out_dir):
    with TTFont(inp) as font:
        axes = []
        if "fvar" in font:
            axes = [{"tag": a.axisTag, "min": a.minValue, "default": a.defaultValue, "max": a.maxValue}
                    for a in font["fvar"].axes]
        meta = {
            "family": _name(font, 1),
            "style": _name(font, 2),
            "full_name": _name(font, 4),
            "version": _name(font, 5),
            "postscript_name": _name(font, 6),
            "license": _name(font, 13),
            "flavor": font.flavor or ("otf" if ("CFF " in font or "CFF2" in font) else "ttf"),
            "glyph_count": len(font.getGlyphOrder()),
            "units_per_em": int(font["head"].unitsPerEm) if "head" in font else None,
            "tables": sorted(font.keys()),
            "variable_axes": axes,
        }
    out = os.path.join(out_dir, "metadata.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    return {"metadata": {"path": out, "format": "json",
                         "props": {"family": meta["family"], "glyph_count": meta["glyph_count"], "flavor": meta["flavor"]}}}


def subset_characters(inp, s, out_dir):
    text = str(s.get("text", "ABC"))
    unicodes = str(s.get("unicodes", "")).strip()
    fmt = s.get("format", "woff2")
    out = os.path.join(out_dir, f"subset.{fmt}")
    options = ft_subset.Options()
    options.flavor = None if fmt == "ttf" else fmt
    subsetter = ft_subset.Subsetter(options=options)
    subsetter.populate(text=text, unicodes=ft_subset.parse_unicodes(unicodes) if unicodes else [])
    with TTFont(inp) as font:
        before = len(font.getGlyphOrder())
        subsetter.subset(font)
        after = len(font.getGlyphOrder())
        ft_subset.save_font(font, out, options)
    return {"font": {"path": out, "format": fmt,
                     "props": {"format": fmt, "glyphs_before": before, "glyphs_after": after,
                               "bytes": os.path.getsize(out)}}}


def convert_outlines(inp, s, out_dir):
    target = str(s.get("target", "otf")).lower()
    tol = float(s.get("tolerance", 1.0))
    out = os.path.join(out_dir, f"outlines.{target}")
    with TTFont(inp) as font:
        is_cff = "CFF " in font or "CFF2" in font
        if (target == "otf" and is_cff) or (target == "ttf" and not is_cff):
            font.flavor = None
            font.save(out)
            glyphs = len(font.getGlyphOrder())
            return {"font": {"path": out, "format": target,
                             "props": {"format": target, "glyphs": glyphs, "converted": False,
                                       "bytes": os.path.getsize(out)}}}
        if "fvar" in font:
            from fontTools.varLib import instancer
            instancer.instantiateVariableFont(font, {}, inplace=True, static=True)
        if target == "otf" and font.getGlyphOrder()[0] != ".notdef":
            # CFF requires the first glyph to be named .notdef; reload without names to get it.
            font["post"].formatType = 3.0
            buf = io.BytesIO()
            font.flavor = None
            font.save(buf)
            font = TTFont(buf)
        gs = font.getGlyphSet()
        order = font.getGlyphOrder()
        upm = int(font["head"].unitsPerEm)
        hmtx = font["hmtx"]
        # Only the outline tables are replaced, so layout, naming and metrics survive.
        fb = FontBuilder(font=font)

        if target == "otf":
            charstrings = {}
            for gname in order:
                t2 = T2CharStringPen(hmtx[gname][0], gs)
                pen = Qu2CuPen(t2, max_err=tol, all_cubic=True)
                gs[gname].draw(pen)
                charstrings[gname] = t2.getCharString()
            family = _name(font, 1) or "Font"
            style = _name(font, 2) or "Regular"
            ps_name = "".join(c for c in f"{family}-{style}" if c.isalnum() or c == "-")[:63] or "Font-Regular"
            for tag in ("glyf", "loca", "fpgm", "prep", "cvt ", "gasp", "hdmx", "LTSH", "VDMX", "DSIG"):
                if tag in font:
                    del font[tag]
            fb.isTTF = False
            font.sfntVersion = "OTTO"
            fb.setupCFF(psName=ps_name, fontInfo={"FullName": f"{family} {style}",
                                                  "FontMatrix": [1 / upm, 0, 0, 1 / upm, 0, 0]},
                        charStringsDict=charstrings, privateDict={})
            fb.setupMaxp()
        else:
            glyf = {}
            for gname in order:
                tt = TTGlyphPen(gs)
                pen = Cu2QuPen(tt, max_err=tol, reverse_direction=True)
                gs[gname].draw(pen)
                glyf[gname] = tt.glyph()
            for tag in ("CFF ", "CFF2", "VORG", "DSIG"):
                if tag in font:
                    del font[tag]
            fb.isTTF = True
            font.sfntVersion = "\x00\x01\x00\x00"
            fb.setupGlyf(glyf)
            for gname, glyph in font["glyf"].glyphs.items():
                hmtx[gname] = (hmtx[gname][0], getattr(glyph, "xMin", 0))
            fb.setupMaxp()
            post = font["post"]
            post.formatType, post.extraNames, post.mapping = 2.0, [], {}

        font.flavor = None
        font.save(out)
        glyphs = len(order)
    return {"font": {"path": out, "format": target,
                     "props": {"format": target, "glyphs": glyphs, "converted": True,
                               "bytes": os.path.getsize(out)}}}


def instance_static(inp, s, out_dir):
    axes_raw = str(s.get("axes", "wght=400")).strip()
    coords = {}
    for pair in axes_raw.split(","):
        if not pair.strip():
            continue
        k, sep, v = pair.partition("=")
        k = k.strip()
        if not sep or not k:
            raise ValueError(f"axes needs axis=value pairs such as wght=700, got {pair.strip()!r}")
        coords[k] = float(v.strip())
    with TTFont(inp) as font:
        fmt = "otf" if ("CFF " in font or "CFF2" in font) else "ttf"
        out = os.path.join(out_dir, f"static.{fmt}")
        instantiated = "fvar" in font
        if instantiated:
            from fontTools.varLib import instancer
            valid_axes = {a.axisTag for a in font["fvar"].axes}
            filtered = {k: v for k, v in coords.items() if k in valid_axes}
            unknown = sorted(set(coords) - valid_axes)
            if unknown and axes_raw != "wght=400":  # the default may name an axis the font lacks
                raise ValueError(f"the font has no axis {', '.join(unknown)}; it has {', '.join(sorted(valid_axes))}")
            instancer.instantiateVariableFont(font, filtered, inplace=True, static=True)
        font.flavor = None
        font.save(out)
        glyphs = len(font.getGlyphOrder())
    return {"font": {"path": out, "format": fmt,
                     "props": {"format": fmt, "glyphs": glyphs, "instantiated": instantiated,
                               "bytes": os.path.getsize(out)}}}


HANDLERS = {
    "font.convert.web": convert_web,
    "font.convert.desktop": convert_desktop,
    "font.convert.outlines": convert_outlines,
    "font.convert.glyphs-to-svg": glyphs_to_svg,
    "font.edit.rename": edit_rename,
    "font.inspect.coverage": inspect_coverage,
    "font.inspect.metadata": inspect_metadata,
    "font.instance.static": instance_static,
    "font.subset.characters": subset_characters,
}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap not in HANDLERS:
        raise LookupError(cap)
    return {"outputs": HANDLERS[cap](params["inputs"]["font"]["path"],
                                     params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": fontTools.__version__,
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
            resp = _error(rid, "provider.unsupported", f"fonttools does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a valid font file")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
