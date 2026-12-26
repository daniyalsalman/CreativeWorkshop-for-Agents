"""pipeline@1: every run is a recipe; a single block is a one-step recipe.

load → compile (resolve, type-check, validate settings, flatten nested recipes) → plan / run.

A chain (steps as a list) feeds each output to the next step. A graph (steps as a map) names its
steps and wires them, so one file can become several. Both compile to the same flat list of steps,
and every step carries its `wires`: which port reads the input, an earlier step, or a file.
"""
import math
import os

import yaml


class _RecipeLoader(yaml.SafeLoader):
    def __init__(self, stream):
        super().__init__(stream)
        self._keys = set()

    def compose_node(self, parent, index):
        # Check explicit keys before merge expansion. An alias points to the
        # original node, so capture the line where the key actually occurs.
        mark = self.peek_event().start_mark
        node = super().compose_node(parent, index)
        if isinstance(parent, yaml.MappingNode) and index is None and isinstance(node, yaml.ScalarNode):
            key = (parent, node.tag, node.value)
            if key in self._keys:
                raise yaml.YAMLError(f"duplicate key {node.value!r} on line {mark.line + 1}")
            self._keys.add(key)
        return node


class Pipeline:
    def __init__(self, registry, router, executor, store):
        self.registry, self.router, self.executor, self.store = registry, router, executor, store

    # ------------------------------------------------------------ pipeline@1

    def load(self, target, settings=None):
        settings = settings or {}
        if target.endswith((".yaml", ".yml")) or os.path.isfile(target):
            if not os.path.isfile(target):
                raise _error("recipe.not-found", f"no recipe file at {target}", "check the path")
            try:
                with open(target, encoding="utf-8") as f:
                    recipe = yaml.load(f, Loader=_RecipeLoader)
            except (OSError, UnicodeError, yaml.YAMLError) as exc:
                raise _error("recipe.invalid", f"cannot read recipe {target}: {exc}", "check the file and its YAML")
            _check_shape(recipe, target)
            if settings:
                raise _error("recipe.no-settings", "recipes don't expose settings in this version",
                             "edit the settings inside the recipe file, or run a single block with flags")
            return {**recipe, "name": recipe.get("recipe") or os.path.basename(target)}
        block = self.registry.block(target)
        if block is None:
            _, candidates = self._suggest(target)
            raise _error("block.unknown", f"there is no block called {target}",
                         "did you mean: " + ", ".join(candidates) if candidates else "try: cw search <words>")
        return {"name": block["id"], "input": _primary(block["inputs"])[1],
                "output": _primary(block["outputs"])[1], "steps": [{target: settings}], "all_outputs": True}

    def compile(self, recipe, constraints=None):
        return self._link(recipe, constraints)[0]

    def plan(self, target, files, settings=None, constraints=None):
        recipe, steps, outputs, refs = self._prepare(target, files, settings, constraints)
        kinds = {ref["type"] for ref in refs}
        in_type = kinds.pop() if len(kinds) == 1 else "Any"
        trails, types, planned = [{"input": ref} for ref in refs], {"input": in_type}, []
        for index, step in enumerate(steps):
            hits = []
            for source, trail in zip(files, trails):
                inputs = _gather(step, trail)
                hit = self.executor.lookup(_for_source(step, source), inputs) if inputs else None
                hits.append(hit)
                trail[index] = hit
            record = _public(step, types.get(_origin(step["wires"][step["in_port"]]), step["in_type"]))
            for port, spec in step["outputs"].items():
                types[(index, port)] = record["in_type"] if spec["type"] == "Any" else spec["type"]
            planned.append({**record, "cached": all(hits)})
        return {"recipe": recipe["name"], "input": in_type, "output": types[_origin(next(iter(outputs.values())))],
                "outputs": {name: types[_origin(wire)] for name, wire in outputs.items()},
                "files": len(refs), "steps": planned}

    def run(self, target, files, settings=None, on_step=None, constraints=None):
        _, steps, outputs, refs = self._prepare(target, files, settings, constraints)
        results = []
        try:
            for source, ref in zip(files, refs):
                made, trail = {"input": ref}, []
                for index, step in enumerate(steps):
                    inputs = _gather(step, made)
                    done = self.executor.execute(_for_source(step, source), inputs)
                    made[index] = done["outputs"]
                    record = _public(step, inputs[step["in_port"]]["type"])
                    record.update(index=index + 1, cached=done["cached"], seconds=done["seconds"],
                                  provider=done["provider"], upstream_version=done["upstream_version"],
                                  output=done["outputs"][step["out_port"]])
                    trail.append(record)
                    if on_step:
                        on_step(source, record)
                named = {name: _read(wire, made) for name, wire in outputs.items()}
                results.append({"input": source, "output": next(iter(named.values())), "outputs": named, "steps": trail})
        finally:
            self.executor.close()
        return results

    # ------------------------------------------------------------ linking

    def _link(self, recipe, constraints=None, source=None, stack=(), depth=0, where="", steps=None):
        """Flatten a recipe into `steps`; return them and where each named output comes from.

        A wire is ("input",), ("step", index, port) or ("file", path). `source` is what feeds this
        recipe: the person's file at the top, a step of the outer recipe when nested.
        """
        where, steps = where or recipe["name"], [] if steps is None else steps
        context = (constraints, stack, depth, where, steps)
        if isinstance(recipe["steps"], dict):
            return steps, self._link_graph(recipe, source or ("input",), context)
        current, wire, made = recipe["input"], source or ("input",), {}
        for number, item in enumerate(recipe.get("steps") or [], start=1):
            name, settings = _parse_step(item, f"{where} › step {number}")
            here = f"{where} › step {number} ({name.partition('@')[0]})"
            made = self._add(name, settings, {None: (wire, current)}, here, context)
            wire, current = next(iter(made.values()))
        if recipe.get("output") and recipe["output"] != "Any" and recipe["output"] != current:
            raise _error("recipe.output-mismatch", f"{recipe['name']} promises {recipe['output']} but ends with {current}",
                         "fix the last step or the recipe's output type", where)
        if recipe.get("all_outputs"):      # one block asked for by name: everything it makes
            return steps, {name: wire for name, (wire, _) in made.items()}
        return steps, {(recipe.get("output") or current).lower(): wire}

    def _link_graph(self, recipe, source, context):
        where = context[3]
        (in_name, in_type), = recipe["inputs"].items()
        known = {"inputs": {in_name: (source, in_type)}}
        for name, step in recipe["steps"].items():
            here = f"{where} › {name}"
            block, given, settings = _parse_named_step(name, step, here)
            wires = {port: _follow(ref, known, here) for port, ref in given.items()}
            known[name] = self._add(block, settings, wires, f"{here} ({block.partition('@')[0]})", context)
        outputs = {}
        for name, promise in recipe["outputs"].items():
            wire, kind = _follow(promise["from"], known, f"{where} › outputs › {name}")
            if promise["type"] not in ("Any", kind):
                raise _error("recipe.output-mismatch", f"{recipe['name']} promises {promise['type']} as {name}, "
                             f"but {promise['from']} is {kind}", "fix the wire or the promised type", where)
            outputs[name] = wire
        return outputs

    def _add(self, name, settings, wires, here, context):
        """Add one block to the plan, or everything inside it. Returns {output port: (wire, type)}, primary first."""
        constraints, stack, depth, where, steps = context
        primary_wire = wires.get(None) or next(iter(wires.values()))
        name, _, major = name.partition("@")
        block = self._find(name, primary_wire[1], here)
        block_id = block["id"]
        if major and block["version"].split(".")[0] != major:
            raise _error("block.version", f"{block_id} is version {block['version']}, not @{major}",
                         f"use {block_id}@{block['version'].split('.')[0]}", here)
        in_port, in_type = _primary(block["inputs"])
        out_port, out_type = _primary(block["outputs"])
        wires = {in_port if port is None else port: wire for port, wire in wires.items()}
        # a file given to a port is a wire too: `--subtitle words.srt`
        for port in [p for p in block["inputs"] if p != in_port and p in settings]:
            settings = dict(settings)
            path = str(settings.pop(port))
            kind = self.registry.type_for_file(path, block["inputs"][port]["type"]) or "Any"
            wires[port] = (("file", path, kind), kind)
        self._check_wires(block, in_port, wires, here)
        settings = _validate(block, settings, here)
        impls = self.router.choose(block, constraints)
        chosen, current = impls[0], wires[in_port][1]
        if chosen["kind"] == "recipe":
            if block_id in stack:
                raise _error("recipe.cycle", f"{block_id} contains itself", "remove the circular step", here)
            if settings:
                raise _error("recipe.no-settings", f"{block_id} is a recipe and exposes no settings",
                             "remove the settings from this step", here)
            _, made = self._link(self.load(chosen["path"]), constraints, wires[in_port][0], stack + (block_id,),
                                 depth + 1, f"{where} › {block_id}", steps)
            types = {port: spec["type"] for port, spec in block["outputs"].items()}
            if next(iter(made)) not in types:   # a recipe behind a contract: its main output is the contract's
                made = {out_port: next(iter(made.values()))}
            return {port: (wire, current if types[port] == "Any" else types[port]) for port, wire in made.items()}
        steps.append({
            "block_id": block_id, "version": block["version"], "settings": settings,
            "deterministic": block["deterministic"], "outputs": block["outputs"],
            "in_port": in_port, "out_port": out_port, "in_type": in_type, "out_type": out_type,
            "wires": {port: wire for port, (wire, _) in wires.items()},
            "impl": chosen, "fallbacks": [i for i in impls[1:] if i["kind"] == "provider"],
            "depth": depth, "parent": where, "where": here})
        ports = [out_port] + [p for p in block["outputs"] if p != out_port]
        return {p: (("step", len(steps) - 1, p), current if block["outputs"][p]["type"] == "Any"
                    else block["outputs"][p]["type"]) for p in ports}

    def _find(self, name, current, here):
        block_id, candidates = self.registry.resolve(name, current)
        if block_id is None:   # it may exist for another type: then the real problem is the wire
            elsewhere = [b["id"] for b in self.registry.blocks() if b["id"].endswith("." + name)]
            block_id = elsewhere[0] if len(elsewhere) == 1 else None
        if block_id is None:
            raise _error("block.unknown", f"no block {name!r} works on {current}", "use one of: "
                         + ", ".join(candidates) if candidates else "try: cw search", here)
        return self.registry.block(block_id)

    def _check_wires(self, block, in_port, wires, here):
        unknown = sorted(set(wires) - set(block["inputs"]))
        if unknown:
            raise _error("wire.unknown-port", f"{block['id']} has no input {', '.join(unknown)}",
                         "available: " + ", ".join(block["inputs"]), here)
        for port, spec in block["inputs"].items():
            if port not in wires:
                if port == in_port or not spec.get("optional"):
                    raise _error("wire.missing", f"{block['id']} also needs {port} ({spec['type']})",
                                 f"give it a file: --{port} <path>, or wire a step to it in a graph recipe", here)
                continue
            want, got = spec["type"], wires[port][1]
            if want not in ("Any", got):
                converters = [b["id"] for b in self.registry.search(input_type=got, output_type=want)]
                raise _error("wire.type-mismatch", f"{block['id']} expects {want}, but receives {got}",
                             f"add {converters[0]} before it" if converters else
                             f"nothing converts {got} to {want} yet", here)

    # ------------------------------------------------------------ helpers

    def _prepare(self, target, files, settings, constraints):
        recipe = self.load(target, settings)
        steps, outputs = self._link(recipe, constraints)
        refs = self._inputs(recipe, files)
        workspace = (constraints or {}).get("workspace", "")

        def locate(path):
            return os.path.abspath(os.path.join(workspace, os.path.expanduser(path)))

        for step in steps:
            for port, wire in step["wires"].items():
                if wire[0] == "file":
                    path = locate(wire[1])
                    if not os.path.isfile(path):
                        raise _error("input.not-found", f"no file at {path}", f"check {port}", step["where"])
                    step["wires"][port] = ("ref", self.store.put(path, wire[2]))
            step["display_settings"] = step["settings"].copy()
            for name, value in step["settings"].items():
                if not isinstance(value, str) or not value.strip():
                    continue
                if name in ("extra_audio", "extra_images", "extra_pdfs", "extra_videos"):
                    paths = _split_paths(value, locate)
                    if name == "extra_pdfs" and step["settings"].get("bookmarks"):
                        step["extra_titles"] = [_title(item) for item in paths]
                elif name.endswith("_path") or name in ("reference", "second_video"):
                    paths = [value]
                else:
                    continue
                resolved = []
                for item in paths:
                    if not item.strip():
                        continue
                    path = locate(item.strip())
                    if not os.path.isfile(path):
                        raise _error("input.not-found", f"no file at {path}", f"check {name}", step["where"])
                    if step["deterministic"]:
                        path = self.store.put(path, self.registry.type_for_file(path) or "Any")["path"]
                    resolved.append(path)
                step["settings"][name] = ",".join(resolved)
        return recipe, steps, outputs, refs

    def _inputs(self, recipe, files):
        wanted = recipe["input"] if "input" in recipe else next(iter(recipe["inputs"].values()))
        if not files:
            raise _error("input.missing", f"{recipe['name']} needs an input file ({wanted})",
                         f"add a file: cw run {recipe['name']} photo.png")
        refs = []
        for path in files:
            kind = self.registry.type_for_file(path, wanted)
            if not os.path.isfile(path):
                raise _error("input.not-found", f"no file at {path}", "check the path")
            if wanted != "Any" and kind != wanted:
                raise _error("wire.type-mismatch", f"{path} is {kind or 'an unknown type'}, but "
                             f"{recipe['name']} takes {wanted}", "pass a file of the right type")
            refs.append(self.store.put(path, kind or "Any"))
        return refs

    def _suggest(self, name):
        for media_type in ("Image",):
            block_id, candidates = self.registry.resolve(name, media_type)
            if block_id:
                return block_id, [block_id]
        return None, candidates


