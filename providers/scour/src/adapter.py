"""scour provider: SVG minification, recoloring, and tight viewBox cropping."""
import codecs
import functools
import itertools
import json
import math
import os
import re
import sys
import xml.etree.ElementTree as ET

from scour import scour as scour_mod

_SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", _SVG_NS)
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")

_NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _channel(text, full):
    """One number of an rgb() colour, as a share of its full value from 0 to 1."""
    number = text.removesuffix("%")
    if not _NUM_RE.fullmatch(number) or not math.isfinite(float(number)):
        raise ValueError("invalid colour channel")
    share = float(number) / (100 if text.endswith("%") else full)
    return max(0.0, min(1.0, share))


def _norm_hex(val):
    """One spelling for each solid colour: red, #f00, #ff0000ff and rgb(255, 0, 0) are all #ff0000.

    Anything else, see-through colours included, keeps its own spelling.
    """
    if not val:
        return ""
    s = val.strip().lower()
    solid = scour_mod.colors.get(s, s)
    if re.fullmatch(r"#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})", solid):
        h = solid[1:]
        if len(h) < 6:
            h = "".join(c * 2 for c in h)
        return "#" + h[:6] if h[6:] in ("", "ff") else s
    rgb = re.fullmatch(r"rgba?\(([^()]*)\)", solid)
    if rgb:
        if "," in rgb[1]:
            parts = [part.strip() for part in rgb[1].split(",")]
        else:
            channels, slash, alpha = rgb[1].partition("/")
            parts = channels.split()
            if len(parts) != 3:
                return s
            if slash:
                parts.append(alpha.strip())
        try:
            if len(parts) == 3 or (len(parts) == 4 and _channel(parts[3], 1) == 1):
                return "#" + "".join(f"{math.floor(_channel(part, 255) * 255 + 0.5):02x}" for part in parts[:3])
        except ValueError:  # not numbers, such as rgb(var(--brand))
            pass
    return s


def _recolor_value(val, src_norm, dst_hex):
    cur = _norm_hex(val)
    if not cur or cur in ("none", "transparent", "currentcolor") or cur.startswith("url("):
        return val, False
    if not src_norm or cur == src_norm:
        return dst_hex, True
    return val, False


# A colour set by a rule in a <style> block, as Illustrator and Figma write them: .cls-1{fill:#f00}
_CSS_COLOR = re.compile(r"(?<![\w-])((?:fill|stroke|stop-color)\s*:\s*)([^;{}!]*[^;{}!\s])", re.IGNORECASE)


def _is_style(elem):
    return isinstance(elem.tag, str) and elem.tag.split("}")[-1] == "style"


def _recolor_svg(svg_text, from_color, to_color):
    root = ET.fromstring(svg_text)
    src_norm = _norm_hex(from_color) if from_color else ""
    dst_hex = _norm_hex(to_color) or "#111111"
    changed = 0

    def recolor_rule(match):
        nonlocal changed
        value, did = _recolor_value(match.group(2), src_norm, dst_hex)
        changed += did
        return match.group(1) + value

    for elem in root.iter():
        if _is_style(elem):
            elem.text = _CSS_COLOR.sub(recolor_rule, elem.text or "")
        for attr in ("fill", "stroke", "stop-color"):
            if attr in elem.attrib:
                new_val, did = _recolor_value(elem.attrib[attr], src_norm, dst_hex)
                if did:
                    elem.attrib[attr] = new_val
                    changed += 1
        style = elem.attrib.get("style")
        if style:
            parts = []
            style_changed = False
            for item in style.split(";"):
                if ":" not in item:
                    if item.strip():
                        parts.append(item)
                    continue
                k, v = item.split(":", 1)
                if k.strip().lower() in ("fill", "stroke", "stop-color"):
                    new_v, did = _recolor_value(v, src_norm, dst_hex)
                    if did:
                        v = new_v
                        changed += 1
                        style_changed = True
                parts.append(f"{k.strip()}:{v.strip()}")
            if style_changed:
                elem.attrib["style"] = ";".join(parts)
    if changed == 0 and not src_norm:
        root.attrib["fill"] = dst_hex
        changed = 1
    return ET.tostring(root, encoding="unicode", xml_declaration=False), changed


def _f(val, default=0.0):
    if val is None:
        return default
    m = _NUM_RE.search(str(val))
    return float(m.group(0)) if m else default


