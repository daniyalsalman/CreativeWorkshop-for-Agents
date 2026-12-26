"""registry@1: every block, its contract, and the one thing that implements it.

One utility, one implementation: a second tool or recipe for a utility that is already
covered adds nothing, so it is reported as a problem and ignored.

Reads three kinds of files and nothing else:
  spec/capabilities/**.yaml      contracts
  providers/*/machine.yaml       native implementations (bindings)
  recipes/**.yaml                composed implementations, or new blocks
"""
import difflib
import glob
import json
import math
import os
import re

import yaml

# Words that carry no meaning in a request.
FILLER = set("a an the and or of to in on for with from into onto by at as is are it its this that these those my your "
             "our their me i we you can could would should will want need please help how do does what which some any "
             "all just make makes making get let use using so then than more most way thing something up".split())

# Words that say which kind of file, not what to do with it. Alone they list everything for that kind.
KINDS = set("image photo picture video movie footage clip audio sound pdf document svg vector font mesh 3d model "
            "file".split())

# Everyday words -> the words contracts use. Phrases first.
MEANS = {
    "black and white": "grayscale", "cut out": "background remove", "remove bg": "background remove",
    "remove exif": "metadata strip", "remove location": "metadata strip", "strip location": "metadata strip",
    "text to speech": "aloud speech", "text into speech": "aloud speech", "text to audio": "aloud speech",
    "speech to text": "transcribe speech", "speech into text": "transcribe speech", "voice to text": "transcribe speech",
    "tts": "aloud", "voiceover": "aloud",
    "remove noise": "denoise", "speed up": "speed", "slow down": "speed", "file size": "compress shrink", "color blind": "simulate cvd",
    "smaller": "resize compress shrink", "shrink": "compress", "reduce": "compress", "bigger": "scale resize",
    "vertical": "reframe vertical", "portrait": "reframe vertical", "caption": "subtitle", "subs": "subtitle",
    "photo": "image", "picture": "image", "movie": "video", "footage": "video", "clip": "video", "sound": "audio",
    "song": "audio music", "bpm": "tempo", "jpg": "jpeg", "tif": "tiff", "word": "docx", "excel": "xlsx",
    "spreadsheet": "xlsx office", "powerpoint": "pptx office", "slides": "pptx", "cutout": "background remove",
    "unlock": "decrypt", "password": "encrypt decrypt", "protect": "encrypt", "combine": "merge concat",
    "join": "merge concat", "gps": "metadata", "exif": "metadata", "scan": "ocr", "noise": "denoise",
    "noisy": "denoise", "hiss": "denoise", "clean": "denoise clean", "louder": "normalize loudness volume",
    "loud": "loudness normalize", "shaky": "stabilize", "shake": "stabilize", "shorten": "trim", "mirror": "flip",
    "minify": "optimize", "collage": "grid", "colour": "color", "stl": "mesh", "obj": "mesh", "glb": "mesh",
    "fix": "repair", "straighten": "perspective rotate", "logo": "logo vector", "thumbnail": "thumbnail poster",
}
WEIGHTS = {"name": 2.4, "kind": 1.8, "formats": 0.8, "summary": 1.0}
KEEP = 0.4                                      # results scoring under 40% of the best one are left out