def _title(path):
    return os.path.splitext(os.path.basename(path))[0]


def _for_source(step, source):
    """Bookmarked merges depend on the original names, even when the stored bytes are identical."""
    if step["block_id"] != "document.pdf.merge" or not step["settings"]["bookmarks"]:
        return step
    titles = [_title(source), *step.get("extra_titles", ())]
    # The executor keys and sends these settings together. Keep the public settings and other batch inputs intact.
    return {**step, "settings": {**step["settings"], "_bookmark_titles": titles}}


def _split_paths(value, locate):
    """Prefer the shortest existing name that leaves a valid list, including empty slots."""
    pieces = value.split(",")
    count = len(pieces)

    def name(start, end):
        return ",".join(pieces[start:end]).strip()

    def file_end(start, ends):
        for end in ends:
            path = name(start, end)
            if not path or os.path.isfile(locate(path)):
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
            first = start + (folder.count(",") if folder and os.path.isdir(locate(folder)) else 0)
            end = next((e for e in range(first + 1, limit)
                        if os.path.splitext(pieces[e - 1].strip())[1][1:].isalnum()), limit)
            paths.append(name(start, end))
            break
        if path := name(start, end):
            paths.append(path)
        start = end
    return paths


def _check_shape(recipe, target):
    """A chain has `input` and a list of steps; a graph has `inputs`, `outputs` and a map of steps."""
    if isinstance(recipe, dict) and isinstance(recipe.get("input"), str) and isinstance(recipe.get("steps"), list):
        return
    if not isinstance(recipe, dict) or not isinstance(recipe.get("steps"), dict) or not recipe["steps"]:
        raise _error("recipe.invalid", f"invalid chain in {target}", "provide an input type and a list of steps")
    inputs, outputs = recipe.get("inputs"), recipe.get("outputs")
    if not isinstance(inputs, dict) or len(inputs) != 1 or not all(isinstance(v, str) for v in inputs.values()):
        raise _error("recipe.invalid", f"invalid inputs in {target}", "name one input and its type: inputs: { clip: Video }")
    if "inputs" in recipe["steps"]:
        raise _error("recipe.invalid", f"a step in {target} is called inputs", "rename it; $inputs is the recipe's own input")
    if not isinstance(outputs, dict) or not outputs or not all(
            isinstance(o, dict) and set(o) == {"type", "from"} and all(isinstance(v, str) for v in o.values())
            for o in outputs.values()):
        raise _error("recipe.invalid", f"invalid outputs in {target}",
                     "give every output a type and a wire: reel: { type: Video, from: $reel }")