def _arc(x1, y1, rx, ry, angle, large, sweep, x2, y2):
    """An arc as centre + across * cos(t) + down * sin(t), with t from start to start + span. None where it is a straight line."""
    rx, ry, phi = abs(rx), abs(ry), math.radians(angle)
    cos, sin = math.cos(phi), math.sin(phi)
    u = (cos * (x1 - x2) + sin * (y1 - y2)) / 2
    v = (cos * (y1 - y2) - sin * (x1 - x2)) / 2
    if not rx or not ry or not (u or v):
        return None
    grow = max(1.0, math.hypot(u / rx, v / ry))  # radii too small to reach are scaled up, as renderers do
    rx, ry = rx * grow, ry * grow
    num = (rx * ry) ** 2 - (rx * v) ** 2 - (ry * u) ** 2
    k = math.sqrt(max(0.0, num) / ((rx * v) ** 2 + (ry * u) ** 2))
    if bool(large) == bool(sweep):
        k = -k
    cu, cv = k * rx * v / ry, -k * ry * u / rx
    cx = cos * cu - sin * cv + (x1 + x2) / 2
    cy = sin * cu + cos * cv + (y1 + y2) / 2
    start = math.atan2((v - cv) / ry, (u - cu) / rx)
    span = (math.atan2((-v - cv) / ry, (-u - cu) / rx) - start) % math.tau
    if not sweep:
        span -= math.tau
    return [(cx, cy), (rx * cos, rx * sin), (-ry * sin, ry * cos)], (start, span)


def _arc_points(arc):
    """The leftmost, rightmost, top and bottom points an arc passes through."""
    ((cx, cy), (ax, ay), (bx, by)), (start, span) = arc
    pts = []
    for t in (math.atan2(bx, ax), math.atan2(by, ay)):
        for t in (t, t + math.pi):
            if (t - start if span > 0 else start - t) % math.tau <= abs(span):
                pts.append((cx + ax * math.cos(t) + bx * math.sin(t), cy + ay * math.cos(t) + by * math.sin(t)))
    return pts


