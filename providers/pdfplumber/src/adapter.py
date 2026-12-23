"""pdfplumber provider: speaks provider-protocol@1 for PDF table extraction to JSON or CSV."""
import csv
import importlib.metadata
import json
import os
import sys
from collections import Counter

import pdfplumber
from pdfplumber.table import Table
from pdfplumber.utils import extract_text

PROVIDER = "pdfplumber"


def _parse_pages(spec, total):
    raw = str(spec or "").strip()
    if not raw:
        return list(range(1, total + 1))
    picked = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            raise ValueError("empty page in selection")
        if "-" in part:
            a, b = part.split("-", 1)
            lo, hi = int(a or 1), int(b or total)
            if not (a or b) or lo < 1 or hi > total or lo > hi:
                raise ValueError(f"page range {part!r} out of bounds for {total}-page PDF")
            picked.extend(range(lo, hi + 1))
        else:
            p = int(part)
            if p < 1 or p > total:
                raise ValueError(f"page {p} out of bounds for {total}-page PDF")
            picked.append(p)
    return picked


def _turns(char):
    """The quarter turns clockwise that make this character upright."""
    a, b, _, d = char["matrix"][:4]
    if abs(b) > abs(a):
        return 1 if b > 0 else 3
    return 2 if a < 0 and d < 0 else 0


def _turn(box, turns):
    x0, top, x1, bottom = box
    for _ in range(turns):
        x0, top, x1, bottom = -bottom, x0, -top, x1
    return x0, top, x1, bottom


def _turn_char(char, turns):
    x0, top, x1, bottom = _turn((char["x0"], char["top"], char["x1"], char["bottom"]), turns)
    return {**char, "x0": x0, "top": top, "x1": x1, "bottom": bottom, "doctop": top, "upright": True}


def _inside(char, box):
    x, y = (char["x0"] + char["x1"]) / 2, (char["top"] + char["bottom"]) / 2
    return box[0] <= x < box[2] and box[1] <= y < box[3]


def _cell_text(chars):
    by_turns = {}
    for char in chars:
        by_turns.setdefault(_turns(char), []).append(char)
    return "\n".join(extract_text([_turn_char(c, turns) for c in group] if turns else group)
                     for turns, group in by_turns.items())


def _table_rows(table):
    """The table as it is read. The library reads every cell as if its text were upright."""
    chars = [c for c in table.page.chars if _inside(c, table.bbox)]
    if not any(map(_turns, chars)):
        return table.extract()
    text, votes = {}, Counter()
    for cell in table.cells:
        inside = [c for c in chars if _inside(c, cell)]
        text[cell] = _cell_text(inside)
        votes.update(turns for turns, _ in Counter(map(_turns, inside)).most_common(1))
    # Sideways headings leave most cells upright; a sideways table does not.
    turns = next((t for t, count in votes.items() if count * 2 > votes.total()), 0)
    turned = {_turn(cell, turns): cell for cell in table.cells}
    return [[cell and text[turned[cell]] for cell in row.cells] for row in Table(table.page, list(turned)).rows]


def extract_tables(inp, s, out_dir):
    fmt = str(s.get("format", "json")).lower()
    tables_out = []
    total_rows = 0
    with pdfplumber.open(inp) as pdf:
        pages = _parse_pages(s.get("pages", ""), len(pdf.pages))
        for page_num in pages:
            page = pdf.pages[page_num - 1]
            extracted = [_table_rows(table) for table in page.find_tables()]
            for idx, rows in enumerate(extracted, start=1):
                clean_rows = [["" if cell is None else str(cell).strip() for cell in row] for row in rows]
                tables_out.append({"page": page_num, "table_index": idx, "rows": clean_rows})
                total_rows += len(clean_rows)

    if fmt == "csv":
        out = os.path.join(out_dir, "tables.csv")
        with open(out, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            for table in tables_out:
                for row in table["rows"]:
                    writer.writerow(row)
    else:
        out = os.path.join(out_dir, "tables.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"table_count": len(tables_out), "row_count": total_rows, "tables": tables_out}, f, indent=2)

    return {"tables": {"path": out, "format": fmt,
                       "props": {"format": fmt, "table_count": len(tables_out), "row_count": total_rows,
                                 "bytes": os.path.getsize(out)}}}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap != "document.extract.tables":
        raise LookupError(cap)
    return {"outputs": extract_tables(params["inputs"]["document"]["path"],
                                      params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    try:
        ver = importlib.metadata.version("pdfplumber")
    except Exception:
        ver = "0.11.11"
    return {"provider": PROVIDER, "upstream_version": ver,
            "bindings": ["document.extract.tables@1"]}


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
            resp = _error(rid, "provider.unsupported", f"pdfplumber does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a valid PDF")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
