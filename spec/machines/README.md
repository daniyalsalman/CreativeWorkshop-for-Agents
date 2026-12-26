# Machine contracts

In-process machines are Python objects with these methods. All data passed between them is
plain dicts/lists (JSON-compatible). A `media-ref@1` is:

```json
{"hash": "sha256:…", "type": "Image", "format": "png", "path": "/abs/.cw/store/objects/ab/…png", "props": {}}
```

| Contract | Methods |
|---|---|
| `store@1` | `put(path, type, props=None) → ref` · `export(ref, dest) → path` · `workspace() → dir` · `cache_get(key) → outputs or None` · `cache_put(key, outputs)` |
| `registry@1` | `blocks() → [block]` · `block(id) → block or None` · `media_type(name) → dict` · `type_for_file(path, expected=None) → name` · `resolve(name, current_type) → (id, candidates)` · `search(text, input_type=None, output_type=None) → [block]` |
| `router@1` | `choose(block, constraints) → [implementation]` (best first; the rest are fallbacks) |
| `runtime@1` | `ensure(provider) → None` · `session(provider) → session` (`call(method, params) → result`, `close()`) |
| `executor@1` | `cache_key(step, inputs) → key` · `lookup(step, inputs) → outputs or None` · `execute(step, inputs) → result` · `close()` |
| `pipeline@1` | `load(target) → recipe` · `compile(recipe) → steps` · `plan(target, files, settings) → plan` · `run(target, files, settings, on_step=None) → [result]` |
| `interface@1` | `main(argv) → exit code` |

A **block** from the registry:
```json
{"id": "image.adjust.invert", "version": "1.0.0", "summary": "…", "level": 1,
 "inputs": {"image": {"type": "Image", "primary": true}}, "outputs": {…}, "settings": {…},
 "implementations": [{"kind": "provider", "machine": "pillow", …}, {"kind": "recipe", "path": "…", "steps": […]}]}
```
