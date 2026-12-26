"""interface@1 over MCP: the five verbs of `cw`, as tools for AI agents.

Speaks the Model Context Protocol over stdio (newline-delimited JSON-RPC 2.0). Only protocol
messages go to stdout; everything else goes to stderr. Standard library only.

  search · describe · plan · run · inspect

Every failure comes back as an `error@1` (code, message, where, fix) so an agent can read the
fix and try again. Output files are written inside the workspace ($CW_WORKSPACE, default: the
current folder) and never outside it.
"""
import contextlib
import difflib
import json
import os
import shutil
import sys
import traceback

LATEST = "2025-06-18"
SUPPORTED = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_INLINE_BYTES = 64 * 1024

INSTRUCTIONS = (
    "CreativeWorkshop is one toolbox for creative work (images, vectors and more). Ask for what you "
    "want done, never which tool does it. Start with `search` (words, or input/output types), then "
    "`describe` a block to see its inputs and settings, `plan` to preview, `run` to produce files, "
    "and `inspect` to read a file's properties. A block is either a utility like image.filter.blur "
    "or a recipe file. Errors always include a `fix`.")


def _obj(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


_FILES = {"type": "array", "items": {"type": "string"}, "minItems": 1,
          "description": "Paths of the input files (relative paths are resolved in the workspace)."}
_TARGET = {"type": "string", "description": "A block id such as image.adjust.invert, or the path of a recipe .yaml file."}
_SETTINGS = {"type": "object", "description": "Settings for a single block, as shown by `describe`, plus a file path for any extra input it takes. Not for recipe files."}
_EXPLAIN = {"type": "boolean", "default": False, "description": "Also report which tool does each step, its version and licence."}

TOOLS = [
    {"name": "search", "title": "Search utilities",
     "description": "Find utilities and recipes by words, by input type, by output type, or any mix. "
                    "With no arguments it lists everything.",
     "inputSchema": _obj({
         "query": {"type": "string", "description": "What you want to do, in plain words (e.g. 'blur', 'vector logo')."},
         "in_type": {"type": "string", "description": "Media type that goes in, e.g. Image."},
         "out_type": {"type": "string", "description": "Media type that comes out, e.g. Vector."},
         "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 50}}),
     "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}},
    {"name": "describe", "title": "Describe a utility",
     "description": "What a block does, its inputs and outputs, every setting with its limits and default, "
                    "what a recipe is made of, and whether it can run today.",
     "inputSchema": _obj({"block": {"type": "string", "description": "Block id, e.g. image.filter.blur."},
                          "explain": _EXPLAIN}, ["block"]),
     "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}},
    {"name": "plan", "title": "Plan a run",
     "description": "Dry run: what would happen, step by step, and which steps are already cached. Nothing is executed.",
     "inputSchema": _obj({"target": _TARGET, "files": _FILES, "settings": _SETTINGS, "explain": _EXPLAIN}, ["target", "files"]),
     "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}},
    {"name": "run", "title": "Run a utility or recipe",
     "description": "Run a block or a recipe file on one or more files. Results are written to output_dir "
                    "(inside the workspace) and their paths are returned. Repeated runs create numbered files.",
     "inputSchema": _obj({
         "target": _TARGET, "files": _FILES, "settings": _SETTINGS, "explain": _EXPLAIN,
         "output_dir": {"type": "string", "default": "cw-out",
                        "description": "Folder for the results, relative to the workspace. Must stay inside it."}},
         ["target", "files"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}},
    {"name": "inspect", "title": "Inspect a file",
     "description": "Read properties of an image, SVG, audio recording, video or PDF without changing the file.",
     "inputSchema": _obj({"file": {"type": "string", "description": "Path of the file."}}, ["file"]),
     "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}},
]


class ToolError(Exception):
    def __init__(self, code, message, fix, where=""):
        super().__init__(message)
        self.error = {"code": code, "message": message, "where": where, "fix": fix}


class MCP:
    def __init__(self, pipeline, registry, runtime, workspace=None):
        self.pipeline, self.registry, self.runtime = pipeline, registry, runtime
        self.workspace = os.path.realpath(os.path.expanduser(workspace or os.environ.get("CW_WORKSPACE") or os.getcwd()))
        self.handlers = {"search": self.search, "describe": self.describe, "plan": self.plan,
                         "run": self.run, "inspect": self.inspect}

    # ------------------------------------------------------------ interface@1

    def main(self, argv):
        """Serve MCP on stdin/stdout until stdin closes."""
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")  # lone surrogates stay JSON escapes
        out = sys.stdout
        sys.stdout = sys.stderr        # stray prints from any machine must never corrupt the protocol
        for line in sys.stdin:
            if not line.strip():
                continue
            reply = self.handle_line(line)
            if reply is not None:
                out.write(json.dumps(reply, ensure_ascii=False, separators=(",", ":")) + "\n")
                out.flush()
        return 0

    # ------------------------------------------------------------ JSON-RPC

    def handle_line(self, line):
        try:
            message = json.loads(line)
        except ValueError:
            return _rpc_error(None, -32700, "Parse error: the message is not valid JSON")
        return self.handle(message)

    def handle(self, message):
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            if isinstance(message, dict) and ("result" in message or "error" in message):
                return None            # a response to us; we never send requests
            return _rpc_error(message.get("id") if isinstance(message, dict) else None, -32600,
                              "Invalid Request: expected a JSON-RPC 2.0 object with a method")
        method, params, ident = message["method"], message.get("params", {}), message.get("id")
        notification = "id" not in message
        try:
            if not isinstance(params, dict):
                raise _BadParams("params must be an object")
            if method == "initialize":
                result = self._initialize(params)
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                result = self._call(params)
            elif method.startswith("notifications/"):
                return None
            else:
                if notification:
                    return None
                return _rpc_error(ident, -32601, f"Method not found: {method}")
        except _BadParams as exc:
            return None if notification else _rpc_error(ident, -32602, str(exc))
        return None if notification else {"jsonrpc": "2.0", "id": ident, "result": result}

    def _initialize(self, params):
        asked = params.get("protocolVersion")
        return {"protocolVersion": asked if asked in SUPPORTED else LATEST,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "creative-workshop", "title": "CreativeWorkshop", "version": "0.1.0"},
                "instructions": INSTRUCTIONS}

    def _call(self, params):
        name, args = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or name not in self.handlers:
            raise _BadParams(f"Unknown tool: {name!r}. Available: {', '.join(self.handlers)}")
        if not isinstance(args, dict):
            raise _BadParams("arguments must be an object")
        try:
            _check(args, next(t for t in TOOLS if t["name"] == name)["inputSchema"])
            with contextlib.redirect_stdout(sys.stderr):
                data = self.handlers[name](**args)
            return _tool_result(data)
        except ToolError as exc:
            return _tool_result(exc.error, is_error=True)
        except Exception as exc:
            if hasattr(exc, "error"):
                return _tool_result({"where": "", **exc.error}, is_error=True)
            traceback.print_exc(file=sys.stderr)
            return _tool_result({"code": "internal", "message": f"{type(exc).__name__}: {exc}", "where": "",
                                 "fix": "this is a bug in CreativeWorkshop; please report it with the arguments you sent"},
                                is_error=True)

    # ------------------------------------------------------------ the five verbs

    def search(self, query="", in_type=None, out_type=None, limit=50):
        found = self.registry.search(query, self._type(in_type), self._type(out_type))
        return {"count": len(found), "blocks": [self._summary(b) for b in found[:limit]],
                "truncated": len(found) > limit}

    def describe(self, block, explain=False):
        b = self.registry.block(block)
        if b is None:
            close = difflib.get_close_matches(block, [x["id"] for x in self.registry.blocks()], n=3, cutoff=0.6)
            raise ToolError("block.unknown", f"there is no block called {block}",
                            f"did you mean {' or '.join(close)}?" if close else "use the search tool with some words")
        recipe = next((i for i in b["implementations"] if i["kind"] == "recipe"), None)
        out = {**self._summary(b), "inputs": b["inputs"], "outputs": b["outputs"], "settings": b["settings"],
               "deterministic": b["deterministic"]}
        if recipe:
            out["made_of"] = recipe["steps"]
        extension = lambda kind: (self.registry.media_type(kind) or {}).get("extensions") or ["bin"]
        defaults = {n: f"my-{n}.{extension(p['type'])[0]}" for n, p in b["inputs"].items()
                    if not p.get("primary") and not p.get("optional")}
        defaults.update({n: r["default"] for n, r in b["settings"].items() if "default" in r})
        out["in_a_chain"] = f"- {b['id'].split('.', 1)[1]}" + (f": {json.dumps(defaults)}" if defaults else "")
        if explain:
            out["implemented_by"] = [
                {"kind": i["kind"], "tool": i.get("machine"), "version": i.get("upstream_version"),
                 "repo": (i.get("manifest") or {}).get("upstream", {}).get("repo"),
                 "license": (i.get("manifest") or {}).get("upstream", {}).get("license")}
                for i in b["implementations"]]
        return out

    def plan(self, target, files, settings=None, explain=False):
        target, files = self._target(target), self._files(files)
        plan = self.pipeline.plan(target, files, settings or None, {"workspace": self.workspace})
        plan["steps"] = [_step(s, explain, self.registry) for s in plan["steps"]]
        plan["will_run"] = sum(not s["cached"] for s in plan["steps"])
        return plan

    def run(self, target, files, settings=None, explain=False, output_dir="cw-out"):
        target, files = self._target(target), self._files(files)
        out_dir = self._inside_workspace(output_dir)
        results = self.pipeline.run(target, files, settings or None, None, {"workspace": self.workspace})
        outputs = []
        for result in results:
            several, made = len(result["outputs"]) > 1, {}
            for name, ref in result["outputs"].items():
                try:
                    path = self._write(ref, result["input"], name if several else target, out_dir)
                except OSError as exc:
                    raise ToolError("output.write-failed", str(exc), "choose a writable directory inside the workspace")
                made[name] = {"output": path, "format": ref["format"]}
                if ref["format"] == "json" and os.path.getsize(ref["path"]) <= MAX_INLINE_BYTES:
                    with open(ref["path"], encoding="utf-8") as f:
                        made[name]["data"] = json.load(f)
            item = {"input": result["input"], **next(iter(made.values())),
                    "steps": [_step(s, explain, self.registry) for s in result["steps"]]}
            if several:
                item["outputs"] = made
            outputs.append(item)
        return {"target": target, "results": outputs,
                "steps_run": sum(len(r["steps"]) for r in outputs),
                "steps_cached": sum(s["cached"] for r in outputs for s in r["steps"])}

    def inspect(self, file):
        path = self._files([file])[0]
        kind = self.registry.type_for_file(path)
        home = (self.registry.media_type(kind) or {}).get("home")
        block = self.registry.block(f"{home}.analyze.properties") if home else None
        if block is None and (kind in ("Audio", "Video") or path.lower().endswith(".pdf")):
            block = self.registry.block("media.metadata.read")
        if block is None:
            raise ToolError("inspect.unsupported", f"no way to inspect {kind or 'this file type'} yet",
                            "add a provider with an <domain>.analyze.properties binding")
        result = self.pipeline.run(block["id"], [path], None, None, {})[0]
        with open(result["output"]["path"], encoding="utf-8") as f:
            props = json.load(f)
        if block["id"] == "media.metadata.read":
            kind = str(props.pop("kind", kind)).capitalize()
            props.pop("tags", None)
        return {"file": path, "type": kind, "properties": props}

    # ------------------------------------------------------------ helpers

    def _summary(self, b):
        return {"id": b["id"], "level": b["level"], "input": _primary(b["inputs"]), "output": _primary(b["outputs"]),
                "summary": b["summary"], "ready": bool(b["implementations"])}

    def _type(self, name):
        """A media type as the registry spells it; agents often send "image" for Image."""
        if not name or self.registry.media_type(name):
            return name
        known = {_primary(b[side]) for b in self.registry.blocks() for side in ("inputs", "outputs")}
        for kind in known:
            if kind.lower() == name.lower():
                return kind
        raise ToolError("argument.invalid", f"there is no media type called {name}",
                        "use one of: " + ", ".join(sorted(known)))

    def _resolve(self, path):
        return os.path.normpath(os.path.join(self.workspace, os.path.expanduser(path)))

    def _target(self, target):
        return self._resolve(target) if target.endswith((".yaml", ".yml")) else target

    def _files(self, files):
        resolved = [self._resolve(f) for f in files]
        for original, path in zip(files, resolved):
            if not os.path.isfile(path):
                raise ToolError("input.not-found", f"no file at {original}",
                                f"check the path (relative paths start at {self.workspace})")
        return resolved

    def _inside_workspace(self, folder):
        path = os.path.realpath(self._resolve(folder))
        try:
            inside = os.path.commonpath([self.workspace, path]) == self.workspace
        except ValueError:
            inside = False
        if not inside:
            raise ToolError("output.outside-workspace", f"{folder} is outside the workspace",
                            f"choose a folder inside {self.workspace}, or start the server with CW_WORKSPACE set")
        return path

    def _write(self, ref, source, target, out_dir):
        stem = os.path.splitext(os.path.basename(source))[0]
        target = os.path.basename(target)
        if target.endswith((".yaml", ".yml")):
            name = os.path.splitext(target)[0]
        else:
            name = target.rsplit(".", 1)[-1].split("@", 1)[0]
        ext = "jpg" if ref["format"] == "jpeg" else ref["format"]
        os.makedirs(out_dir, exist_ok=True)
        dest, n = os.path.join(out_dir, f"{stem}.{name}.{ext}"), 1
        while True:
            try:
                dst = open(dest, "xb")
            except FileExistsError:
                n += 1
                dest = os.path.join(out_dir, f"{stem}.{name}.{n}.{ext}")
                continue
            try:
                with dst, open(ref["path"], "rb") as src:
                    shutil.copyfileobj(src, dst)
            except OSError:
                os.remove(dest)
                raise
            return dest


class _BadParams(Exception):
    pass


def _step(step, explain, registry):
    keep = ("index", "block_id", "version", "settings", "depth", "parent", "cached", "seconds")
    item = {k: step[k] for k in keep if k in step}
    if explain:
        impls = registry.block(step["block_id"])["implementations"]
        impl = next((i for i in impls if i.get("machine") == step.get("provider")), {})
        item["tool"] = {"name": step.get("provider"), "version": step.get("upstream_version"),
                        "license": impl.get("manifest", {}).get("upstream", {}).get("license")}
    return item


def _primary(ports):
    for port in ports.values():
        if port.get("primary"):
            return port["type"]
    return next(iter(ports.values()))["type"]


def _tool_result(data, is_error=False):
    if is_error:
        text = f"{data['code']}: {data['message']}" + (f"\nwhere: {data['where']}" if data.get("where") else "") \
            + (f"\nfix: {data['fix']}" if data.get("fix") else "")
    else:
        text = json.dumps(data, indent=2, ensure_ascii=False, default=str)
    return {"content": [{"type": "text", "text": text}], "structuredContent": json.loads(json.dumps(data, default=str)),
            "isError": is_error}


def _rpc_error(ident, code, message):
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}


_TYPES = {"string": str, "integer": int, "number": (int, float),
          "boolean": bool, "object": dict, "array": list}


def _check(args, schema):
    """The small slice of JSON Schema our tools use. Errors teach, like every other error here."""
    props = schema["properties"]
    for name in schema["required"]:
        if name not in args:
            raise ToolError("argument.missing", f"{name} is required", f"add {name}: {_describe(props[name])}")
    for name, value in args.items():
        if name not in props:
            raise ToolError("argument.unknown", f"there is no argument called {name}", "available: " + ", ".join(props))
        rule = props[name]
        kind = rule.get("type")
        ok = isinstance(value, _TYPES[kind]) and not (isinstance(value, bool) and kind != "boolean")
        if kind in ("integer", "number") and ok and not rule.get("minimum", value) <= value <= rule.get("maximum", value):
            ok = False
        if kind == "array" and ok:
            ok = len(value) >= rule.get("minItems", 0) and all(isinstance(v, str) for v in value)
        if not ok:
            raise ToolError("argument.invalid", f"{name} must be {_describe(rule)}", f"for example {name}: {_example(rule)}")


def _describe(rule):
    kind = rule["type"]
    return {"array": "a non-empty list of strings", "object": "an object",
            "integer": "an integer" + (f" from {rule['minimum']} to {rule['maximum']}" if "minimum" in rule else ""),
            "number": "a number" + (f" from {rule['minimum']} to {rule['maximum']}" if "minimum" in rule else ""),
            "boolean": "true or false", "string": "a string"}[kind]


def _example(rule):
    return {"array": '["photo.png"]', "object": "{}", "integer": str(rule.get("default", 1)),
            "number": str(rule.get("default", 1.0)), "boolean": "true", "string": '"image.filter.blur"'}[rule["type"]]


def create(config, deps):
    return MCP(deps["pipeline"], deps["registry"], deps["runtime"])