def _parse_named_step(name, step, where):
    given = step.get("in") if isinstance(step, dict) else None
    if isinstance(given, str):
        given = {None: given}      # one wire needs no port name: it goes to the main input
    if not isinstance(step, dict) or not isinstance(step.get("use"), str) or set(step) - {"use", "in", "with"} \
            or not isinstance(given, dict) or not given or not isinstance(step.get("with") or {}, dict):
        raise _error("recipe.invalid", f"invalid step {name}",
                     "write it as { use: <block>, in: $step, with: { setting: value } }", where)
    return step["use"], given, step.get("with") or {}


def _follow(ref, known, where):
    """$step or $step.port → its wire and type. Only steps written above can be read, so graphs never loop."""
    step, _, port = ref[1:].partition(".") if isinstance(ref, str) and ref.startswith("$") else ("", "", "")
    if step not in known:
        raise _error("wire.unknown", f"{ref!r} is not a step above this one",
                     "use one of: " + ", ".join("$" + k for k in known), where)
    ports = known[step]
    if port and port not in ports:
        raise _error("wire.unknown", f"{step} has no {port}",
                     "use one of: " + ", ".join(f"${step}.{p}" for p in ports), where)
    return ports[port] if port else next(iter(ports.values()))


def _origin(wire):
    """The key a wire reads from: "input", or (step index, port)."""
    return "input" if wire[0] == "input" else (wire[1], wire[2]) if wire[0] == "step" else None


