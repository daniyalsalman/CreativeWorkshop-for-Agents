"""ColorAide provider: speaks provider-protocol@1 (JSON-RPC 2.0, one JSON object per line on stdio).

This file is the whole adapter. It knows ColorAide and the protocol; it knows nothing about
the rest of CreativeWorkshop.
"""
import json
import math
import os
import random
import re
import sys
import xml.etree.ElementTree as ET

import coloraide
from coloraide import Color

PROVIDER = "coloraide"


# ---------------------------------------------------------------- helpers

def _read_json(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def _color(text):
    """A colour as people paste it: with spaces around it, or a hex code without its #."""
    text = text.strip()
    bare = re.fullmatch(r"(?:[0-9a-fA-F]{3,4}){1,2}", text)
    return Color("#" + text if bare else text)


def _read_gpl(path):
    """The palette file of GIMP, Inkscape and Krita: red, green, blue and an optional name on each line."""
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        lines = f.read().splitlines()
    if not lines or not lines[0].startswith("GIMP Palette"):
        return None
    rows = [re.match(r"\s*(\d+)\s+(\d+)\s+(\d+)(?:\s+(.*\S))?", line) for line in lines[1:]]
    return [{"rgb": [int(row[n]) for n in (1, 2, 3)], **({"name": row[4]} if row[4] else {})} for row in rows if row]


def _write_json(output_dir, name, payload, props):
    path = os.path.join(output_dir, f"{name}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
        f.write("\n")
    return {"path": path, "format": "json", "props": props}


def _color_string(payload, key="color"):
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get(key), str):
        return payload[key]
    raise ValueError(f"expected a colour string or a JSON object with a string {key!r} field")


def _to_srgb(color, mapping="oklch-chroma"):
    # fit() maps into the sRGB gamut but may leave the colour in its current space,
    # so convert afterwards before reading the sRGB channels.
    return color.clone().fit("srgb", method=mapping).convert("srgb")


def _rgb8(srgb):
    channels = [max(0.0, min(1.0, float(v))) for v in srgb.coords(nans=False)[:3]]
    return [int(round(v * 255)) for v in channels]


def _hex(rgb):
    return "#" + "".join(f"{v:02x}" for v in rgb)


def _swatch(color, mapping="oklch-chroma", source=None):
    srgb = _to_srgb(color, mapping)
    rgb = _rgb8(srgb)
    swatch = {"hex": _hex(rgb), "rgb": rgb}
    if isinstance(source, dict):
        for keep in ("name", "share"):
            if keep in source:
                swatch[keep] = source[keep]
    if color.alpha() < 1.0:
        swatch["alpha"] = round(float(color.alpha()), 4)
    return swatch


def _channel(value, maximum):
    number = float(value)
    if isinstance(value, bool) or not math.isfinite(number):
        raise ValueError("palette RGB and alpha channels must be finite numbers")
    return max(0.0, min(maximum, number)) / maximum


def _swatch_color(item):
    if isinstance(item, str):
        return _color(item), None
    if not isinstance(item, dict):
        raise ValueError("palette colours must be strings or objects with hex or rgb")
    if isinstance(item.get("hex"), str):
        color = _color(item["hex"])
    elif isinstance(item.get("rgb"), list) and len(item["rgb"]) == 3:
        color = Color("srgb", [_channel(v, 255.0) for v in item["rgb"]])
    else:
        raise ValueError("palette colours need a 'hex' or a three-number 'rgb' field")
    if "alpha" in item:
        color = color.set("alpha", _channel(item["alpha"], 1.0))
    return color, item


def _load_palette(path):
    items = _read_gpl(path)
    if items is None:
        payload = _read_json(path)
        items = payload.get("colors") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        raise ValueError("palette must contain a non-empty 'colors' list")
    return [_swatch_color(item) for item in items]


def _write_palette(output_dir, swatches, extra_props=None):
    payload = {"colors": swatches, "count": len(swatches)}
    path = os.path.join(output_dir, "palette.palette")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
        f.write("\n")
    props = {"count": len(swatches), "colors": [s["hex"] for s in swatches]}
    if extra_props:
        props.update(extra_props)
    return {"path": path, "format": "palette", "props": props}


# ---------------------------------------------------------------- pattern geometry
# Each style draws one period; _pattern_wrap repeats it across the edges, so every style is seamless.

def _pattern_ring(x, y, radius, count, turn=0.0, stretch=1.0):
    radii = radius if isinstance(radius, list) else [radius] * count
    return [(x + r * math.cos(turn + 2 * math.pi * n / count),
             y + r * stretch * math.sin(turn + 2 * math.pi * n / count)) for n, r in enumerate(radii)]


def _pattern_dots(rng, size, cells):
    cell = size / cells
    return [("circle", (i + 0.5 + 0.5 * (rng.random() - 0.5)) * cell, (j + 0.5 + 0.5 * (rng.random() - 0.5)) * cell,
             cell * (0.18 + 0.22 * rng.random())) for j in range(cells) for i in range(cells)]


def _pattern_blobs(rng, size, cells):
    cell = size / cells
    shapes = []
    for j in range(cells):
        for i in range(cells):
            x = (i + 0.5 + 0.4 * (rng.random() - 0.5)) * cell
            y = (j + 0.5 + 0.4 * (rng.random() - 0.5)) * cell
            radii = [cell * (0.25 + 0.25 * rng.random()) for _ in range(7)]
            shapes.append(("curve", _pattern_ring(x, y, radii, 7, rng.random() * math.pi)))
    return shapes


def _pattern_stripes(rng, size, cells):
    width = size / cells
    return [("polygon", [(k * width, 0), ((k + 1) * width, 0), ((k + 1) * width - size, size),
                         (k * width - size, size)]) for k in range(cells)]


def _pattern_waves(rng, size, cells):
    height = size / cells
    swing = height * (0.2 + 0.2 * rng.random())       # under half a band, so two edges never cross
    bends = 1 + int(rng.random() * 3)
    phases = [rng.random() * 0.5 for _ in range(cells)]
    steps = 24 * bends

    def edge(k):
        return [(size * n / steps,
                 k * height + swing * math.sin(2 * math.pi * (bends * n / steps + phases[k % cells])))
                for n in range(steps + 1)]

    return [("polygon", edge(k) + edge(k + 1)[::-1]) for k in range(cells)]


def _pattern_triangles(rng, size, cells):
    cell = size / cells
    nudge = [[(0.7 * (rng.random() - 0.5), 0.7 * (rng.random() - 0.5)) for _ in range(cells)] for _ in range(cells)]

    def point(i, j):
        dx, dy = nudge[j % cells][i % cells]
        return (i + dx) * cell, (j + dy) * cell

    shapes = []
    for j in range(cells):
        for i in range(cells):
            a, b, c, d = point(i, j), point(i + 1, j), point(i + 1, j + 1), point(i, j + 1)
            halves = ([a, b, c], [a, c, d]) if rng.random() < 0.5 else ([a, b, d], [b, c, d])
            shapes += [("polygon", half) for half in halves]
    return shapes


def _pattern_hex_rows(cells):
    """The even number of rows that brings a tile of regular hexagons closest to square."""
    return max(2, 2 * round(cells / math.sqrt(3)))


def _pattern_height(style, size, cells):
    if style != "hexagons":
        return size
    return round(_pattern_hex_rows(cells) * size / cells * math.sqrt(3) / 2)


def _pattern_hexagons(rng, size, cells):
    # an even number of rows lets the half step of every other row repeat
    rows = _pattern_hex_rows(cells)
    across, down = size / cells, _pattern_height("hexagons", size, cells) / rows
    return [("polygon", [(x * across, y * down) for x, y in
                         ((i + (j % 2) / 2 + dx, j + dy) for dx, dy in
                          ((0, -2 / 3), (0.5, -1 / 3), (0.5, 1 / 3), (0, 2 / 3), (-0.5, 1 / 3), (-0.5, -1 / 3)))])
            for j in range(rows) for i in range(cells)]


_PATTERN_STYLES = {"dots": _pattern_dots, "blobs": _pattern_blobs, "stripes": _pattern_stripes,
                   "waves": _pattern_waves, "triangles": _pattern_triangles, "hexagons": _pattern_hexagons}


def _pattern_bounds(shape):
    if shape[0] == "circle":
        _, x, y, r = shape
        return x - r, y - r, x + r, y + r
    # the curve through the points can bulge past them a little, so leave room
    spare = 0.0
    xs, ys = [p[0] for p in shape[1]], [p[1] for p in shape[1]]
    if shape[0] == "curve":
        spare = 0.25 * max(max(xs) - min(xs), max(ys) - min(ys))
    return min(xs) - spare, min(ys) - spare, max(xs) + spare, max(ys) + spare


def _pattern_shifted(shape, dx, dy):
    if shape[0] == "circle":
        return "circle", shape[1] + dx, shape[2] + dy, shape[3]
    return shape[0], [(x + dx, y + dy) for x, y in shape[1]]


def _pattern_wrap(shape, size, repeat=1, height=None):
    """Every copy of a shape, one tile apart, that shows on a picture `repeat` tiles wide and high."""
    height = height or size
    copies = []
    for dy in range(-height, height * (repeat + 1), height):
        for dx in range(-size, size * (repeat + 1), size):
            copy = _pattern_shifted(shape, dx, dy)
            left, top, right, bottom = _pattern_bounds(copy)
            if right > 1e-6 and bottom > 1e-6 and left < size * repeat - 1e-6 and top < height * repeat - 1e-6:
                copies.append(copy)
    return copies


def _pattern_points(shape):
    """The outline of any shape as straight edges, fine enough to look round."""
    if shape[0] == "polygon":
        return shape[1]
    if shape[0] == "circle":
        _, x, y, r = shape
        return _pattern_ring(x, y, r, 64)
    p, points = shape[1], []
    n = len(p)
    for i in range(n):      # the same smooth curve that _outline draws
        a, b, c, d = p[i - 1], p[i], p[(i + 1) % n], p[(i + 2) % n]
        one = (b[0] + (c[0] - a[0]) / 6, b[1] + (c[1] - a[1]) / 6)
        two = (c[0] - (d[0] - b[0]) / 6, c[1] - (d[1] - b[1]) / 6)
        for step in range(12):
            t = step / 12
            u = 1 - t
            points.append(tuple(u ** 3 * b[k] + 3 * u * u * t * one[k] + 3 * u * t * t * two[k] + t ** 3 * c[k]
                                for k in (0, 1)))
    return points


def _pattern_overlap(style, shape, by=0.5):
    """A tile grown a little under its neighbours, so smoothing leaves no hairline between them."""
    points = shape[1]
    if style == "waves":      # a long band: only its lower edge (the second half) needs to move
        half = len(points) // 2
        return "polygon", points[:half] + [(x, y + by) for x, y in points[half:]]
    cx, cy = (sum(p[k] for p in points) / len(points) for k in (0, 1))
    return "polygon", [(x + by * (x - cx) / (math.hypot(x - cx, y - cy) or 1),
                        y + by * (y - cy) / (math.hypot(x - cx, y - cy) or 1)) for x, y in points]


def _pattern_clip(shape, width, height):
    """The shape cut to the picture, so that nothing hangs over its edges. None when nothing is left."""
    left, top, right, bottom = _pattern_bounds(shape)
    if left >= 0 and top >= 0 and right <= width and bottom <= height:
        return shape                      # wholly inside: keep circles and curves as they are
    points = _pattern_points(shape)
    for axis, limit, sign in ((0, 0, 1), (0, width, -1), (1, 0, 1), (1, height, -1)):
        kept = []
        for i, b in enumerate(points):
            a = points[i - 1]
            a_in, b_in = sign * (a[axis] - limit) >= 0, sign * (b[axis] - limit) >= 0
            if a_in != b_in:
                t = (limit - a[axis]) / (b[axis] - a[axis])
                kept.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
            if b_in:
                kept.append(b)
        points = kept
        if len(points) < 3:
            return None
    return "polygon", points


def _pattern_layout(style, seed, size, cells):
    """([shapes of one period], the random source, for colouring them)."""
    rng = random.Random(seed)
    return _PATTERN_STYLES[style](rng, size, cells), rng


# ---------------------------------------------------------------- capabilities

def convert_values(params):
    s = params["settings"]
    text = _color_string(_read_json(params["inputs"]["color"]["path"]))
    source = _color(text)
    target = source.convert(s["space"])
    names = Color.CS_MAP[s["space"]].channels
    values = dict(zip(names, target.coords(nans=False)))
    values["alpha"] = target.alpha(nans=False)
    srgb = _to_srgb(source, s["mapping"])
    rgb = _rgb8(srgb)
    report = {
        "input": text,
        "space": s["space"],
        "values": values,
        "css": target.to_string(fit=s["mapping"]),
        "hex": _hex(rgb),
        "rgb": rgb,
        "in_srgb_gamut": source.in_gamut("srgb"),
    }
    out = _write_json(params["output_dir"], "converted", report,
                      {"space": s["space"], "hex": report["hex"]})
    return {"outputs": {"converted": out}}


def accessibility_contrast(params):
    payload = _read_json(params["inputs"]["colors"]["path"])
    if not isinstance(payload, dict):
        raise ValueError("expected a JSON object with foreground and background colours")
    foreground, background = payload.get("foreground"), payload.get("background")
    if not isinstance(foreground, str) or not isinstance(background, str):
        raise ValueError("contrast JSON needs string 'foreground' and 'background' fields")
    front, back = _color(foreground), _color(background)
    if back.alpha(nans=False) < 1:
        raise ValueError("the background is see-through, so its contrast depends on what is behind it. "
                         "Give the solid colour that people see")
    ratio = Color.layer([front, back]).contrast(back)
    passes = {
        "aa_normal": ratio >= 4.5,
        "aa_large": ratio >= 3.0,
        "aaa_normal": ratio >= 7.0,
        "aaa_large": ratio >= 4.5,
    }
    report = {"foreground": foreground, "background": background,
              "ratio": math.floor(ratio * 100 + 1e-9) / 100, "passes": passes}
    out = _write_json(params["output_dir"], "contrast", report,
                      {"ratio": report["ratio"], "aa_normal": passes["aa_normal"],
                       "aaa_normal": passes["aaa_normal"]})
    return {"outputs": {"report": out}}


def accessibility_simulate_cvd(params):
    s = params["settings"]
    entries = _load_palette(params["inputs"]["palette"]["path"])
    swatches = []
    for color, item in entries:
        changed = color.filter(s["condition"], s["amount"], method=s["method"])
        swatches.append(_swatch(changed, source=item))
    out = _write_palette(params["output_dir"], swatches, {"condition": s["condition"]})
    return {"outputs": {"palette": out}}


def palette_harmony(params):
    s = params["settings"]
    text = _color_string(_read_json(params["inputs"]["color"]["path"]))
    base = _color(text)
    options = {"count": s["count"]} if s["harmony"] == "mono" else {}
    colors = base.harmony(s["harmony"], space=s["space"], **options)
    swatches = [_swatch(color) for color in colors]
    out = _write_palette(params["output_dir"], swatches, {"harmony": s["harmony"]})
    return {"outputs": {"palette": out}}


def palette_scale(params):
    s = params["settings"]
    entries = _load_palette(params["inputs"]["palette"]["path"])
    if len(entries) < 2:
        raise ValueError("a palette needs at least two colours to build a scale")
    colors = [color for color, _ in entries]
    scaled = Color.steps(colors, steps=s["steps"], space=s["space"])
    swatches = [_swatch(color) for color in scaled]
    out = _write_palette(params["output_dir"], swatches, {"space": s["space"]})
    return {"outputs": {"palette": out}}


def palette_swatches(params):
    entries = _load_palette(params["inputs"]["palette"]["path"])
    size = params["settings"]["size"]
    columns = min(params["settings"]["columns"], len(entries))
    rows = (len(entries) + columns - 1) // columns
    width, height = columns * size, rows * size
    svg = ET.Element("svg", xmlns="http://www.w3.org/2000/svg", width=str(width), height=str(height),
                     viewBox=f"0 0 {width} {height}", attrib={"font-family": "DejaVu Sans Mono, Consolas, monospace"})
    ET.SubElement(svg, "title").text = f"Palette of {len(entries)} colours"
    ET.SubElement(svg, "rect", width="100%", height="100%", fill="#ffffff")
    for i, (color, item) in enumerate(entries):
        rgb = _rgb8(_to_srgb(color))
        code = _hex(rgb)
        alpha = color.alpha(nans=False)
        label = code if alpha == 1 else f"{code}{round(alpha * 255):02x}"
        visible = Color.layer([Color(code).set("alpha", alpha), "white"])
        ink = max(("#000000", "#ffffff"), key=visible.contrast)
        x, y = (i % columns) * size, (i // columns) * size
        tile = ET.SubElement(svg, "g", id=f"swatch-{i + 1}", fill=ink,
                             transform=f"translate({x} {y}) scale({size / 200})")
        ET.SubElement(tile, "rect", x="4", y="4", width="192", height="192", rx="10", fill=code,
                      stroke="#000000", attrib={"stroke-opacity": "0.1", "fill-opacity": str(alpha)})
        ET.SubElement(tile, "text", x="20", y="33", attrib={"font-size": "14"}).text = f"{i + 1:02d}"
        share = item.get("share") if item else None
        if type(share) in (int, float) and 0 <= share <= 1:
            ET.SubElement(tile, "text", x="180", y="33",
                          attrib={"font-size": "14", "text-anchor": "end"}).text = f"{share:.1%}"
        ET.SubElement(tile, "text", x="20", y="150",
                      attrib={"font-size": "30" if alpha == 1 else "26", "font-weight": "bold"}).text = label.upper()
        ET.SubElement(tile, "text", x="20", y="176",
                      attrib={"font-size": "14"}).text = f"RGB {rgb[0]} {rgb[1]} {rgb[2]}"

    path = os.path.join(params["output_dir"], "swatches.svg")
    ET.indent(svg)
    ET.ElementTree(svg).write(path, encoding="utf-8")
    props = {"width": width, "height": height, "count": len(entries), "columns": columns, "rows": rows}
    return {"outputs": {"vector": {"path": path, "format": "svg", "props": props}}}


def palette_export_tokens(params):
    entries = _load_palette(params["inputs"]["palette"]["path"])
    prefix = params["settings"]["prefix"].strip()
    if not prefix or prefix.startswith("$") or any(c in prefix for c in "{}."):
        raise ValueError("token prefix must be non-empty, cannot start with $ or contain braces or dots")
    tokens = {}
    for i, (color, item) in enumerate(entries, start=1):
        srgb = _to_srgb(color)
        value = {
            "colorSpace": "srgb",
            "components": [round(max(0.0, min(1.0, v)), 8) for v in srgb.coords(nans=False)],
            "alpha": round(srgb.alpha(nans=False), 8),
            "hex": _hex(_rgb8(srgb)),
        }
        token = {"$type": "color", "$value": value}
        if item and isinstance(item.get("name"), str) and item["name"].strip():
            token["$description"] = item["name"]
        tokens[f"{prefix}-{i}"] = token
    out = _write_json(params["output_dir"], "palette.tokens", tokens, {"count": len(tokens)})
    return {"outputs": {"tokens": out}}


def _outline(shape):
    """SVG path data: straight edges for a polygon, a smooth loop through the points for a curve."""
    kind, p = shape
    xy = lambda x, y: f"{round(x, 2):g} {round(y, 2):g}"
    if kind == "polygon":
        return "M" + "L".join(xy(*point) for point in p) + "Z"
    n = len(p)
    path = "M" + xy(*p[0])
    for i in range(n):
        a, b, c, d = p[i - 1], p[i], p[(i + 1) % n], p[(i + 2) % n]
        path += "C" + " ".join((xy(b[0] + (c[0] - a[0]) / 6, b[1] + (c[1] - a[1]) / 6),
                                xy(c[0] - (d[0] - b[0]) / 6, c[1] - (d[1] - b[1]) / 6), xy(*c)))
    return path + "Z"


def _paint(color):
    paint = {"fill": _hex(_rgb8(_to_srgb(color)))}
    alpha = color.alpha(nans=False)
    if alpha < 1:
        paint["fill-opacity"] = f"{alpha:.3f}"
    return paint


def generate_pattern(params):
    s = params["settings"]
    size, style, shade = s["size"], s["style"], s["shade"]
    entries = _load_palette(params["inputs"]["palette"]["path"])
    colors = [color for color, _ in entries]
    # a palette read from a picture says how much of it each colour covers: keep that balance
    shares = [item.get("share") if item else None for _, item in entries]
    if not all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in shares):
        shares = [1] * len(colors)
    background, inks, weights = colors[0], colors[1:], shares[1:]
    if not inks:      # one colour: draw with a lighter or darker version of it
        far = max((Color("white"), Color("black")), key=background.contrast)
        inks, weights = [background.mix(far, 0.35, space="oklab").set("alpha", background.alpha(nans=False))], [1]

    shapes, rng = _pattern_layout(style, s["seed"], size, s["cells"])
    tiled = style in ("stripes", "waves", "triangles", "hexagons")      # these leave no gaps
    if tiled:
        # A one-colour palette still needs the contrasting ink when shading is disabled.
        inks, weights = [background, *inks], [shares[0], *weights]

    def pick(avoid=()):
        choices = [i for i in range(len(inks)) if i not in avoid] or list(range(len(inks)))
        at = rng.random() * sum(weights[i] for i in choices)
        for i in choices:
            at -= weights[i]
            if at <= 0:
                break
        return i

    tile_height = _pattern_height(style, size, s["cells"])
    width, height = size * s["repeat"], tile_height * s["repeat"]
    svg = ET.Element("svg", xmlns="http://www.w3.org/2000/svg", width=str(width), height=str(height),
                     viewBox=f"0 0 {width} {height}")
    ET.SubElement(svg, "title").text = f"Seamless {style} pattern, seed {s['seed']}"
    # plain shapes on one canvas, with no references or nesting, so every SVG tool reads it the same way
    if s["background"] == "palette" and not tiled:
        ET.SubElement(svg, "rect", width=str(width), height=str(height), **_paint(background))

    chosen = []
    for n, shape in enumerate(shapes):
        # neighbouring bands differ, and so do the last and first, which meet across the edge
        avoid = set(chosen[-1:] + (chosen[:1] if n == len(shapes) - 1 else [])) if style in ("stripes", "waves") else ()
        chosen.append(pick(avoid))
        color = inks[chosen[-1]]
        if shade:
            light = color.convert("oklab")["lightness"] + shade * (2 * rng.random() - 1)
            color = color.convert("oklab").set("lightness", min(1.0, max(0.0, light)))
        paint = _paint(color)
        if tiled and "fill-opacity" not in paint:      # see-through tiles would darken where they overlap
            shape = _pattern_overlap(style, shape)
        for copy in _pattern_wrap(shape, size, s["repeat"], tile_height):
            copy = _pattern_clip(copy, width, height)
            if copy is None:
                continue
            if copy[0] == "circle":
                ET.SubElement(svg, "circle", cx=f"{copy[1]:.2f}", cy=f"{copy[2]:.2f}", r=f"{copy[3]:.2f}", **paint)
            else:
                ET.SubElement(svg, "path", d=_outline(copy), **paint)

    path = os.path.join(params["output_dir"], "pattern.svg")
    ET.ElementTree(svg).write(path, encoding="utf-8")
    props = {"width": width, "height": height, "tile": size, "style": style, "seed": s["seed"]}
    return {"outputs": {"vector": {"path": path, "format": "svg", "props": props}}}


CAPABILITIES = {
    "color.generate.pattern": generate_pattern,
    "color.convert.values": convert_values,
    "color.accessibility.contrast": accessibility_contrast,
    "color.accessibility.simulate-cvd": accessibility_simulate_cvd,
    "color.palette.harmony": palette_harmony,
    "color.palette.scale": palette_scale,
    "color.palette.swatches": palette_swatches,
    "color.palette.export-tokens": palette_export_tokens,
}


def invoke(params):
    capability = params["capability"].split("@")[0]
    if capability not in CAPABILITIES:
        raise LookupError(capability)
    return CAPABILITIES[capability](params)


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": coloraide.__version__,
            "bindings": [f"{name}@1" for name in CAPABILITIES]}


# ---------------------------------------------------------------- protocol loop

METHODS = {"describe": describe, "invoke": invoke}


def _error(request_id, code, message, fix):
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32000, "message": message,
                      "data": {"code": code, "message": message, "fix": fix}}}


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        request = json.loads(line)
        request_id = request.get("id")
        method = METHODS.get(request.get("method"))
        try:
            if method is None:
                response = _error(request_id, "protocol.unknown-method",
                                  f"unknown method {request.get('method')!r}", "use describe or invoke")
            else:
                response = {"jsonrpc": "2.0", "id": request_id, "result": method(request.get("params") or {})}
        except LookupError as exc:
            response = _error(request_id, "provider.unsupported",
                              f"coloraide does not implement {exc}", "check the bindings in machine.yaml")
        except Exception as exc:  # the provider must never crash the caller
            response = _error(request_id, "provider.failed", f"{type(exc).__name__}: {exc}",
                              "check that the input JSON holds valid colours and the settings are in range")
        sys.stdout.write(json.dumps(response) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