def _path_points(d):
    """Points around the path, and its outline: [pieces, closed] per subpath, each piece an _arc or (Bezier points, None)."""
    tokens = re.findall(r"[A-Za-z]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d or "")
    pts = []
    i = 0
    cmd = ""
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    outline = [[[], False]]
    before, handle = "Z", (0.0, 0.0)  # the last command and control point, which S and T continue from
    while i < len(tokens):
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
            if cmd in ("Z", "z"):
                outline[-1][0].append(([(cx, cy), (sx, sy)], None))
                outline[-1][1] = True
                outline.append([[], False])
                cx, cy = sx, sy
                before = "Z"
                continue
        if not cmd:
            break
        u = cmd.upper()
        rel = cmd.islower()
        x0, y0, seen, arc = cx, cy, len(pts), None
        try:
            if u in ("M", "L", "T"):
                x, y = float(tokens[i]), float(tokens[i + 1])
                i += 2
                cx, cy = (cx + x, cy + y) if rel else (x, y)
                if u == "M":
                    sx, sy = cx, cy
                    cmd = "l" if rel else "L"
                    outline.append([[], False])
                pts.append((cx, cy))
            elif u == "H":
                x = float(tokens[i])
                i += 1
                cx = cx + x if rel else x
                pts.append((cx, cy))
            elif u == "V":
                y = float(tokens[i])
                i += 1
                cy = cy + y if rel else y
                pts.append((cx, cy))
            elif u == "C":
                vals = [float(tokens[i + k]) for k in range(6)]
                i += 6
                for k in (0, 2, 4):
                    px, py = (cx + vals[k], cy + vals[k + 1]) if rel else (vals[k], vals[k + 1])
                    pts.append((px, py))
                cx, cy = pts[-1]
            elif u in ("S", "Q"):
                vals = [float(tokens[i + k]) for k in range(4)]
                i += 4
                for k in (0, 2):
                    px, py = (cx + vals[k], cy + vals[k + 1]) if rel else (vals[k], vals[k + 1])
                    pts.append((px, py))
                cx, cy = pts[-1]
            elif u == "A":
                for k in (3, 4):  # minified paths glue the two flags to what follows: "0 011 1"
                    flag = tokens[i + k]
                    if len(flag) > 1 and flag[0] in "01":
                        tokens[i + k:i + k + 1] = [flag[0], flag[1:]]
                rx, ry, angle, large, sweep, x, y = [float(tokens[i + k]) for k in range(7)]
                i += 7
                if rel:
                    x, y = cx + x, cy + y
                arc = _arc(cx, cy, rx, ry, angle, large, sweep, x, y)
                pts.extend(_arc_points(arc) if arc else [])
                pts.append((x, y))
                cx, cy = x, y
            else:
                i += 1
        except (IndexError, ValueError):
            break
        if arc:
            outline[-1][0].append(arc)
        elif u != "M" and len(pts) > seen:
            curve = [(x0, y0)] + pts[seen:]
            if u in ("S", "T"):
                curve.insert(1, (2 * x0 - handle[0], 2 * y0 - handle[1]) if before in ("CS" if u == "S" else "QT") else (x0, y0))
            handle = curve[-2]
            outline[-1][0].append((curve, None))
        before = u
    return pts, outline


def _transform(value):
    """A transform attribute as one (a, b, c, d, e, f) matrix."""
    total = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", value or ""):
        v = [float(n) for n in _NUM_RE.findall(args)]
        if not v:
            continue
        m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        if name == "matrix" and len(v) == 6:
            m = tuple(v)
        elif name == "translate":
            m = (1.0, 0.0, 0.0, 1.0, v[0], v[1] if len(v) > 1 else 0.0)
        elif name == "scale":
            m = (v[0], 0.0, 0.0, v[1] if len(v) > 1 else v[0], 0.0, 0.0)
        elif name == "rotate":
            cos, sin = math.cos(math.radians(v[0])), math.sin(math.radians(v[0]))
            cx, cy = v[1:3] if len(v) > 2 else (0.0, 0.0)
            m = (cos, sin, -sin, cos, cx - cos * cx + sin * cy, cy - sin * cx - cos * cy)
        elif name == "skewX":
            m = (1.0, 0.0, math.tan(math.radians(v[0])), 1.0, 0.0, 0.0)
        elif name == "skewY":
            m = (1.0, math.tan(math.radians(v[0])), 0.0, 1.0, 0.0, 0.0)
        total = _compose(total, m)
    return total


def _compose(outer, inner):
    a, b, c, d, e, f = outer
    g, h, i, j, k, l = inner
    return (a * g + c * h, b * g + d * h, a * i + c * j, b * i + d * j, a * k + c * l + e, b * k + d * l + f)


# Presentation settings that can extend a shape beyond its geometry.
_STYLE = {"font-size": 16.0, "stroke": "none", "stroke-width": 1.0, "stroke-linejoin": "miter", "stroke-linecap": "butt",
          "stroke-miterlimit": 4.0, "stroke-dasharray": "none", "vector-effect": "none", "filter": "none"}
_LEAST = {"stroke-width": 0, "stroke-miterlimit": 1}
_UNITS = {"": 1.0, "px": 1.0, "pt": 96 / 72, "pc": 16.0, "in": 96.0, "cm": 96 / 2.54, "mm": 96 / 25.4, "q": 96 / 101.6}


def _length(value, em=16.0, full=100.0):
    """A length in user units, or None if it is not one. ex and ch count as a whole em, which is never too thin."""
    found = re.fullmatch(rf"({_NUM_RE.pattern})(%|[a-z]*)", value.strip().lower())
    unit = {**_UNITS, "em": em, "rem": em, "ex": em, "ch": em, "%": full / 100}.get(found[2]) if found else None
    return None if unit is None else float(found[1]) * unit


def _uncomment(css):
    """CSS without its comments. One that is never closed runs to the end."""
    return re.sub(r"/\*.*?(?:\*/|\Z)", "", css, flags=re.DOTALL)


def _declared(css):
    """The presentation settings in a list of CSS declarations: the plain ones and the !important ones."""
    plain, important = {}, {}
    for item in _uncomment(css).split(";"):
        name, _, value = item.partition(":")
        value, bang, _ = value.partition("!")
        name, value = name.strip().lower(), value.strip()
        if name != "filter" or "(" not in value:  # a URL fragment is a case-sensitive id
            value = value.lower()
        if name in _LEAST and value not in ("initial", "inherit", "unset", "revert", "revert-layer"):
            size = _length(value)
            if size is None or size < _LEAST[name]:  # renderers skip these, so a setting underneath still counts
                continue
        if name in _STYLE and value:
            (important if bang else plain)[name] = value
    return plain, important


def _style_rules(root, media):
    """The CSS rules about strokes and filters as (strength, selector, settings), listed under the last #id, .class or tag they ask for."""
    rules, order = {}, itertools.count()
    for elem in filter(_is_style, root.iter()):
        css = _uncomment(elem.text or "").replace("<!--", "").replace("-->", "")
        if not media:
            css = re.sub(r"@media[^{}@]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", css)
        for rule in css.split("}"):
            head, _, body = rule.rpartition("{")
            settings = _declared(body)
            for selector in re.split("[{;]", head)[-1].split(",") if any(settings) else ():
                parts = re.findall(r">|[^\s>]+", selector)
                strength = selector.count("#"), selector.count("."), sum(part[0] not in ".#*>" for part in parts), next(order)
                if parts:
                    rules.setdefault(re.split("(?=[.#])", parts[-1])[-1], []).append((strength, parts, settings))
    return rules


def _matches(elem, selector, parents):
    """Whether a selector of tags, .classes, #ids, spaces and > picks this element. Any other kind picks nothing."""
    if not selector:
        return False
    *above, last = selector
    tag, *marks = re.split(r"(?=[.#])", last)
    classes = (elem.get("class") or "").split()
    if tag not in ("", "*", elem.tag.split("}")[-1]) or not all(
            mark[1:] == elem.get("id") if mark[0] == "#" else mark[1:] in classes for mark in marks):
        return False
    if not above:
        return True
    elem = parents.get(elem)
    if above[-1] == ">":
        return elem is not None and _matches(elem, above[:-1], parents)
    while elem is not None and not _matches(elem, above, parents):
        elem = parents.get(elem)
    return elem is not None


def _own_style(elem, rules, parents):
    """The presentation settings on this element itself. Attributes give way to CSS rules, those to inline style, and all to !important."""
    keys = {"*", elem.tag.split("}")[-1], f"#{elem.get('id')}", *(f".{name}" for name in (elem.get("class") or "").split())}
    matching = sorted(rule for key in keys for rule in rules.get(key, ()) if _matches(elem, rule[1], parents))
    layers = [_declared(";".join(f"{name}:{elem.get(name)}" for name in _STYLE if elem.get(name))),
              *(settings for _, _, settings in matching), _declared(elem.get("style") or "")]
    own = {}
    for layer in (*(plain for plain, _ in layers), *(important for _, important in layers)):
        own.update(layer)
    if own.get("stroke-width", "").endswith("%"):  # a share of the canvas, which the crop changes: write down today's size
        view = elem
        while view in parents and not view.get("viewBox"):
            view = parents[view]
        own["stroke-width"] = f"{_length(own['stroke-width'], full=math.hypot(*_canvas(view)) / math.sqrt(2)):g}"
        elem.set("style", f"{elem.get('style') or ''};stroke-width:{own['stroke-width']}".lstrip(";"))
    return own


def _inherit(parent, own):
    """The settings an element is drawn with, given those of the element around it."""
    if not own and parent["vector-effect"] == parent["filter"] == "none":
        return parent
    style = {**parent, "vector-effect": "none", "filter": "none"}
    for name, value in sorted(own.items()):  # font-size comes first: widths in em need it
        if value == "initial":
            style[name] = _STYLE[name]
        elif name == "filter" and value == "inherit":
            style[name] = parent[name]
        elif value not in ("inherit", "unset", "revert", "revert-layer"):
            if name == "font-size":
                value = _length(value, style[name], style[name]) or style[name]
            style[name] = _length(value, style["font-size"]) if name in _LEAST else value
    return style


_NON_RENDERED = {"defs", "symbol", "clippath", "mask", "pattern", "marker", "lineargradient",
                 "radialgradient", "filter"}
_MAX_USES = 50_000


def _symbol_fit(symbol, use, canvas):
    """How a symbol's viewBox is scaled and aligned inside the <use> that draws it."""
    box = [float(n) for n in _NUM_RE.findall(symbol.get("viewBox") or "")]
    if len(box) != 4 or box[2] <= 0 or box[3] <= 0:
        return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    size = []
    for name, full in zip(("width", "height"), canvas):
        value = use.get(name) or symbol.get(name) or "100%"
        size.append(full * _f(value) / 100 if value.strip().endswith("%") else _f(value))
    sx, sy = size[0] / box[2], size[1] / box[3]
    align = symbol.get("preserveAspectRatio") or "xMidYMid"
    if "none" not in align:
        sx = sy = max(sx, sy) if "slice" in align else min(sx, sy)
    x, y = (0.0 if f"{axis}Min" in align else 1.0 if f"{axis}Max" in align else 0.5 for axis in ("x", "Y"))
    return (sx, 0.0, 0.0, sy, (size[0] - box[2] * sx) * x - box[0] * sx, (size[1] - box[3] * sy) * y - box[1] * sy)


def _canvas(root):
    """The size percentages refer to: the viewBox, else the width and height."""
    box = [float(n) for n in _NUM_RE.findall(root.get("viewBox") or "")]
    return box[2:] if len(box) == 4 else (_f(root.get("width"), 100.0), _f(root.get("height"), 100.0))


_IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _walk(root, media, fixed):
    """Shapes and filter regions in drawing order, including each instance drawn through <use>."""
    ids, canvas, uses = {e.get("id"): e for e in root.iter() if e.get("id")}, _canvas(root), itertools.count(1)
    rules, parents = _style_rules(root, media), {child: parent for parent in root.iter() for child in parent}
    own = functools.cache(lambda elem: _own_style(elem, rules, parents))

    @functools.cache
    def filters(value):
        refs = re.findall(r"""url\(\s*['"]?#([^'")\s]+)['"]?\s*\)""", value, re.I)
        return [ids[key] for key in refs if key in ids and ids[key].tag.split("}")[-1].lower() == "filter"]

    def walk(elem, matrix, style, drawing, active, use=None):
        tag = elem.tag.split("}")[-1].lower()
        if tag in _NON_RENDERED and not (tag == "symbol" and use is not None):
            return
        drawing = drawing | {f"#{elem.get('id')}"}
        local = _transform(elem.get("transform"))
        if tag == "use":
            local = _compose(local, (1.0, 0.0, 0.0, 1.0, _f(elem.get("x")), _f(elem.get("y"))))
        elif tag == "symbol":
            local = _compose(local, _symbol_fit(elem, use, canvas))
        matrix = _compose(matrix, local)
        style = _inherit(style, own(elem))

        # A filter measures the geometry in its own coordinates, before its rotation or scale.
        # Keep an independent box for every instance, even when two uses share the same XML.
        active = [(box, _compose(relative, local)) for box, relative in active]
        regions = [(flt, _empty_box()) for flt in filters(style["filter"])]
        active.extend((box, _IDENTITY) for _, box in regions)
        pts, outline = _shape_points(elem)
        for box, relative in active:
            _cover(box, pts, relative)
        yield pts, outline, matrix, style

        for child in elem:
            yield from walk(child, matrix, style, drawing, active)
        if tag == "use":
            link = (elem.get("href") or elem.get("{http://www.w3.org/1999/xlink}href") or "").strip()
            target = ids.get(link[1:]) if link.startswith("#") else None
            if target is not None and link not in drawing:
                if next(uses) > _MAX_USES:  # <use> inside <use> can double at every level
                    raise ValueError(f"this SVG repeats its artwork through <use> more than {_MAX_USES} times, too many to measure")
                yield from walk(target, matrix, style, drawing, active, elem)
        for flt, box in regions:
            if box[0] <= box[2]:
                yield _filter_region(flt, ids, box, canvas, fixed), "", matrix, style

    return walk(root, _IDENTITY, _STYLE, frozenset(), ())


def _trace(points, sweep, axes):
    """(x, y, direction x, direction y) along a piece of outline: its ends, wherever it turns back in x or y, and steps between."""
    if not sweep and max(math.dist(points[0], p) for p in points) < 1e-9:  # no length, or what rounding leaves of none
        return []
    if len(points) == 2:
        (x0, y0), (x1, y1) = points
        size = math.dist(*points)
        return [(x, y, (x1 - x0) / size, (y1 - y0) / size) for x, y in points]
    stops = [n / 32 for n in range(33)]
    if sweep:
        (centre, across, down), (start, span) = points, sweep

        def at(t):
            cos, sin = math.cos(start + span * t), math.sin(start + span * t)
            return [(c + a * cos + d * sin, span * (d * cos - a * sin)) for c, a, d in zip(centre, across, down)]

        for g, h in axes:
            turn = math.atan2(g * down[0] + h * down[1], g * across[0] + h * across[1]) - start
            stops += [(turn + n * math.pi) / span for n in range(-4, 5)]
    else:
        if len(points) == 3:  # the same curve with two control points
            a, b, c = points
            points = [a, *([(p + 2 * q) / 3 for p, q in zip(end, b)] for end in (a, c)), c]
        cubic = [(a, 3 * (b - a), 3 * (a - 2 * b + c), d - a + 3 * (b - c)) for a, b, c, d in zip(*points)]

        def at(t):
            return [(((k3 * t + k2) * t + k1) * t + k0, (3 * k3 * t + 2 * k2) * t + k1) for k0, k1, k2, k3 in cubic]

        for g, h in axes:
            k1, k2, k3 = (g * x + h * y for x, y in zip(cubic[0][1:], cubic[1][1:]))
            if k2 * k2 >= 3 * k3 * k1:
                q = -k2 - math.copysign(math.sqrt(k2 * k2 - 3 * k3 * k1), k2)
                stops += [over / under for over, under in ((q, 3 * k3), (k1, q)) if under]
    traced = []
    for t in sorted(t for t in stops if 0 <= t <= 1):
        (x, dx), (y, dy) = at(t)
        sides = [(dx, dy)]
        if math.hypot(dx, dy) < 1e-9:  # it stops here to turn round, or starts on its own control point: look just beside
            sides = [[slope for _, slope in at(near)] for near in (t - 1e-6, t + 1e-6) if 0 <= near <= 1]
        for dx, dy in sides:
            size = math.hypot(dx, dy)
            if size:
                traced.append((x, y, dx / size, dy / size))
    return traced


def _stroke_points(outline, matrix, style, covered):
    """Points around everything the stroke paints beyond the covered area, before the matrix: exact, or slightly outside it where
    a comment says so."""
    half, join, cap = style["stroke-width"] / 2, style["stroke-linejoin"], style["stroke-linecap"]
    limit, dashed = style["stroke-miterlimit"], style["stroke-dasharray"] != "none" and cap != "butt"
    axes = (matrix[0], matrix[2]), (matrix[1], matrix[3])
    margin = half * (limit + 1)  # no join or cap reaches further
    # The points of a round pen that end up furthest left, right, up and down
    rim = [(sign * g / size, sign * h / size) for g, h in axes if (size := math.hypot(g, h)) for sign in (1, -1)]
    pts = []

    def put(x, y, offsets, reach=1.0):
        pts.extend((x + dx * reach * half, y + dy * reach * half) for dx, dy in offsets)

    def turn(x, y, ax, ay, bx, by):
        """The round corner between arriving in direction a and leaving in direction b."""
        put(x, y, [(dx, dy) for dx, dy in rim if dx * ax + dy * ay >= 0 >= dx * bx + dy * by])

    def inside(points, sweep):
        for (g, h), shift, low, high in zip(axes, matrix[4:], covered[:2], covered[2:]):
            at, reach = [g * x + h * y for x, y in points], margin * math.hypot(g, h)
            if sweep:  # centre and radii
                at = [at[0] - abs(at[1]) - abs(at[2]), at[0] + abs(at[1]) + abs(at[2])]
            if min(at) + shift - reach < low or max(at) + shift + reach > high:
                return False
        return True

    for pieces, closed in outline:
        runs = []
        for points, sweep in pieces:
            if inside(points, sweep):  # neither the piece nor its corners need measuring, which spares large drawings minutes
                runs.append(None)
                continue
            run = _trace(points, sweep, axes)
            if run:
                runs.append(run)
            for (x0, y0, ax, ay), (x1, y1, bx, by) in zip(run, run[1:]):
                a, b = [(-ay, ax), (ay, -ax)], [(-by, bx), (by, -bx)]
                put(x0, y0, a)
                put(x1, y1, b)
                bend, step = abs(math.atan2(ax * by - ay * bx, ax * bx + ay * by)), math.dist((x0, y0), (x1, y1))
                if bend * half * 2 > step:  # bends tighter than the pen, so an edge can swing out between these two
                    # Slightly outside it. On the tightest Bezier bends renderers, Chrome too, paint up to 4% too wide
                    loose = 1.04 if bend * half > step * 4 and not sweep else 1.0
                    put(x0, y0, a + b, loose)
                    put(x1, y1, a + b, loose)
                    if bend > 1.5:
                        put(x0, y0, rim, loose)
                if dashed:  # a dash can end anywhere, so there is a cap everywhere
                    square = [(u * ax - v * ay, u * ay + v * ax) for u, v in _box(-1, -1, 1, 1)]
                    for x, y in (x0, y0), (x1, y1):
                        if cap == "round" or len(points) > 2:  # square caps on a curve point anywhere: a circle around them
                            put(x, y, rim, 1 if cap == "round" else math.sqrt(2))
                        else:
                            put(x, y, square)
        if pieces and not runs and cap != "butt":  # a dot: it has no length, but its caps show
            put(*pieces[0][0][0], rim if cap == "round" else _box(-1, -1, 1, 1))
        for run, following in zip(runs, runs[1:] + runs[:1] if closed else runs[1:]):
            if not run or not following:
                continue
            (x, y, ax, ay), (_, _, bx, by) = run[-1], following[0]
            if join == "round":
                turn(x, y, ax, ay, bx, by)
            elif join != "bevel":
                dot, side = ax * bx + ay * by, -1 if ax * by - ay * bx > 0 else 1
                cos, sin = math.sqrt(max(0.0, 1 + dot) / 2), math.sqrt(max(0.0, 1 - dot) / 2)  # of half the turn
                # How far both edges run on past the corner. 1 / cos is the miter length that the limit applies to
                past = sin / cos if limit * cos >= 1 else (limit - cos) / sin if join == "miter-clip" else 0.0
                put(x, y, [(past * ax - side * ay, past * ay + side * ax), (-past * bx - side * by, -past * by + side * bx)])
        if runs and not closed:
            for run, end, way in (runs[0], 0, -1), (runs[-1], -1, 1):
                if not run:
                    continue
                x, y, dx, dy = run[end]
                dx, dy = way * dx, way * dy
                if cap == "round":
                    turn(x, y, dx, dy, -dx, -dy)
                elif cap == "square":
                    put(x, y, [(dx - dy, dy + dx), (dx + dy, dy - dx)])
    return pts


def _box(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x0, y1), (x1, y1)]