class Registry:
    def __init__(self, spec_dir, providers_dir, recipes_dir):
        self.types = _load(os.path.join(spec_dir, "media-types", "types.yaml"))["types"]
        self._blocks = {}
        self._words = None                      # the search index, built by the first search
        self.problems = []
        for path in sorted(glob.glob(os.path.join(spec_dir, "capabilities", "**", "*.yaml"), recursive=True)):
            self._add_capability(_load(path))
        for path in sorted(glob.glob(os.path.join(providers_dir, "*", "machine.yaml"))):
            self._add_provider(path, _load(path))
        for path in sorted(glob.glob(os.path.join(recipes_dir, "**", "*.yaml"), recursive=True)):
            try:
                recipe = _load(path)
            except (OSError, UnicodeError, yaml.YAMLError) as exc:
                self.problems.append(f"{path}: cannot read: {exc}")
                continue
            self._add_recipe(path, recipe, recipes_dir)
        self._levels = {}
        for block_id in self._blocks:
            self._blocks[block_id]["level"] = self._level(block_id, ())

    # ------------------------------------------------------------ registry@1

    def blocks(self):
        return sorted(self._blocks.values(), key=lambda b: b["id"])

    def block(self, block_id):
        return self._blocks.get(block_id.split("@")[0])

    def media_type(self, name):
        return self.types.get(name)

    def type_for_file(self, path, expected=None):
        ext = os.path.splitext(path)[1].lstrip(".").lower()
        # JSON is ordinary Data unless a specific input opts into content recognition.
        required = self.types.get(expected, {}).get("json_keys")
        if ext == "json" and required and _json_keys(path).issuperset(required):
            return expected
        for name, spec in self.types.items():
            if ext in spec.get("extensions", []):
                return name
        return None

    def resolve(self, name, current_type):
        """Full id, or a short name resolved in the home domain of the type flowing through."""
        name = name.split("@")[0]
        if name in self._blocks:
            return name, []
        home = (self.types.get(current_type) or {}).get("home")
        if home and f"{home}.{name}" in self._blocks:
            return f"{home}.{name}", []
        if f"media.{name}" in self._blocks:
            return f"media.{name}", []
        fitting = [b["id"] for b in self.blocks() if _primary(b["inputs"])[1] in (current_type, "Any")]
        short = {f.split(".", 1)[1]: f for f in fitting}
        close = difflib.get_close_matches(name, list(short) + fitting, n=5, cutoff=0.4)
        unique = list(dict.fromkeys(short.get(c, c) for c in close))
        return None, unique or fitting[:8]

    def search(self, text="", input_type=None, output_type=None):
        """Blocks for a request in everyday words, best first. No words: everything the types allow."""
        fits = [b for b in self.blocks() if _fits(b, input_type, output_type)]
        if not text.strip():
            return fits
        exact = self.block(text.strip().lower())
        if exact:
            return [exact] if exact in fits else []
        wanted = _request(text)
        index = self._index()
        scores, on_topic = {}, set()
        for words, is_kind in wanted:
            for block_id, score in index.score(words).items():
                scores.setdefault(block_id, []).append(score)
                if not is_kind:
                    on_topic.add(block_id)
        only_kinds = all(is_kind for _, is_kind in wanted)
        said = {term for words, _ in wanted for term in words}
        kinds = {term for words, is_kind in wanted if is_kind for term in words}
        source, target = _conversion(text)
        found = []
        for b in fits:
            takes = _primary(b["inputs"])[1]
            extensions = self.types.get(takes, {}).get("extensions", [])
            makes = _formats(b) | set(_words(b["summary"]))     # some make one fixed format: "into a crisp PNG"
            made = self.types.get(_primary(b["outputs"])[1], {}).get("extensions", [])
            converts = _converts(b, source, target, extensions, made, makes)
            hits = scores.get(b["id"], [])
            if not converts and not (only_kinds and hits) and b["id"] not in on_topic:
                continue
            score = sum(hits) * (0.4 + 0.6 * len(hits) / len(wanted))
            if len(hits) == len(wanted) and said.issuperset(_terms(b["id"].split(".")[-1])):
                score *= 1.4                    # "crop image" names image.geometry.crop outright
            if kinds and (takes == "Any" or kinds.intersection([*_terms(takes), *extensions])):
                score *= 1.2                    # "caption my video" starts from a video, not from a subtitle file
            # a named conversion (png to jpg) goes to the blocks that take and make those formats, plainest first
            plain = (0, "convert" not in b["id"].split("."), b["level"]) if converts else (1,)
            found.append((plain, -score, b["level"], b["id"], b))
        found.sort(key=lambda f: f[:4])
        known = {f for spec in self.types.values() for f in spec.get("extensions", [])}
        if source in known and target in known and not any(f[0][0] == 0 for f in found):
            return []                               # a named format conversion nobody actually implements
        best = min((f[1] for f in found), default=0)
        return [f[-1] for f in found if only_kinds or f[0][0] == 0 or f[1] <= best * KEEP]

    def _index(self):
        if self._words is None:
            self._words = _Index(self.blocks())
        return self._words

    # ------------------------------------------------------------ loading

    def _add_capability(self, c):
        self._blocks[c["capability"]] = {
            "id": c["capability"], "version": c["version"], "summary": c["summary"],
            "inputs": c["inputs"], "outputs": c["outputs"], "settings": c.get("settings") or {},
            "deterministic": c.get("deterministic", True), "defined_by": "spec",
            "implementations": []}

    def _add_provider(self, path, m):
        if m.get("kind") != "provider":
            return
        for binding in (m.get("bindings") or []):
            block_id, _, major = binding.partition("@")
            block = self._blocks.get(block_id)
            if block is None or block["version"].split(".")[0] != major:
                self.problems.append(f"{m['machine']}: binds {binding}, which is not in spec/")
                continue
            if block["implementations"]:
                self.problems.append(f"{m['machine']}: {block_id} is already covered; "
                                     "bind only utilities nothing covers yet")
                continue
            block["implementations"].append({
                "kind": "provider", "machine": m["machine"], "dir": os.path.dirname(path),
                "manifest": m, "status": m.get("status", "experimental"), "version": m.get("version"),
                "upstream_version": (m.get("upstream") or {}).get("version")})

    def _add_recipe(self, path, r, recipes_dir):
        if not _well_formed(r):
            self.problems.append(f"{path}: a recipe needs its inputs, its outputs and its steps")
            return
        block_id = r.get("recipe")
        expected = os.path.relpath(path, recipes_dir)[:-len(".yaml")].replace(os.sep, ".")
        if block_id != expected:
            self.problems.append(f"{path}: 'recipe: {block_id}' should be '{expected}' (it comes from the path)")
            return
        impl = {"kind": "recipe", "path": path, "status": r.get("status", "experimental"),
                "version": r.get("version"), "steps": r.get("steps", [])}
        inputs, outputs = _recipe_ports(r)
        existing = self._blocks.get(block_id)
        if existing:   # a recipe that composes a contract from spec/
            if existing["implementations"]:
                self.problems.append(f"{path}: {block_id} is already covered; a recipe adds nothing here")
                return
            given = _primary(inputs)[1], _primary(outputs)[1]
            if (_primary(existing["inputs"])[1], _primary(existing["outputs"])[1]) != given:
                self.problems.append(f"{path}: ports {given[0]} → {given[1]} don't match the contract of {block_id}")
                return
            existing["implementations"].append(impl)
            return
        self._blocks[block_id] = {
            "id": block_id, "version": r.get("version", "0.1.0"), "summary": r.get("summary", ""),
            "inputs": inputs, "outputs": outputs,
            "settings": {}, "deterministic": True, "defined_by": "recipe", "implementations": [impl]}

    def _level(self, block_id, stack):
        """Pyramid level: 1 for atoms, 1 + the highest level inside for recipes."""
        if block_id in self._levels:
            return self._levels[block_id]
        block = self._blocks.get(block_id)
        if block is None or block_id in stack:
            return 0
        if any(i["kind"] == "provider" for i in block["implementations"]):
            level = 1
        else:
            level, current = 0, _primary(block["inputs"])[1]
            recipe = next((i for i in block["implementations"] if i["kind"] == "recipe"), None)
            steps = (recipe or {}).get("steps", [])
            for item in ([s["use"] for s in steps.values()] if isinstance(steps, dict) else steps):
                name = item if isinstance(item, str) else next(iter(item))
                inner, _ = self.resolve(name, current)
                if inner is None:
                    break
                level = max(level, self._level(inner, stack + (block_id,)))
                out_type = _primary(self._blocks[inner]["outputs"])[1]
                if out_type != "Any":
                    current = out_type
            level += 1
        self._levels[block_id] = level
        return level


