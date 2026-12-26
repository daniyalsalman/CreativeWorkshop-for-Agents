"""interface@1: the `cw` command line. Five verbs: search · describe · plan · run · inspect."""
import difflib
import errno
import glob
import json
import os
import shutil
import sys
import tempfile
import time

import yaml

HELP = """{b}cw{r} · CreativeWorkshop

  {b}search{r}   [words] [--in Type] [--out Type]     find blocks
  {b}describe{r} <block>                             what it does, its inputs and settings
  {b}plan{r}     <block|recipe.yaml> <files…>         what will happen, before it happens
  {b}run{r}      <block|recipe.yaml> <files…> [-o path] [--setting value …]
  {b}inspect{r}  <file>                              a file's properties

{d}you never need to know which tool does the work. if you're curious:{r}
  --explain        show which tool did each step, its version and license
  -o path          a named file is replaced. Recipes that make several files take a folder.
                    Generated names are numbered on conflicts.
  --setting=value  for a value that begins with a dash; --port file.srt passes an extra input
  {b}add{r} <tool>       prepare a tool's environment ahead of time

{d}examples{r}
  cw run image.adjust.invert photo.png
  cw run image.geometry.scale photo.png --factor 3 -o big.png
  cw run video.subtitle.burn-in clip.mp4 --subtitle words.srt
  cw run video.subtitle.generate clip.mp4 -o out/
  cw run recipes/image/effect/negative-glow.yaml photos/*.png -o out/
"""