def _shape_points(elem):
    """Points around a shape, and its outline as path data if it can have a stroke."""
    tag = elem.tag.split("}")[-1].lower()
    if tag in ("rect", "image"):
        x, y, w, h = (_f(elem.get(name)) for name in ("x", "y", "width", "height"))
        if w > 0 and h > 0:
            # full=0: percentages and "auto" count as square corners, slightly outside round ones
            rx, ry = (max(0.0, _length(elem.get(name) or elem.get(other) or "", full=0) or 0.0)
                      for name, other in (("rx", "ry"), ("ry", "rx")))
            rx, ry = min(rx, w / 2), min(ry, h / 2)
            corner = f"A{rx} {ry} 0 0 1 "
            return _box(x, y, x + w, y + h), "" if tag == "image" else (
                f"M{x + rx} {y}H{x + w - rx}{corner}{x + w} {y + ry}V{y + h - ry}{corner}{x + w - rx} {y + h}"
                f"H{x + rx}{corner}{x} {y + h - ry}V{y + ry}{corner}{x + rx} {y}z")
    elif tag in ("circle", "ellipse"):
        cx, cy = _f(elem.get("cx")), _f(elem.get("cy"))
        rx, ry = (_f(elem.get(name)) for name in (("r", "r") if tag == "circle" else ("rx", "ry")))
        if rx > 0 and ry > 0:
            return (_box(cx - rx, cy - ry, cx + rx, cy + ry),
                    f"M{cx - rx} {cy}A{rx} {ry} 0 0 1 {cx + rx} {cy}A{rx} {ry} 0 0 1 {cx - rx} {cy}z")
    elif tag == "line":
        x1, y1, x2, y2 = (_f(elem.get(name)) for name in ("x1", "y1", "x2", "y2"))
        return [(x1, y1), (x2, y2)], f"M{x1} {y1}L{x2} {y2}"
    elif tag in ("polygon", "polyline"):
        nums = [float(n) for n in _NUM_RE.findall(elem.get("points", ""))]
        pts = list(zip(nums[0::2], nums[1::2]))
        return pts, "M" + " ".join(f"{x} {y}" for x, y in pts) + ("z" if tag == "polygon" else "")
    elif tag == "path":
        return _path_points(elem.get("d", ""))[0], elem.get("d", "")
    return [], ""