def _recipe_ports(r):
    """A chain has one input and output, named after their types; a graph names its own, first one primary."""
    if "input" in r:
        return ({r["input"].lower(): {"type": r["input"], "primary": True}},
                {r["output"].lower(): {"type": r["output"], "primary": True}})
    def ports(types):
        return {name: {"type": kind, **({"primary": True} if i == 0 else {})} for i, (name, kind) in enumerate(types.items())}
    return ports(r["inputs"]), ports({name: out["type"] for name, out in r["outputs"].items()})


def _well_formed(r):
    """Whether a recipe has the parts the registry reads: a chain of steps, or a graph of named ones."""
    if not isinstance(r, dict):
        return False
    steps = r.get("steps")
    if "input" in r:
        return (isinstance(r["input"], str) and isinstance(r.get("output"), str) and isinstance(steps, list)
                and all(isinstance(s, str) or isinstance(s, dict) and len(s) == 1 for s in steps))
    inputs, outputs = r.get("inputs"), r.get("outputs")
    return (all(part and isinstance(part, dict) for part in (inputs, outputs, steps))
            and all(isinstance(o, dict) and "type" in o for o in outputs.values())
            and all(isinstance(s, dict) and "use" in s for s in steps.values()))


class _Index:
    """BM25 over each block's name, kind, formats and summary; a rare word says more than a common one."""

    def __init__(self, blocks):
        self.docs = {b["id"]: {
            "name": _terms(b["id"]),
            "kind": _terms(" ".join([_primary(b["inputs"])[1], _primary(b["outputs"])[1]])),
            "formats": _terms(" ".join(_formats(b))), "summary": _terms(b["summary"])} for b in blocks}
        self.mean = {f: sum(len(d[f]) for d in self.docs.values()) / max(len(self.docs), 1) or 1 for f in WEIGHTS}
        self.seen_in = {}
        for block_id, doc in self.docs.items():
            for term in {t for terms in doc.values() for t in terms}:
                self.seen_in.setdefault(term, set()).add(block_id)

    def score(self, words):
        """Each block's score for one word of the request; what the word can also mean counts a little less."""
        weights = {}
        for n, word in enumerate(words):
            for term, closeness in self._close(word):
                weights[term] = max(weights.get(term, 0), closeness * (0.7 if n else 1))
        scores = {}
        for term, weight in weights.items():
            blocks = self.seen_in[term]
            rarity = math.log(1 + (len(self.docs) - len(blocks) + 0.5) / (len(blocks) + 0.5))
            for block_id in blocks:
                value = 0
                for field, boost in WEIGHTS.items():
                    terms = self.docs[block_id][field]
                    count = terms.count(term)
                    value += boost * count * 2.2 / (count + 1.2 * (0.25 + 0.75 * len(terms) / self.mean[field]))
                scores.setdefault(block_id, []).append(value * rarity * weight)
        return {block_id: max(values) + 0.5 * (sum(values) - max(values)) for block_id, values in scores.items()}

    def _close(self, word):
        """Index terms a word stands for: itself, a longer or shorter form, or, failing that, a likely typo."""
        found = [(t, 1 if t == word else 0.75) for t in self.seen_in
                 if t == word or len(word) >= 4 and t.startswith(word) or len(t) >= 5 and word.startswith(t)]
        if found or len(word) < 5:
            return found
        alike = 0.8 if len(word) < 7 else 0.85      # long words share more by chance: translate, transition
        return [(t, 0.55) for t in difflib.get_close_matches(word, self.seen_in, n=3, cutoff=alike) if t[0] == word[0]]