class CLI:
    def __init__(self, pipeline, registry, runtime):
        self.pipeline, self.registry, self.runtime = pipeline, registry, runtime
        color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
        self.c = {k: (v if color else "") for k, v in
                  dict(b="\033[1m", d="\033[2m", r="\033[0m", g="\033[32m", red="\033[31m",
                       y="\033[33m", cy="\033[36m", m="\033[35m").items()}

    def main(self, argv):
        if not argv or argv[0] in ("-h", "--help", "help"):
            print(HELP.format(**self.c))
            return 0
        verb, args = argv[0], argv[1:]
        handler = getattr(self, f"cmd_{verb}", None)
        if handler is None:
            return self._fail({"code": "cli.unknown-verb", "message": f"unknown command {verb!r}",
                               "fix": "use one of: search, describe, plan, run, inspect, add"})
        try:
            if verb == "search":
                _check_search_flags(args)
            code = handler(*_parse(args, self.registry)) or 0
            sys.stdout.flush()
            return code
        except Exception as exc:
            # Windows reports a reader that left early as EINVAL rather than a broken pipe
            if isinstance(exc, BrokenPipeError) or (os.name == "nt" and isinstance(exc, OSError)
                                                    and exc.errno == errno.EINVAL and exc.filename is None):
                # send what is still buffered nowhere, so exit stays quiet
                os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
                return 1
            if hasattr(exc, "error"):
                return self._fail(exc.error)
            raise

    # ------------------------------------------------------------ verbs

    def cmd_search(self, words, options):
        in_type = self._type(options.get("in"))
        out_type = self._type(options.get("out"))
        found = self.registry.search(" ".join(words), in_type, out_type)
        if not found:
            print(f"{self.c['d']}no blocks match{self.c['r']}")
            return 1
        width = max(len(b["id"]) for b in found)
        for b in found:
            io = f"{_primary(b['inputs'])} → {_primary(b['outputs'])}"
            print(f"  {self.c['b']}{b['id']:<{width}}{self.c['r']}  {self.c['m']}L{b['level']}{self.c['r']}  "
                  f"{self.c['cy']}{io:<16}{self.c['r']}  {self.c['d']}{b['summary']}{self.c['r']}")
        print(f"\n{self.c['d']}{len(found)} blocks · cw describe <block> for details{self.c['r']}")

    def _type(self, name):
        """A media type as the registry spells it; callers often type 'image' for Image."""
        if not name or self.registry.media_type(name):
            return name
        known = {_primary(b[side]) for b in self.registry.blocks() for side in ("inputs", "outputs")}
        for kind in known:
            if kind.lower() == name.lower():
                return kind
        return name

    def cmd_describe(self, words, options):
        if len(words) != 1:
            return self._fail({"code": "cli.usage", "message": "describe takes one block", "fix": "cw describe image.adjust.invert"})
        b = self.registry.block(words[0])
        if b is None:
            close = difflib.get_close_matches(words[0], [x["id"] for x in self.registry.blocks()], n=3, cutoff=0.6)
            return self._fail({"code": "block.unknown", "message": f"there is no block called {words[0]}",
                               "fix": f"did you mean {' or '.join(close)}?" if close else "try: cw search <words>"})
        c = self.c
        kind = "atom" if b["level"] == 1 else "recipe"
        print(f"{c['b']}{b['id']}{c['r']}@{b['version'].split('.')[0]}  {c['m']}level {b['level']} · {kind}{c['r']}")
        print(f"{b['summary']}\n")
        for direction, ports in (("in ", b["inputs"]), ("out", b["outputs"])):
            for name, port in ports.items():
                print(f"  {c['d']}{direction}{c['r']}  {name:<10} {c['cy']}{port['type']}{c['r']}"
                      f"{'  ' + c['d'] + '(primary)' + c['r'] if port.get('primary') else ''}"
                      f"{'  ' + c['d'] + '(optional)' + c['r'] if port.get('optional') else ''}")
        if b["settings"]:
            print(f"\n  {c['b']}settings{c['r']}")
            for name, rule in b["settings"].items():
                bounds = f"{rule['minimum']}–{rule['maximum']}" if "minimum" in rule else ", ".join(map(str, rule.get("enum", [])))
                default = f"default {rule['default']}" if "default" in rule else "optional"
                print(f"    {name:<9} {c['cy']}{rule.get('type', ''):<8}{c['r']} {bounds:<24} {c['d']}{default:<14} {rule.get('description', '')}{c['r']}")
        providers = [i for i in b["implementations"] if i["kind"] == "provider"]
        recipe = next((i for i in b["implementations"] if i["kind"] == "recipe"), None)
        if recipe and not options.get("explain"):
            print(f"\n  {c['b']}made of{c['r']}")
            for line in _recipe_lines(recipe["steps"], c):
                print(f"    {line}")
        if not options.get("explain"):
            ready = f"{c['g']}● ready{c['r']}" if b["implementations"] else f"{c['y']}○ not available yet{c['r']}"
            print(f"\n  {ready}  {c['d']}--explain to see what does it{c['r']}")
        print(f"\n  {c['b']}implemented by{c['r']}" if options.get("explain") else "", end="\n" if options.get("explain") else "")
        for impl in b["implementations"] if options.get("explain") else []:
            if impl["kind"] == "provider":
                up = impl["manifest"].get("upstream", {})
                print(f"    {c['g']}●{c['r']} {impl['machine']} {impl['version']}  {c['d']}{up.get('repo', '')} "
                      f"· {up.get('version', '')} · {up.get('license', '')} · {impl['status']}{c['r']}")
                src = (impl["manifest"].get("runtime") or {}).get("source")
                if src:   # point at the exact code, so nobody has to read the upstream repo
                    print(f"      {c['d']}code   {src.get('repo', '')} @ {src.get('ref', '')}{c['r']}")
                    print(f"      {c['d']}paths  {', '.join(src.get('paths', []))}{c['r']}")
                    if src.get("entry"):
                        print(f"      {c['d']}entry  {src['entry']}{c['r']}")
            else:
                print(f"    {c['g']}●{c['r']} recipe {os.path.relpath(impl['path'])}")
                for line in _recipe_lines(impl["steps"], c):
                    print(f"        {line}")
        short = b["id"].split(".", 1)[1]
        extension = lambda kind: (self.registry.media_type(kind) or {}).get("extensions") or ["bin"]
        example = {n: f"my-{n}.{extension(p['type'])[0]}" for n, p in b["inputs"].items()
                   if not p.get("primary") and not p.get("optional")}
        example.update({n: r["default"] for n, r in b["settings"].items() if "default" in r})
        print(f"\n  {c['d']}in a chain:{c['r']}  - {short}{': ' + json.dumps(example) if example else ''}")

    def cmd_plan(self, words, options):
        target, files = self._target(words)
        explain = options.get("explain")
        plan = self.pipeline.plan(target, files, options.get("settings"), _constraints(options))
        c = self.c
        print(f"{c['b']}{plan['recipe']}{c['r']}  {c['cy']}{plan['input']} → {plan['output']}{c['r']}"
              f"  {c['d']}{_plural(plan['files'], 'file')}{c['r']}")
        licenses, last_parent = set(), None
        for i, step in enumerate(plan["steps"], start=1):
            last_parent = self._parent_line(step, last_parent)
            branch = "└─" if i == len(plan["steps"]) else "├─"
            state = f"{c['g']}cached{c['r']}" if step["cached"] else f"{c['y']}will run{c['r']}"
            name = "   " * step["depth"] + f"{step['block_id']}@{step['version'].split('.')[0]}"
            tool = f"{c['d']}→ {step['provider']} {step['upstream_version']:<9}{c['r']}" if explain else ""
            print(f"{branch} {i:>2}  {name:<32} {c['d']}{self._changed(step):<24}{c['r']} {tool}{state}")
            licenses.add(self._license(step))
        if explain:
            print(f"{c['d']}licenses  {' · '.join(sorted(l for l in licenses if l))}{c['r']}")

    def cmd_run(self, words, options):
        target, files = self._target(words)
        c, started, counts = self.c, time.monotonic(), {"steps": 0, "cached": 0}
        state = {"source": None, "parent": None}

        def on_step(source, step):
            if source != state["source"]:
                state["source"], state["parent"] = source, None
                print(f"{c['b']}{os.path.basename(source)}{c['r']}")
            state["parent"] = self._parent_line(step, state["parent"])
            counts["steps"] += 1
            counts["cached"] += step["cached"]
            timing = f"{c['g']}cached{c['r']}" if step["cached"] else f"{step['seconds']:.2f}s"
            name = "   " * step["depth"] + step["block_id"]
            tool = f"  {c['d']}· {step['provider']} {step['upstream_version']}{c['r']}" if options.get("explain") else ""
            print(f" {c['g']}✓{c['r']} {step['index']:>2}  {name:<32} "
                  f"{c['d']}{self._changed(step):<24}{c['r']} {timing:>6}{tool}")

        output = options.get("output")
        if output and self.registry.type_for_file(output) and not os.path.isdir(output):
            made = self.pipeline.plan(target, files, options.get("settings"), _constraints(options))["outputs"]
            count = len(made) * len(files)
            if count > 1:
                names = f": {', '.join(made)}" if len(made) > 1 else ""
                per = f" from {len(files)} inputs" if len(files) > 1 else ""
                raise _error("output.needs-folder", f"{target} makes {count} files{per}{names}",
                             f"give a folder: -o {os.path.splitext(output)[0]}/")
        results = self.pipeline.run(target, files, options.get("settings"), on_step, _constraints(options))
        try:
            written = [path for r in results for path in self._write_all(r, target, output, len(results))]
        except OSError as exc:
            raise _error("output.write-failed", str(exc), "choose a writable output path with -o")
        for path in written:
            print(f"{c['g']}→{c['r']} {path}")
        print(f"{c['d']}done in {time.monotonic() - started:.2f}s · {_plural(counts['steps'], 'step')} · {counts['cached']} cached{c['r']}")

    def cmd_inspect(self, words, options):
        if len(words) != 1:
            return self._fail({"code": "cli.usage", "message": "inspect takes one file", "fix": "cw inspect photo.png"})
        if not os.path.isfile(words[0]):
            message = f"{words[0]} is a folder, not a file" if os.path.isdir(words[0]) else f"no file at {words[0]}"
            return self._fail({"code": "input.not-found", "message": message, "fix": "check the path"})
        kind = self.registry.type_for_file(words[0])
        home = (self.registry.media_type(kind) or {}).get("home")
        block = self.registry.block(f"{home}.analyze.properties") if home else None
        if block is None and (kind in ("Audio", "Video") or words[0].lower().endswith(".pdf")):
            block = self.registry.block("media.metadata.read")
        if block is None:
            return self._fail({"code": "inspect.unsupported", "message": f"no way to inspect {kind or 'this file type'} yet",
                               "fix": "add a provider with an <domain>.analyze.properties binding"})
        result = self.pipeline.run(block["id"], words)[0]   # inspect is just a block
        with open(result["output"]["path"], encoding="utf-8") as f:
            props = json.load(f)
        if block["id"] == "media.metadata.read":
            kind = str(props.pop("kind", kind)).capitalize()
            props.pop("tags", None)
        c = self.c
        print(f"{c['b']}{os.path.basename(words[0])}{c['r']}  {c['cy']}{kind}{c['r']}")
        for key, value in props.items():
            print(f"  {key:<14} {value}")

    def cmd_add(self, words, options):
        if not words:
            return self._fail({"code": "cli.usage", "message": "say which tool to add", "fix": "cw add pillow"})
        providers = {i["machine"]: i for b in self.registry.blocks() for i in b["implementations"] if i["kind"] == "provider"}
        for name in words:
            if name not in providers:
                return self._fail({"code": "tool.unknown", "message": f"no tool called {name}",
                                   "fix": "available: " + ", ".join(sorted(providers))})
            print(f"preparing {name} …")
            self.runtime.ensure(providers[name])
            print(f"{self.c['g']}✓{self.c['r']} {name} ready")

    # ------------------------------------------------------------ helpers

    def _target(self, words):
        if not words:
            raise _error("cli.usage", "say what to run", "cw run <block|recipe.yaml> <files…>")
        files = words[1:]
        if sys.platform == "win32":   # cmd and PowerShell pass *.png through unexpanded
            files = [path for word in files for path in _expand(word)]
        return words[0], files

    def _write_all(self, result, target, output, count):
        """One output keeps the recipe's name; several go to a folder, each named after its output."""
        if len(result["outputs"]) == 1:
            return [self._write(result["output"], result["input"], target, output, count)]
        folder = os.path.join(output, "") if output else None
        return [self._write(ref, result["input"], name, folder, count) for name, ref in result["outputs"].items()]

    def _write(self, ref, source, target, output, count):
        stem = os.path.splitext(os.path.basename(source))[0]
        if output and count == 1 and not output.endswith((os.sep, "/")) and not os.path.isdir(output):
            target_path = _resolve_output_target(output)
            parent = os.path.dirname(os.path.realpath(target_path))  # realpath, not abspath: resolve symlinked dirs before collapsing ..
            os.makedirs(parent, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=parent, prefix=".cw-tmp-") as staging:
                tmp = os.path.join(staging, "data")
                shutil.copyfile(ref["path"], tmp)
                if os.path.exists(target_path):
                    try:
                        shutil.copymode(target_path, tmp)
                    except OSError:
                        pass
                os.replace(tmp, target_path)
            return output
        folder = output or os.path.dirname(source)
        if output:
            os.makedirs(folder, exist_ok=True)
        target = os.path.basename(target)
        if target.endswith((".yaml", ".yml")):
            name = os.path.splitext(target)[0]
        else:
            name = target.rsplit(".", 1)[-1].split("@", 1)[0]
        ext = "jpg" if ref["format"] == "jpeg" else ref["format"]
        dest, n = os.path.join(folder, f"{stem}.{name}.{ext}"), 1
        while True:
            try:
                dst = open(dest, "xb")
            except FileExistsError:
                n += 1
                dest = os.path.join(folder, f"{stem}.{name}.{n}.{ext}")
                continue
            try:
                with dst, open(ref["path"], "rb") as src:
                    shutil.copyfileobj(src, dst)
            except OSError:
                os.remove(dest)
                raise
            return dest

    def _changed(self, step):
        """Only the settings that differ from the defaults: the part of a step worth reading."""
        spec = self.registry.block(step["block_id"])["settings"]
        return " ".join(f"{k}={v}" for k, v in step["settings"].items() if v != spec.get(k, {}).get("default"))

    def _parent_line(self, step, last_parent):
        if step["depth"] > 0 and step["parent"] != last_parent:
            pad = "   " * (step["depth"] - 1)
            print(f"       {pad}{self.c['m']}↳ {step['parent'].split(' › ')[-1]}{self.c['r']}")
        return step["parent"]

    def _license(self, step):
        block = self.registry.block(step["block_id"])
        for impl in block["implementations"]:
            if impl.get("machine") == step["provider"]:
                return impl["manifest"].get("upstream", {}).get("license")

    def _fail(self, error):
        c = self.c
        where = f"   {c['d']}{error['where']}{c['r']}" if error.get("where") else ""
        print(f"{c['red']}✗ {error['code']}{c['r']}{where}", file=sys.stderr)
        print(f"  {error['message']}", file=sys.stderr)
        if error.get("fix"):
            print(f"  {c['d']}fix:{c['r']} {error['fix']}", file=sys.stderr)
        return 1