def _filter_region(flt, ids, box, canvas, fixed):
    """Resolve the filter template before deciding which coordinate system its lengths use."""
    attrs, seen, node = {}, set(), flt
    while node is not None and node not in seen:
        seen.add(node)
        for name in ("x", "y", "width", "height", "filterUnits"):
            if node.get(name) is not None:
                attrs.setdefault(name, node.get(name))
        link = (node.get("href") or node.get("{http://www.w3.org/1999/xlink}href") or "").strip()
        node = ids.get(link[1:]) if link.startswith("#") else None

    user_space = attrs.get("filterUnits") == "userSpaceOnUse"

    def size(name, full, default):
        raw = attrs.get(name, default)
        value = _length(raw, full=full)
        if value is None:
            raw, value = default, _length(default, full=full)
        if user_space and raw.strip().endswith("%"):
            # Freeze percentages against the original viewport, after all templates have been read.
            fixed.setdefault(flt, {})[name] = f"{value:.12g}"
        return value

    width, height = canvas if user_space else (1, 1)
    x, y = size("x", width, "-10%"), size("y", height, "-10%")
    w, h = size("width", width, "120%"), size("height", height, "120%")
    if not user_space:
        left, top, right, bottom = box
        x, y = left + x * (right - left), top + y * (bottom - top)
        w, h = w * (right - left), h * (bottom - top)
    return _box(x, y, x + w, y + h) if w > 0 and h > 0 else []