def _request(text):
    """[(terms, is_kind)] for each word that means something, its everyday meanings after it."""
    text = f" {' '.join(_words(text.lower()))} "
    groups = []
    for phrase in (p for p in MEANS if " " in p):
        if f" {phrase} " in text:
            groups.append((_terms(MEANS[phrase]), False))
            text = text.replace(f" {phrase} ", " ")
    means = {_stem(word): meaning for word, meaning in MEANS.items()}
    kinds = {_stem(word) for word in KINDS}
    for word in text.split():
        if word not in FILLER:
            stem = _stem(word)
            groups.append(([stem] + [t for t in _terms(means.get(stem, "")) if t != stem], stem in kinds))
    return groups


ALIASES = {"jpg": "jpeg", "tif": "tiff", "word": "docx"}


def _conversion(text):
    """("png", "jpeg") for "PNG to JPG" and "convert PNG into JPG", else nothing."""
    match = re.fullmatch(r"(?:(?:convert|turn) )?(?:an? )?(\w+) (?:to|into) (?:an? )?(\w+)", text.strip().lower())
    return (ALIASES.get(match[1], match[1]), ALIASES.get(match[2], match[2])) if match else (None, None)


def _formats(b):
    return {ALIASES.get(f, f) for key in ("format", "to")
            for f in map(str, b["settings"].get(key, {}).get("enum", []))}