def _read(wire, made):
    if wire[0] == "ref":
        return wire[1]
    return made["input"] if wire[0] == "input" else (made.get(wire[1]) or {}).get(wire[2])


def _gather(step, made):
    """Every input a step needs, or None when an earlier step has not produced it yet."""
    inputs = {port: _read(wire, made) for port, wire in step["wires"].items()}
    return inputs if all(inputs.values()) else None


def _parse_step(item, where):
    if isinstance(item, str):
        return item, {}
    if isinstance(item, dict) and len(item) == 1:
        (name, settings), = item.items()
        if isinstance(name, str) and (settings is None or isinstance(settings, dict) and all(isinstance(k, str) for k in settings)):
            return name, settings or {}
    raise _error("recipe.invalid", "invalid step", "use a block name or one block mapped to its settings", where)


def _validate(block, given, where):
    spec, result = block["settings"], {}
    unknown = sorted(set(given) - set(spec))
    if unknown:
        raise _error("setting.unknown", f"{block['id']} has no setting {', '.join(unknown)}",
                     "available: " + (", ".join(spec) or "none"), where)
    for name, rule in spec.items():
        if name not in given:
            if "default" in rule:
                result[name] = rule["default"]
            continue
        value = given[name]
        kind = rule.get("type")
        ok = {"number": isinstance(value, (int, float)) and not isinstance(value, bool),
              "integer": isinstance(value, int) and not isinstance(value, bool),
              "boolean": isinstance(value, bool), "string": isinstance(value, str)}.get(kind, True)
        if not ok or isinstance(value, float) and not math.isfinite(value):
            if name.endswith("password"):
                raise _error("setting.invalid", f"{name} must be a {kind}", "provide a password as text", where)
            raise _error("setting.invalid", f"{name} must be a {kind}, got {value!r}", f"for example {name}: {rule.get('default')}", where)
        if "enum" in rule and value not in rule["enum"]:
            raise _error("setting.invalid", f"{name} must be one of {', '.join(map(str, rule['enum']))}, got {value!r}",
                         f"for example {name}: {rule['enum'][0]}", where)
        if "minimum" in rule and value < rule["minimum"] or "maximum" in rule and value > rule["maximum"]:
            raise _error("setting.invalid", f"{name} must be between {rule.get('minimum')} and {rule.get('maximum')}, got {value!r}",
                         f"for example {name}: {rule.get('default', rule.get('minimum'))}", where)
        result[name] = value
    return result


def _public(step, in_type):
    return {k: step[k] for k in ("block_id", "version", "depth", "parent", "where")} | {
        "in_type": in_type, "out_type": in_type if step["out_type"] == "Any" else step["out_type"],
        "settings": {k: "***" if k.endswith("password") else v for k, v in step["display_settings"].items()},
        "provider": step["impl"]["machine"], "upstream_version": step["impl"].get("upstream_version")}


def _primary(ports):
    for name, port in ports.items():
        if port.get("primary"):
            return name, port["type"]
    name = next(iter(ports))
    return name, ports[name]["type"]


def _error(code, message, fix, where=""):
    exc = RuntimeError(message)
    exc.error = {"code": code, "message": message, "where": where, "fix": fix}
    return exc


def create(config, deps):
    return Pipeline(deps["registry"], deps["router"], deps["executor"], deps["store"])