def _empty_box():
    return [math.inf, math.inf, -math.inf, -math.inf]


def _cover(bounds, pts, matrix):
    x0, y0, x1, y1 = bounds
    a, b, c, d, e, f = matrix
    for px, py in pts:
        x, y = round(a * px + c * py + e, 9) + 0.0, round(b * px + d * py + f, 9) + 0.0  # no "-3e-16" after a rotate
        x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x), max(y1, y)
    bounds[:] = x0, y0, x1, y1


def _crop_svg(svg_text, padding):
    root = ET.fromstring(svg_text)
    bounds, strokes, fixed = _empty_box(), [], {}
    for media in {False, "@media" in svg_text}:  # such rules depend on the viewer, so fit the artwork with and without them
        for pts, outline, matrix, style in _walk(root, media, fixed):
            if not outline or style["stroke"] in ("none", "transparent") or not style["stroke-width"]:
                _cover(bounds, pts, matrix)
                continue
            outline = _path_points(outline)[1]
            strokes.append((outline, matrix, style))
            if style["vector-effect"] == "non-scaling-stroke":
                # Drawn at full width after the matrix, but some renderers scale it like any other: fit both
                a, b, c, d, e, f = matrix
                outline = [([([(a * x + c * y, b * x + d * y) for x, y in points], sweep) for points, sweep in pieces], closed)
                           for pieces, closed in outline]
                strokes.append((outline, (1.0, 0.0, 0.0, 1.0, e, f), style))
    for outline, matrix, style in strokes:  # first where each line starts, which leaves most of a large drawing well inside
        _cover(bounds, [points[0] for pieces, _ in outline for points, sweep in pieces if not sweep], matrix)
    for outline, matrix, style in strokes:
        _cover(bounds, _stroke_points(outline, matrix, style, bounds), matrix)
    for flt, lengths in fixed.items():
        flt.attrib.update(lengths)
    x0, y0, x1, y1 = bounds
    if x0 <= x1:
        min_x, max_x = x0 - padding, x1 + padding
        min_y, max_y = y0 - padding, y1 + padding
        w = max(1.0, max_x - min_x)
        h = max(1.0, max_y - min_y)
        root.attrib["viewBox"] = f"{min_x:g} {min_y:g} {w:g} {h:g}"
        root.attrib["width"] = f"{w:g}"
        root.attrib["height"] = f"{h:g}"
    return ET.tostring(root, encoding="unicode", xml_declaration=False), root.attrib.get("viewBox", "")