def _converts(b, source, target, extensions, made, makes):
    """Whether a block really turns `source` into `target`, honouring a direction written in its name."""
    if source not in extensions:
        # "video to GIF" names the input type. Prefer an explicit GIF encoder over a preview.
        return source == _primary(b["inputs"])[1].lower() and target in _formats(b)
    # An explicit target may be outside the primary type, e.g. a spreadsheet exported as JSON.
    if target in _formats(b):
        return True
    if target not in made or target not in makes:
        return False
    named = re.search(r"(\w+)-to-(\w+)", b["id"].split(".")[-1])
    if named:
        return (ALIASES.get(named[1], named[1]), ALIASES.get(named[2], named[2])) == (source, target)
    # When both formats belong to the same media type (e.g. docx and pdf are both Documents),
    # only an explicit output format setting proves which way the block converts.
    return source not in made and not _formats(b)


def _fits(b, input_type, output_type):
    takes, makes = _primary(b["inputs"])[1], _primary(b["outputs"])[1]
    return ((not input_type or takes in (input_type, "Any"))
            and (not output_type or makes == output_type or (makes == "Any" and input_type == output_type)))


def _words(text):
    return re.findall(r"[a-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", text).lower())


def _terms(text):
    return [_stem(w) for w in _words(text)]


def _stem(word):
    if len(word) <= 3 or any(c.isdigit() for c in word):
        return word
    for suffix in ("ings", "ing", "ion", "ers", "er", "ed", "es", "e", "ly"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[:-len(suffix)]
    return word[:-1] if word.endswith("s") and not word.endswith("ss") else word


def _primary(ports):
    for name, port in ports.items():
        if port.get("primary"):
            return name, port["type"]
    name = next(iter(ports))
    return name, ports[name]["type"]


def _json_keys(path):
    """The top-level keys of a JSON file: none if it holds something else, cannot be read, or is yet to be written."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            content = json.load(f)
    except (OSError, ValueError, RecursionError):
        return set()
    return set(content) if isinstance(content, dict) else set()


def _load(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


class _DeferredRegistry:
    """The MCP handshake and tool list need no catalog. Load it on first use."""

    def __init__(self, paths):
        self._paths = paths
        self._registry = None

    def __getattr__(self, name):
        if self._registry is None:
            self._registry = Registry(*self._paths)
        return getattr(self._registry, name)


def create(config, deps):
    paths = (config["spec_dir"], config["providers_dir"], config["recipes_dir"])
    if os.environ.get("CW_DEFER_CATALOG") == "1":
        return _DeferredRegistry(paths)
    return Registry(*paths)
