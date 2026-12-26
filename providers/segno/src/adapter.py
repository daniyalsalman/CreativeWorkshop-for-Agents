"""segno provider: speaks provider-protocol@1 for vector QR code generation."""
import json
import os
import sys

import segno

PROVIDER = "segno"


def generate_qr(inp, s, out_dir):
    with open(inp, encoding="utf-8-sig") as f:
        payload = f.read().strip()
    if not payload:
        raise ValueError("QR code text input is empty")
    err = str(s.get("error_correction", "M")).upper()
    scale = int(s.get("scale", 8))
    border = int(s.get("border", 4))
    dark = str(s.get("dark", "#000000"))
    light = str(s.get("light", "#ffffff"))
    if light.strip().lower() in ("transparent", "none"):
        light = None                    # draw no background at all
    qr = segno.make_qr(payload, error=err)
    out = os.path.join(out_dir, "qr.svg")
    qr.save(out, scale=scale, border=border, dark=dark, light=light)
    w, h = qr.symbol_size(scale=scale, border=border)
    return {"vector": {"path": out, "format": "svg",
                       "props": {"format": "svg", "version": str(qr.version), "error": qr.error,
                                 "width": w, "height": h, "bytes": os.path.getsize(out)}}}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap != "design.code.qr":
        raise LookupError(cap)
    return {"outputs": generate_qr(params["inputs"]["text"]["path"],
                                   params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": getattr(segno, "__version__", "1.6.6"),
            "bindings": ["design.code.qr@1"]}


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
            resp = _error(rid, "provider.unsupported", f"segno does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input text is non-empty")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