def _properties(svg_text):
    root = ET.fromstring(svg_text)
    if root.tag.split("}")[-1] != "svg":
        raise ValueError("not an SVG file")
    elements, colors = 0, set()
    for elem in root.iter():
        elements += 1
        values = [elem.get(k) for k in ("fill", "stroke", "stop-color")]
        for item in (elem.get("style") or "").split(";"):
            key, _, value = item.partition(":")
            if key.strip().lower() in ("fill", "stroke", "stop-color"):
                values.append(value)
        if _is_style(elem):
            values += [match[1] for match in _CSS_COLOR.findall(elem.text or "")]
        for value in values:
            color = _norm_hex(value)
            if color and color not in ("none", "transparent", "currentcolor", "inherit") and not color.startswith("url("):
                colors.add(color)
    return {"width": root.get("width"), "height": root.get("height"), "view_box": root.get("viewBox"),
            "elements": elements, "colors": len(colors), "source_format": "svg"}


def _svg_encoding(data):
    """Use the byte order mark or XML signature before consulting the declaration."""
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return "utf-32"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    if data.startswith(b"<\0"):
        return "utf-16-le"
    if data.startswith(b"\0<"):
        return "utf-16-be"
    declared = re.match(rb"<\?xml\s[^>]*?\bencoding\s*=\s*[\"']([\w.-]+)[\"']", data)
    if declared:
        try:
            name = codecs.lookup(declared.group(1).decode("ascii")).name
        except LookupError:
            return "utf-8"
        # Only accept character sets here. Python also registers transforms such as unicode_escape.
        if name.startswith(("iso8859-", "cp", "mac-", "koi8-", "shift_jis", "euc_", "big5", "gb")):
            return name
    return "utf-8-sig"


