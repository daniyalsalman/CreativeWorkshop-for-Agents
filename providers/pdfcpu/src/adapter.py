"""pdfcpu provider: speaks provider-protocol@1 via the single prebuilt pdfcpu binary."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

import pikepdf

PROVIDER = "pdfcpu"


def _bin():
    name = "pdfcpu.exe" if os.name == "nt" else "pdfcpu"
    bin_dir = os.environ.get("CW_BIN_DIR") or os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "bin")
    exe = os.path.join(bin_dir, name)
    if not os.path.isfile(exe):
        exe = shutil.which(name) or exe
    return exe


def _isolated_env(out_dir):
    return {**os.environ, "HOME": out_dir, "XDG_CONFIG_HOME": out_dir,
            "USERPROFILE": out_dir, "APPDATA": out_dir, "LOCALAPPDATA": out_dir}


def _run(args, out_dir):
    proc = subprocess.run([_bin(), "-c", "disable"] + args, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=_isolated_env(out_dir))
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"pdfcpu failed: {msg[-400:]}")
    return proc.stdout


def _version():
    proc = subprocess.run([_bin(), "version"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"v?(\d+\.\d+\.\d+)", proc.stdout or proc.stderr or "")
    return m.group(1) if m else "0.16.4"


def _page_count(path, out_dir):
    try:
        out = _run(["info", path], out_dir)
        m = re.search(r"Page count:\s*(\d+)", out)
        return int(m.group(1)) if m else None
    except Exception:
        return None


def _doc_out(path, out_dir, extra=None):
    props = {"format": "pdf", "bytes": os.path.getsize(path)}
    pages = _page_count(path, out_dir)
    if pages is not None:
        props["pages"] = pages
    if extra:
        props.update(extra)
    return {"document": {"path": path, "format": "pdf", "props": props}}


def _require_font_chars(text):
    # The built-in font only has Windows-1252; pdfcpu drops anything else and still exits 0.
    missing = "".join(dict.fromkeys(c for c in text if c.encode("cp1252", "ignore") == b""))
    if missing:
        raise ValueError(f"the PDF font cannot draw these characters: {missing!r}. "
                         "Use Latin letters, digits and common punctuation")


def _require_plain_pdf(path):
    """Inspect the active trailer, including direct dictionaries that pdfcpu overlooks."""
    try:
        with pikepdf.open(path) as pdf:
            if not pdf.is_encrypted:
                return
    except pikepdf.PasswordError:
        pass
    raise ValueError("this PDF is password-protected. Run document.pdf.decrypt on it first")


def delete_pages(inp, s, out_dir):
    pages = str(s.get("pages", "2")).strip()
    out = os.path.join(out_dir, "document.pdf")
    _run(["pages", "remove", "--pages", pages, "--", inp, out], out_dir)
    result = _doc_out(out, out_dir)
    remaining = result["document"]["props"].get("pages")
    if remaining is not None and remaining == _page_count(inp, out_dir):
        raise ValueError(f"page selection {pages!r} matches no page in this PDF")
    return result


def extract_pages(inp, s, out_dir):
    pages = str(s.get("pages", "1")).strip()
    out = os.path.join(out_dir, "document.pdf")
    _run(["trim", "--pages", pages, "--", inp, out], out_dir)
    if os.path.getsize(out) == 0:  # pdfcpu exits 0 when no page matches
        raise ValueError(f"page selection {pages!r} matches no page in this PDF")
    return _doc_out(out, out_dir)


def _require_match(inp, pages, out_dir):
    """Some commands exit 0 when no page matches; trim writes an empty file for the same selection."""
    probe = os.path.join(out_dir, "selection.pdf")
    _run(["trim", "--pages", pages, "--", inp, probe], out_dir)
    matched = os.path.getsize(probe)
    os.remove(probe)
    if not matched:
        raise ValueError(f"page selection {pages!r} matches no page in this PDF")


def rotate(inp, s, out_dir):
    deg = str(int(s.get("degrees", 90)))
    pages = (s.get("pages") or "").strip()
    out = os.path.join(out_dir, "document.pdf")
    args = ["rotate"]
    if pages:
        _require_match(inp, pages, out_dir)
        args += ["--pages", pages]
    args += ["--", inp, deg, out]
    _run(args, out_dir)
    return _doc_out(out, out_dir)


def encrypt(inp, s, out_dir):
    upw = str(s.get("user_password", "secret"))
    opw = str(s.get("owner_password", "owner-secret"))
    out = os.path.join(out_dir, "document.pdf")
    _run(["encrypt", "--mode", "aes", "--key", "256", "--upw", upw, "--opw", opw, "--", inp, out], out_dir)
    return _doc_out(out, out_dir, {"encrypted": True})


def page_numbers(inp, s, out_dir):
    fmt = str(s.get("format", "Page %p of %P"))
    pos = str(s.get("position", "bc"))
    out = os.path.join(out_dir, "document.pdf")
    _require_font_chars(fmt)
    desc = f"pos:{pos}, rot:0, scale:0.4 rel, points:10, margins:12"
    _run(["stamp", "add", "--mode", "text", "--", fmt, desc, inp, out], out_dir)
    return _doc_out(out, out_dir)


def watermark(inp, s, out_dir):
    text = str(s.get("text", "DRAFT"))
    opacity = float(s.get("opacity", 0.3))
    cmd = "stamp" if s.get("on_top", True) else "watermark"
    out = os.path.join(out_dir, "document.pdf")
    _require_font_chars(text)
    # scale is a share of the page width: shrink it on wide pages so the slanted text stays on the page
    info = _run(["info", "-j", "--", inp], out_dir)
    sizes = json.loads(info[info.index("{"):])["infos"][0]["pageSizes"]
    scale = min([0.7] + [size["height"] / size["width"] for size in sizes])
    desc = f"op:{opacity:.2f}, scale:{scale:.2f} rel, rot:35"
    _run([cmd, "add", "--mode", "text", "--", text, desc, inp, out], out_dir)
    return _doc_out(out, out_dir)


def read_form(inp, s, out_dir):
    json_path = os.path.join(out_dir, "fields.json")
    try:
        _run(["form", "export", "--", inp, json_path], out_dir)
    except RuntimeError as exc:
        if not str(exc).endswith("AcroForm Fields: no form available"):
            raise
        data = {"forms": [], "field_count": 0}
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    else:
        with open(json_path, encoding="utf-8") as f:
            data = json.load(f)
    count = sum(len(fields) for form in data["forms"] for fields in form.values() if isinstance(fields, list))
    return {"fields": {"path": json_path, "format": "json", "props": {"field_count": count}}}


def _pack_zip(stage_dir, zip_path, manifest=None):
    names = []
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname in sorted(os.listdir(stage_dir)):
            full = os.path.join(stage_dir, fname)
            if not os.path.isfile(full):
                continue
            info = zipfile.ZipInfo(fname, date_time=(2020, 1, 1, 0, 0, 0))
            with open(full, "rb") as src:
                zf.writestr(info, src.read())
            names.append(fname)
        if manifest is not None:
            info = zipfile.ZipInfo("manifest.json", date_time=(2020, 1, 1, 0, 0, 0))
            zf.writestr(info, json.dumps({**manifest, "files": names}, indent=2).encode("utf-8"))
    return names


def pdf_split(inp, s, out_dir):
    span = int(s.get("span", 1))
    stage = tempfile.mkdtemp(dir=out_dir)
    try:
        _run(["split", "--", inp, stage, str(span)], out_dir)
        out = os.path.join(out_dir, "split-pages.zip")
        files = _pack_zip(stage, out, {"span": span})
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {"archive": {"path": out, "format": "zip",
                        "props": {"format": "zip", "count": len(files), "span": span,
                                  "bytes": os.path.getsize(out)}}}


def extract_images(inp, s, out_dir):
    pages = str(s.get("pages") or "").strip()
    if pages:
        _require_match(inp, pages, out_dir)
    stage = tempfile.mkdtemp(dir=out_dir)
    try:
        args = ["extract", "--mode", "image"]
        if pages:
            args += ["--pages", pages]
        args += ["--", inp, stage]
        _run(args, out_dir)
        out = os.path.join(out_dir, "extracted-images.zip")
        files = _pack_zip(stage, out, {"pages": pages or "all"})
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {"archive": {"path": out, "format": "zip",
                        "props": {"format": "zip", "count": len(files),
                                  "bytes": os.path.getsize(out)}}}


def _split_paths(value):
    """Prefer the shortest existing name that leaves a valid list, including empty slots."""
    pieces = value.split(",")
    count = len(pieces)

    def name(start, end):
        return ",".join(pieces[start:end]).strip()

    def file_end(start, ends):
        for end in ends:
            path = name(start, end)
            if not path or os.path.isfile(path):
                return end

    # Build valid suffixes backwards. Try the nearest boundary first, as in the original list.
    whole = {count: count}
    for start in reversed(range(count)):
        end = file_end(start, reversed(whole))
        if end:
            whole[start] = end

    paths, start = [], 0
    while start < count:
        end = whole.get(start) or file_end(start, range(start + 1, count + 1))
        if not end:
            # Report the first missing name, without splitting an existing folder at a dot.
            limit = next(e for e in reversed(whole) if e > start)
            folder = os.path.dirname(name(start, limit))
            first = start + (folder.count(",") if folder and os.path.isdir(folder) else 0)
            end = next((e for e in range(first + 1, limit)
                        if os.path.splitext(pieces[e - 1].strip())[1][1:].isalnum()), limit)
            paths.append(name(start, end))
            break
        if path := name(start, end):
            paths.append(path)
        start = end
    return paths


def _relabel_merged_bookmarks(path, titles):
    """Change just the top-level titles. Keep every nested outline and destination as created by the merger."""
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        item = pdf.Root.get("/Outlines", {}).get("/First")
        reserved, counts = set(titles), {}
        for title in titles:
            if item is None:
                raise ValueError("the merged document has fewer bookmarks than input files")
            count = counts.get(title, 0) + 1
            while count > 1 and f"{title} ({count})" in reserved:
                count += 1
            counts[title] = count
            item.Title = title if count == 1 else f"{title} ({count})"
            item = item.get("/Next")
        if item is not None:
            raise ValueError("the merged document has more bookmarks than input files")
        pdf.save(deterministic_id=True)


def pdf_merge(inp, s, out_dir):
    extras = _split_paths(str(s.get("extra_pdfs") or ""))
    sources = [inp] + extras
    for src in sources:
        if not os.path.isfile(src):
            raise FileNotFoundError(f"PDF not found: {src}")
        if src != inp:
            _require_plain_pdf(src)
    out = os.path.join(out_dir, "merged.pdf")
    args = ["merge"]
    if not bool(s.get("bookmarks", True)):
        args.append("--bookmarks=false")
    if bool(s.get("divider", False)):
        args.append("--divider")
    args += ["--", out] + sources
    _run(args, out_dir)
    if s.get("bookmarks", True):
        titles = s.get("_bookmark_titles") or [os.path.splitext(os.path.basename(p))[0] for p in sources]
        _relabel_merged_bookmarks(out, titles)
    return _doc_out(out, out_dir, {"merged_files": len(sources)})


HANDLERS = {
    "document.extract.images": extract_images,
    "document.pdf.delete-pages": delete_pages,
    "document.pdf.extract-pages": extract_pages,
    "document.pdf.merge": pdf_merge,
    "document.pdf.rotate": rotate,
    "document.pdf.split": pdf_split,
    "document.pdf.encrypt": encrypt,
    "document.pdf.page-numbers": page_numbers,
    "document.pdf.watermark": watermark,
    "document.pdf.read-form": read_form,
}


def invoke(params):
    cap = params["capability"].split("@")[0]
    if cap not in HANDLERS:
        raise LookupError(cap)
    _require_plain_pdf(params["inputs"]["document"]["path"])
    return {"outputs": HANDLERS[cap](params["inputs"]["document"]["path"],
                                     params.get("settings") or {}, params["output_dir"])}


def describe(_params):
    return {"provider": PROVIDER, "upstream_version": _version(),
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
            resp = _error(rid, "provider.unsupported", f"pdfcpu does not implement {exc}", "check machine.yaml bindings")
        except Exception as exc:
            resp = _error(rid, "provider.failed", f"{type(exc).__name__}: {exc}", "check that the input is a valid PDF")
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