def _check_search_flags(args):
    # Check the original spelling before the shared parser treats typos as utility settings.
    for arg in args:
        flag = arg.partition("=")[0]
        if flag.startswith("--") and flag not in ("--in", "--out", "--explain", "--output"):
            raise _error("cli.usage", f"unknown search flag {flag}",
                         "search filters are --in Type and --out Type, e.g. cw search blur --in Video")


def _parse(args, registry):
    words, options, settings, i = [], {}, {}, 0
    while i < len(args):
        arg = args[i]
        inline = None
        if arg.startswith("--") and "=" in arg:
            arg, inline = arg.split("=", 1)
        if arg == "--explain":
            options["explain"], i = True, i + 1
        elif arg in ("-o", "--output"):
            path = inline if inline is not None else (args[i + 1] if i + 1 < len(args) else "")
            if not path or path in ("-o", "-h") or path.startswith("--"):
                raise _error("cli.usage", f"{arg} needs a path",
                             f"add a path after {arg}. Use ./ for a literal filename like ./--explain")
            options["output"], i = path, i + (2 if inline is None else 1)
        elif arg.startswith("--"):
            value = inline if inline is not None else (args[i + 1] if i + 1 < len(args) else "")
            if inline is None and (i + 1 == len(args) or value in ("-o", "-h") or value.startswith("--")):
                raise _error("cli.usage", f"{arg} needs a value", f"add a value after {arg}")
            if arg in ("--in", "--out"):
                options[arg[2:]] = value
            else:
                settings[arg[2:].replace("-", "_")] = value
            i += 2 if inline is None else 1
        else:
            words.append(arg)
            i += 1
    block = registry.block(words[0]) if words and settings else None
    for name, value in settings.items():
        if block and name not in block["inputs"] and block["settings"].get(name, {}).get("type") != "string":
            try:
                settings[name] = yaml.safe_load(value)
            except yaml.YAMLError:
                raise _error("setting.invalid", f"invalid value for {name}", "check the setting with cw describe")
    options["settings"] = settings
    return words, options