def invoke(params):
    cap = params["capability"]
    src = params["inputs"]["vector"]["path"]
    s = params.get("settings") or {}
    out_dir = params["output_dir"]
    with open(src, "rb") as f:
        data = f.read()
    svg_text = data.decode(_svg_encoding(data), errors="replace")

    if cap == "vector.analyze.properties@1":
        props = _properties(svg_text)
        out = os.path.join(out_dir, "properties.json")
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            json.dump(props, f, indent=2)
        return {"outputs": {"properties": {"path": out, "format": "json", "props": props}}}

    if cap == "vector.svg.optimize@1":
        opts = scour_mod.generateDefaultOptions()
        opts.digits = int(s.get("precision", 4))
        opts.strip_comments = bool(s.get("strip_comments", True))
        opts.remove_metadata = True
        opts.strip_ids = False
        opts.shorten_ids = bool(s.get("shorten_ids", False))
        opts.enable_viewboxing = True
        opts.indent_type = "none"
        opts.newlines = False
        optimized = scour_mod.scourString(svg_text, options=opts)
        out = os.path.join(out_dir, "optimized.svg")
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            f.write(optimized)
        return {"outputs": {"vector": {"path": out, "format": "svg",
                                       "props": {"bytes_in": len(data),
                                                 "bytes_out": os.path.getsize(out)}}}}

    if cap == "vector.svg.recolor@1":
        out_svg, count = _recolor_svg(svg_text, str(s.get("from_color", "")), str(s.get("to_color", "#111111")))
        out = os.path.join(out_dir, "recolored.svg")
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            f.write(out_svg)
        return {"outputs": {"vector": {"path": out, "format": "svg", "props": {"replaced": count}}}}

    if cap == "vector.svg.crop-to-content@1":
        out_svg, vb = _crop_svg(svg_text, float(s.get("padding", 0.0)))
        out = os.path.join(out_dir, "cropped.svg")
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            f.write(out_svg)
        return {"outputs": {"vector": {"path": out, "format": "svg", "props": {"viewBox": vb}}}}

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
                res = {"provider": 'scour', "upstream_version": '0.38.2', "bindings": ['vector.svg.optimize@1', 'vector.svg.recolor@1', 'vector.svg.crop-to-content@1', 'vector.analyze.properties@1']}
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
                   "data": {"code": "scour.failed", "message": str(exc), "fix": ""}}
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "error": err}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
