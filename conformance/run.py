"""Conformance: check provider bindings and recipes against their contracts.

    .venv/bin/python conformance/run.py
Runs each bound capability and recipe with default settings on the CC0 fixture for its input type and
checks: outputs exist, have the declared types, and PNG sizes match what the provider reports.
"""
import os
import struct
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "assembly"))
from compose import compose  # noqa: E402

FIXTURES = {
    "Image": os.path.join(ROOT, "conformance", "fixtures", "image", "landscape.png"),
    "LayeredImage": os.path.join(ROOT, "conformance", "fixtures", "layered", "character.psd"),
    "Rig": os.path.join(ROOT, "conformance", "fixtures", "rig", "character.rig"),
    "Animation": os.path.join(ROOT, "conformance", "fixtures", "animation", "sample.json"),
    "Text": os.path.join(ROOT, "conformance", "fixtures", "text", "sample.txt"),
    "Vector": os.path.join(ROOT, "conformance", "fixtures", "vector", "mark.svg"),
    "Video": os.path.join(ROOT, "conformance", "fixtures", "video", "clip.mp4"),
    "Audio": os.path.join(ROOT, "conformance", "fixtures", "audio", "tone.wav"),
    "Subtitle": os.path.join(ROOT, "conformance", "fixtures", "subtitle", "sample.srt"),
    "Document": os.path.join(ROOT, "conformance", "fixtures", "document", "sample.pdf"),
    "Font": os.path.join(ROOT, "conformance", "fixtures", "font", "sample.ttf"),
    "Mesh": os.path.join(ROOT, "conformance", "fixtures", "mesh", "cube.obj"),
    "Data": os.path.join(ROOT, "conformance", "fixtures", "data", "sample.json"),
    "Palette": os.path.join(ROOT, "conformance", "fixtures", "palette", "sample.palette"),
    "ColorProfile": os.path.join(ROOT, "conformance", "fixtures", "color", "sample.icc"),
    "LUT": os.path.join(ROOT, "conformance", "fixtures", "color", "sample.cube"),
    "Archive": os.path.join(ROOT, "conformance", "fixtures", "archive", "frames.zip"),
    "Any": os.path.join(ROOT, "conformance", "fixtures", "image", "landscape.png"),
}
CAPABILITY_FIXTURES = {
    "image.layers.to-psd": os.path.join(ROOT, "conformance", "fixtures", "layered", "character.ai"),
    "audio.restore.enhance-speech": os.path.join(ROOT, "conformance", "fixtures", "audio", "speech.flac"),
    "document.convert.markup": os.path.join(ROOT, "conformance", "fixtures", "document", "sample.md"),
    "document.convert.html-to-pdf": os.path.join(ROOT, "conformance", "fixtures", "document", "sample.html"),
    "document.convert.office-format": os.path.join(ROOT, "conformance", "fixtures", "document", "sample.xlsx"),
    "document.pdf.fill-form": os.path.join(ROOT, "conformance", "fixtures", "document", "form.pdf"),
    "document.extract.tables": os.path.join(ROOT, "conformance", "fixtures", "document", "table.pdf"),
    "document.convert.markdown-to-pdf": os.path.join(ROOT, "conformance", "fixtures", "document", "sample.md"),
    "video.analyze.track-faces": os.path.join(ROOT, "conformance", "fixtures", "video", "face.mp4"),
    "video.effects.blur-faces": os.path.join(ROOT, "conformance", "fixtures", "video", "face.mp4"),
    "video.effects.hide-areas": os.path.join(ROOT, "conformance", "fixtures", "video", "face.mp4"),
    "video.transform.reframe-smart": os.path.join(ROOT, "conformance", "fixtures", "video", "face.mp4"),
    "image.analyze.text": os.path.join(ROOT, "conformance", "fixtures", "image", "text-sample.png"),
    "image.animated.optimize": os.path.join(ROOT, "conformance", "fixtures", "image", "anim.gif"),
    "image.animated.extract-frames": os.path.join(ROOT, "conformance", "fixtures", "image", "anim.gif"),
}

EXTRA_FIXTURES = {      # when a second input needs more than any file of its type
    "video.effects.hide-areas": {"areas": os.path.join(ROOT, "conformance", "fixtures", "data", "areas.json")},
}


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    return struct.unpack(">II", head[16:24])


system = compose(os.path.join(ROOT, "assembly", "default.yaml"))
registry, pipeline = system["registry"], system["pipeline"]
failures, passed = [], 0
for block in registry.blocks():
    for impl in block["implementations"]:
        label = f"{impl.get('machine', 'recipe')} · {block['id']}"
        in_type = next(p["type"] for p in block["inputs"].values() if p.get("primary"))
        try:
            fixture = CAPABILITY_FIXTURES.get(block["id"], FIXTURES[in_type])
            extra = {name: FIXTURES[p["type"]] for name, p in block["inputs"].items() if not p.get("primary")}
            extra.update(EXTRA_FIXTURES.get(block["id"], {}))
            result = pipeline.run(block["id"], [fixture], extra)[0]
            assert list(result["outputs"]) == list(block["outputs"]) or impl["kind"] == "recipe", "outputs differ from the contract"
            for name, promise in block["outputs"].items():
                out = result["outputs"].get(name, result["output"])
                want = promise["type"]
                if want == "Any":
                    want = registry.type_for_file(fixture) or "Any"
                assert out["type"] == want, f"{name} is {out['type']}, contract says {want}"
                assert os.path.exists(out["path"]), f"{name} file missing"
                if out["format"] == "png":
                    size = png_size(out["path"])
                    assert size == (out["props"]["width"], out["props"]["height"]), f"PNG is {size}, provider reported otherwise"
            passed += 1
            print(f"  ✓ {label}")
        except Exception as exc:
            failures.append(label)
            print(f"  ✗ {label}: {getattr(exc, 'error', {}).get('message', exc)}")
print(f"\n{passed} passed · {len(failures)} failed")
sys.exit(1 if failures else 0)