def _expand(word):
    if "*" not in word and "?" not in word:
        return [word]
    return sorted(glob.glob(word.replace("[", "[[]"))) or [word]   # [ ] are literal in Windows names


def _resolve_output_target(path):
    if os.path.islink(path):
        try:
            os.stat(path)
        except FileNotFoundError:
            pass
        return os.path.realpath(path)
    return path


def _constraints(options):
    return {}


def _recipe_lines(steps, c):
    """How a recipe reads: a chain as a list, a graph as named steps with their wires."""
    for item in steps.items() if isinstance(steps, dict) else steps:
        if isinstance(steps, dict):
            label, step = item
            wires = step["in"] if isinstance(step["in"], str) else ", ".join(f"{p}: {w}" for p, w in step["in"].items())
            settings = f"  {json.dumps(step['with'])}" if step.get("with") else ""
            yield f"{label:<10} {step['use']}{c['d']} ← {wires}{settings}{c['r']}"
        else:
            name, settings = (item, {}) if isinstance(item, str) else next(iter(item.items()))
            extra = f": {json.dumps(settings)}" if settings else ""
            yield f"{c['d']}-{c['r']} {name}{c['d']}{extra}{c['r']}"


def _primary(ports):
    for port in ports.values():
        if port.get("primary"):
            return port["type"]
    return next(iter(ports.values()))["type"]


def _plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def _error(code, message, fix):
    exc = RuntimeError(message)
    exc.error = {"code": code, "message": message, "fix": fix}
    return exc


def create(config, deps):
    return CLI(deps["pipeline"], deps["registry"], deps["runtime"])
