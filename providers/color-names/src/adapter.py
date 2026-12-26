"""color-names provider: speaks provider-protocol@1 using the sparse-fetched colornames.csv dataset.

Pure Python stdlib (CIE Lab perceptual distance) + only src/colornames.csv from meodai/color-names.
"""
import csv
import heapq
import json
import math
import os
import re
import sys

PROVIDER = "color-names"
_CACHE = None


def _parse_hex(raw):
    s = str(raw).strip().lower()
    m = re.fullmatch(r"#?([0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})", s)
    if m:
        h = m.group(1)
        if len(h) < 6:
            h = "".join(c * 2 for c in h)
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    # Both CSS spellings: rgb(255, 102, 0) and rgb(255 102 0 / 50%). See-through colours are named by their solid colour.
    number = r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)%?)"
    m2 = (re.fullmatch(rf"rgba?\(\s*{number}\s*,\s*{number}\s*,\s*{number}\s*(?:,\s*{number}\s*)?\)", s)
          or re.fullmatch(rf"rgba?\(\s*{number}\s+{number}\s+{number}\s*(?:/\s*{number}\s*)?\)", s))
    if m2:
        values = [float(v[:-1]) * 255 / 100 if v.endswith("%") else float(v) for v in m2.group(1, 2, 3)]
        return tuple(math.floor(max(0.0, min(255.0, v)) + 0.5) for v in values)
    raise ValueError(f"unsupported colour format {raw!r}; use hex like #ff6600 or rgb(255, 102, 0)")


def _srgb_to_lab(r, g, b):
    def lin(c):
        c = c / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    rl, gl, bl = lin(r), lin(g), lin(b)
    x = (rl * 0.4124564 + gl * 0.3575761 + bl * 0.1804375) / 0.95047
    y = (rl * 0.2126729 + gl * 0.7151522 + bl * 0.0721750) / 1.00000
    z = (rl * 0.0193339 + gl * 0.1191920 + bl * 0.9503041) / 1.08883

    def f(t):
        return t ** (1.0 / 3.0) if t > 0.008856 else 7.787 * t + 16.0 / 116.0

    fx, fy, fz = f(x), f(y), f(z)
    return 116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)


def _ciede2000(lab1, lab2):
    L1, a1, b1 = lab1
    L2, a2, b2 = lab2
    C1, C2 = math.hypot(a1, b1), math.hypot(a2, b2)
    Cbar = 0.5 * (C1 + C2)
    Cbar7 = Cbar ** 7
    G = 0.5 * (1.0 - math.sqrt(Cbar7 / (Cbar7 + 25.0 ** 7)))
    a1p, a2p = (1.0 + G) * a1, (1.0 + G) * a2
    C1p, C2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
    h1p = 0.0 if C1p == 0 else math.degrees(math.atan2(b1, a1p)) % 360.0
    h2p = 0.0 if C2p == 0 else math.degrees(math.atan2(b2, a2p)) % 360.0
    dLp = L2 - L1
    dCp = C2p - C1p
    if C1p * C2p == 0:
        dhp = 0.0
    else:
        dh = h2p - h1p
        if abs(dh) <= 180.0:
            dhp = dh
        elif dh > 180.0:
            dhp = dh - 360.0
        else:
            dhp = dh + 360.0
    dHp = 2.0 * math.sqrt(C1p * C2p) * math.sin(math.radians(dhp / 2.0))
    Lbarp = 0.5 * (L1 + L2)
    Cbarp = 0.5 * (C1p + C2p)
    if C1p * C2p == 0:
        Hbarp = h1p + h2p
    elif abs(h1p - h2p) <= 180.0:
        Hbarp = 0.5 * (h1p + h2p)
    elif h1p + h2p < 360.0:
        Hbarp = 0.5 * (h1p + h2p + 360.0)
    else:
        Hbarp = 0.5 * (h1p + h2p - 360.0)
    T = (1.0 - 0.17 * math.cos(math.radians(Hbarp - 30.0))
         + 0.24 * math.cos(math.radians(2.0 * Hbarp))
         + 0.32 * math.cos(math.radians(3.0 * Hbarp + 6.0))
         - 0.20 * math.cos(math.radians(4.0 * Hbarp - 63.0)))
    dtheta = 30.0 * math.exp(-(((Hbarp - 275.0) / 25.0) ** 2))
    Cbarp7 = Cbarp ** 7
    RC = 2.0 * math.sqrt(Cbarp7 / (Cbarp7 + 25.0 ** 7))
    Lm50 = (Lbarp - 50.0) ** 2
    SL = 1.0 + (0.015 * Lm50) / math.sqrt(20.0 + Lm50)
    SC = 1.0 + 0.045 * Cbarp
    SH = 1.0 + 0.015 * Cbarp * T
    RT = -math.sin(math.radians(2.0 * dtheta)) * RC
    return math.sqrt((dLp / SL) ** 2 + (dCp / SC) ** 2 + (dHp / SH) ** 2 + RT * (dCp / SC) * (dHp / SH))


def _dataset():
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    src_dir = os.environ.get("CW_SOURCE_DIR")
    if not src_dir:
        src_dir = os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "source")
    csv_path = os.path.join(src_dir, "src", "colornames.csv")
    entries = []
    with open(csv_path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            hx = (row.get("hex") or "").strip().lower()
            name = (row.get("name") or "").strip()
            if len(hx) == 7 and hx.startswith("#") and name:
                entries.append((name, hx, _srgb_to_lab(*bytes.fromhex(hx[1:]))))
    _CACHE = entries
    return entries


def convert_name(inp, s, out_dir):
    with open(inp, encoding="utf-8-sig") as f:
        payload = json.load(f)
    if isinstance(payload, str):
        raw = payload
    elif isinstance(payload, dict) and isinstance(payload.get("color"), str):
        raw = payload["color"]
    else:
        raise ValueError("expected a colour string or JSON object with a 'color' field")

    tr, tg, tb = _parse_hex(raw)
    target_lab = _srgb_to_lab(tr, tg, tb)
    top_n = int(s.get("top", 3))

    distances = ((_ciede2000(target_lab, lab), name, hx) for name, hx, lab in _dataset())
    matches = [{"name": name, "hex": hx, "delta_e": round(distance, 4)}
               for distance, name, hx in heapq.nsmallest(top_n, distances)]

    report = {
        "input": raw,
        "hex": f"#{tr:02x}{tg:02x}{tb:02x}",
        "name": matches[0]["name"],
        "closest_hex": matches[0]["hex"],
        "delta_e": matches[0]["delta_e"],
        "matches": matches,
    }
    out = os.path.join(out_dir, "named.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    return {"named": {"path": out, "format": "json",
                      "props": {"name": report["name"], "hex": report["closest_hex"], "delta_e": report["delta_e"]}}}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap != "color.convert.name":
        raise LookupError(cap)
    return {"outputs": convert_name(params["inputs"]["color"]["path"],
                                    params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": "14.86.0",
            "bindings": ["color.convert.name@1"]}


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
            resp = _error(rid, "provider.unsupported", f"color-names does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input JSON holds a valid colour")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
