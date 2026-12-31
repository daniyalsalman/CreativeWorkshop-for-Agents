"""Conformance: check provider bindings and recipes against their contracts.

    .venv/bin/python conformance/run.py                                  # every utility and recipe
    .venv/bin/python conformance/run.py image.filter.blur pillow         # only these utilities or providers
    .venv/bin/python conformance/run.py --list                           # the checks, without running them
    .venv/bin/python conformance/run.py --jobs 4                         # four checks at a time
Runs each bound capability and recipe with default settings on the CC0 fixture for its input type and
checks: outputs exist, have the declared types, and PNG sizes match what the provider reports.
"""
import argparse
import difflib
from concurrent.futures import ThreadPoolExecutor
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
    "RawImage": os.path.join(ROOT, "conformance", "fixtures", "raw", "landscape.dng"),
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
    "image.convert.cubemap": os.path.join(ROOT, "conformance", "fixtures", "image", "sphere.png"),
    "design.template.render": os.path.join(ROOT, "docs", "guides", "fill-a-design", "badge.svg"),
    "video.restore.color-drift": os.path.join(ROOT, "conformance", "fixtures", "video", "color-drift.mkv"),
    "audio.analyze.chords": os.path.join(ROOT, "conformance", "fixtures", "audio", "music.ogg"),
    "video.frames.action-photo": os.path.join(ROOT, "conformance", "fixtures", "video", "thrown-ball.mp4"),
    "video.generate.animatic": os.path.join(ROOT, "conformance", "fixtures", "data", "shots.json"),
    "image.segment.sheet-panels": os.path.join(ROOT, "conformance", "fixtures", "image", "sheet-panels.png"),
    "design.chart.from-table": os.path.join(ROOT, "conformance", "fixtures", "data", "visitors.csv"),
    "design.chart.map": os.path.join(ROOT, "conformance", "fixtures", "data", "countries.csv"),
    "design.diagram.from-text": os.path.join(ROOT, "conformance", "fixtures", "text", "diagram.txt"),
    "design.typeset.sheet-music": os.path.join(ROOT, "conformance", "fixtures", "text", "song.txt"),
    "document.generate.labels": os.path.join(ROOT, "conformance", "fixtures", "data", "addresses.csv"),
    "image.background.signature": os.path.join(ROOT, "conformance", "fixtures", "image", "signature.jpg"),
    "design.code.qr-batch": os.path.join(ROOT, "conformance", "fixtures", "data", "forms.csv"),
    "video.composite.twin-takes": os.path.join(ROOT, "conformance", "fixtures", "video", "twin-first.mp4"),
    "video.transform.flatten-360": os.path.join(ROOT, "conformance", "fixtures", "video", "room-360.mp4"),
    "video.restore.lock-background": os.path.join(ROOT, "conformance", "fixtures", "video", "background-wobble.mkv"),
    "video.composite.green-screen": os.path.join(ROOT, "conformance", "fixtures", "video", "green-screen.mp4"),
    "video.restore.texture-shimmer": os.path.join(ROOT, "conformance", "fixtures", "video", "shimmer-texture.mkv"),
    "image.organize.deduplicate": os.path.join(ROOT, "conformance", "fixtures", "archive", "photos.zip"),
    "image.analyze.duplicates": os.path.join(ROOT, "conformance", "fixtures", "archive", "photos.zip"),
    "image.composite.panorama": os.path.join(ROOT, "conformance", "fixtures", "image", "panorama-left.jpg"),
    "image.composite.long-screenshot": os.path.join(ROOT, "conformance", "fixtures", "image", "scroll-first.png"),
    "font.generate.handwriting": os.path.join(ROOT, "conformance", "fixtures", "image", "handwriting.png"),
    "image.analyze.codes": os.path.join(ROOT, "conformance", "fixtures", "image", "codes.png"),
    "video.timeline.split-scenes": os.path.join(ROOT, "conformance", "fixtures", "video", "scenes.mp4"),
    "video.generate.chart-race": os.path.join(ROOT, "conformance", "fixtures", "data", "chart-race.csv"),
    "video.generate.travel-map": os.path.join(ROOT, "conformance", "fixtures", "text", "journey.txt"),
    "video.timeline.join-continuation": os.path.join(ROOT, "conformance", "fixtures", "video", "continuation-first.mp4"),
    "document.pdf.bookmarks": os.path.join(ROOT, "conformance", "fixtures", "document", "headings.pdf"),
    "design.typeset.math": os.path.join(ROOT, "conformance", "fixtures", "text", "steps.tex"),
    "document.pdf.to-pdfa": os.path.join(ROOT, "conformance", "fixtures", "document", "archive-source.pdf"),
    "animation.sprite.unpack": os.path.join(ROOT, "conformance", "fixtures", "image", "sprites.png"),
    "document.scan.cleanup": os.path.join(ROOT, "conformance", "fixtures", "document", "scan.pdf"),
    "document.scan.searchable-copy": os.path.join(ROOT, "conformance", "fixtures", "document", "scan.pdf"),
    "vector.convert.icon-font": os.path.join(ROOT, "conformance", "fixtures", "archive", "icons.zip"),
    "image.layers.to-psd": os.path.join(ROOT, "conformance", "fixtures", "layered", "character.ai"),
    "audio.mix.match-room": os.path.join(ROOT, "conformance", "fixtures", "audio", "speech.flac"),
    "audio.edit.fit-length": os.path.join(ROOT, "conformance", "fixtures", "audio", "music.ogg"),
    "audio.edit.bleep": os.path.join(ROOT, "conformance", "fixtures", "audio", "speech.flac"),
    "audio.mix.microphones": os.path.join(ROOT, "conformance", "fixtures", "archive", "microphones.zip"),
    "audio.restore.de-ess": os.path.join(ROOT, "conformance", "fixtures", "audio", "speech.flac"),
    "audio.restore.enhance-speech": os.path.join(ROOT, "conformance", "fixtures", "audio", "speech.flac"),
    "document.convert.markup": os.path.join(ROOT, "conformance", "fixtures", "document", "sample.md"),
    "document.convert.html-to-pdf": os.path.join(ROOT, "conformance", "fixtures", "document", "sample.html"),
    "document.convert.office-format": os.path.join(ROOT, "conformance", "fixtures", "document", "sample.xlsx"),
    "document.generate.photo-calendar": os.path.join(ROOT, "conformance", "fixtures", "archive", "photos.zip"),
    "document.generate.crossword": os.path.join(ROOT, "conformance", "fixtures", "text", "crossword.txt"),
    "document.pdf.fill-form": os.path.join(ROOT, "conformance", "fixtures", "document", "form.pdf"),
    "document.pdf.mail-merge": os.path.join(ROOT, "conformance", "fixtures", "document", "form.pdf"),
    "document.extract.tables": os.path.join(ROOT, "conformance", "fixtures", "document", "table.pdf"),
    "document.extract.attachments": os.path.join(ROOT, "conformance", "fixtures", "document", "attachments.pdf"),
    "document.pdf.detach-attachments": os.path.join(ROOT, "conformance", "fixtures", "document", "attachments.pdf"),
    "document.convert.markdown-to-pdf": os.path.join(ROOT, "conformance", "fixtures", "document", "sample.md"),
    "video.analyze.track-faces": os.path.join(ROOT, "conformance", "fixtures", "video", "face.mp4"),
    "video.audio.sync": os.path.join(ROOT, "conformance", "fixtures", "video", "take.mp4"),
    "video.timeline.multicam": os.path.join(ROOT, "conformance", "fixtures", "archive", "multicam.zip"),
    "video.timeline.export-edit": os.path.join(ROOT, "conformance", "fixtures", "data", "export-edit.json"),
    "video.composite.replace-surface": os.path.join(ROOT, "conformance", "fixtures", "video", "sign.mp4"),
    "video.restore.remove-object": os.path.join(ROOT, "conformance", "fixtures", "video", "passer-by.mp4"),
    "video.effects.blur-faces": os.path.join(ROOT, "conformance", "fixtures", "video", "face.mp4"),
    "video.effects.hide-areas": os.path.join(ROOT, "conformance", "fixtures", "video", "face.mp4"),
    "video.segment.remove-background": os.path.join(ROOT, "conformance", "fixtures", "video", "face.mp4"),
    "video.effects.text-behind-subject": os.path.join(ROOT, "conformance", "fixtures", "video", "face.mp4"),
    "video.transform.reframe-smart": os.path.join(ROOT, "conformance", "fixtures", "video", "face.mp4"),
    "image.analyze.text": os.path.join(ROOT, "conformance", "fixtures", "image", "text-sample.png"),
    "image.animated.optimize": os.path.join(ROOT, "conformance", "fixtures", "image", "anim.gif"),
    "image.animated.extract-frames": os.path.join(ROOT, "conformance", "fixtures", "image", "anim.gif"),
    "image.animated.color-adjust": os.path.join(ROOT, "conformance", "fixtures", "image", "anim.gif"),
}

EXTRA_FIXTURES = {      # when a second input needs more than any file of its type
    "design.template.render": {"list": os.path.join(ROOT, "docs", "guides", "fill-a-design", "guests.csv"),
                               "photos": os.path.join(ROOT, "docs", "guides", "fill-a-design", "photos.zip")},
    "video.restore.lock-background": {"mask": os.path.join(ROOT, "conformance", "fixtures", "video", "background-mask.mkv")},
    "font.inspect.compare": {"other": os.path.join(ROOT, "conformance", "fixtures", "font", "greek.ttf")},
    # the sample font names itself for old Macs only; nearly every font, and this copy, also does for Windows
    "document.generate.labels": {"font": os.path.join(ROOT, "conformance", "fixtures", "font", "windows-names.ttf")},
    "document.generate.photo-calendar": {"events": os.path.join(ROOT, "conformance", "fixtures", "data", "dates.csv")},
    "video.timeline.chapters": {"chapters": os.path.join(ROOT, "conformance", "fixtures", "text", "chapters.txt")},
    "video.timeline.join-continuation": {"following": os.path.join(ROOT, "conformance", "fixtures", "video", "continuation-following.mp4")},
    "video.composite.twin-takes": {"second": os.path.join(ROOT, "conformance", "fixtures", "video", "twin-second.mp4")},
    "font.merge.combine": {"other": os.path.join(ROOT, "conformance", "fixtures", "font", "greek.ttf")},
    "3d.uv.unwrap": {"painting": os.path.join(ROOT, "conformance", "fixtures", "image", "codes.png")},
    "image.composite.panorama": {"following": os.path.join(ROOT, "conformance", "fixtures", "image", "panorama-right.jpg")},
    "image.composite.long-screenshot": {"following": os.path.join(ROOT, "conformance", "fixtures", "image", "scroll-next.png")},
    "animation.sprite.unpack": {"atlas": os.path.join(ROOT, "conformance", "fixtures", "data", "sprites.json")},
    "document.pdf.mail-merge": {"data": os.path.join(ROOT, "conformance", "fixtures", "data", "forms.csv")},
    "video.color.match-look": {"reference": FIXTURES["Video"]},
    "video.audio.match-mix": {"reference": FIXTURES["Video"]},
    "audio.mix.match-room": {"reference": os.path.join(ROOT, "conformance", "fixtures", "audio", "speech.flac")},
    "video.audio.sync": {"audio": os.path.join(ROOT, "conformance", "fixtures", "audio", "speech.flac")},
    "video.timeline.multicam": {"audio": None, "edit": None},
    "video.timeline.export-edit": {
        "media_archive": os.path.join(ROOT, "conformance", "fixtures", "archive", "export-edit.zip"),
        "media_map": os.path.join(ROOT, "conformance", "fixtures", "data", "export-edit-media.json"),
    },
    "vector.convert.icon-font": {"codes": os.path.join(ROOT, "conformance", "fixtures", "data", "icons.json")},
    "video.effects.hide-areas": {"areas": os.path.join(ROOT, "conformance", "fixtures", "data", "areas.json")},
    "audio.edit.bleep": {"transcript": os.path.join(ROOT, "conformance", "fixtures", "data", "transcript.json")},
    "video.generate.animatic": {"pictures": os.path.join(ROOT, "conformance", "fixtures", "archive", "animatic.zip")},
    "video.composite.titles": {"titles": os.path.join(ROOT, "conformance", "fixtures", "text", "titles.txt"), "font": None},      # the tiny sample font lacks these letters
    "video.timeline.slideshow": {"beats": os.path.join(ROOT, "conformance", "fixtures", "data", "beats.json")},
    "video.timeline.apply-edit-blueprint": {
        "blueprint": os.path.join(ROOT, "conformance", "fixtures", "data", "edit-blueprint.json"),
    },
}


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    return struct.unpack(">II", head[16:24])


def check(registry, pipeline, block, impl):
    """(passed, the line to print) for one implementation of one block."""
    label = f"{impl.get('machine', 'recipe')} · {block['id']}"
    in_type = next(p["type"] for p in block["inputs"].values() if p.get("primary"))
    try:
        fixture = CAPABILITY_FIXTURES.get(block["id"], FIXTURES[in_type])
        extra = {name: FIXTURES[p["type"]] for name, p in block["inputs"].items() if not p.get("primary")}
        if block["id"] == "video.effects.text-behind-subject":
            extra.pop("font")  # Exercise the default fonts. The tiny sample font lacks letters in TITLE.
        extra.update(EXTRA_FIXTURES.get(block["id"], {}))
        extra = {name: path for name, path in extra.items() if path is not None}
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
        return True, f"  ✓ {label}"
    except Exception as exc:
        return False, f"  ✗ {label}: {getattr(exc, 'error', {}).get('message', exc)}"


def provider_of(impl):
    return impl.get("machine", "recipe")


def select(checks, names, parser):
    """The checks for the named utility ids and providers; every check when no name is given."""
    if not names:
        return checks
    ids = {block["id"] for block, _ in checks}
    providers = {provider_of(impl) for _, impl in checks}
    unknown = [name for name in names if name not in ids and name not in providers]
    if unknown:
        close = [f"{name} (did you mean {match}?)" if (match := _close(name, ids | providers)) else name
                 for name in unknown]
        parser.error(f"no utility or provider called {', '.join(close)}. See --list.")
    return [(block, impl) for block, impl in checks
            if block["id"] in names or provider_of(impl) in names]


def _close(name, known):
    matches = difflib.get_close_matches(name, sorted(known), n=1, cutoff=0.6)
    return matches[0] if matches else None


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="conformance/run.py",
        description="Check provider bindings and recipes against their contracts. "
                    "With no names, every check runs, as in CI.")
    parser.add_argument("names", nargs="*", metavar="name",
                        help="utility ids such as image.filter.blur, or provider names such as pillow "
                             "(recipe for the recipes); all of them if none is given")
    parser.add_argument("--list", action="store_true", help="list the checks that would run, without running them")
    parser.add_argument("--jobs", type=positive, default=1, help="how many checks to run at the same time")
    options = parser.parse_args(argv)

    system = compose(os.path.join(ROOT, "assembly", "default.yaml"))
    registry, pipeline = system["registry"], system["pipeline"]
    checks = [(block, impl) for block in registry.blocks() for impl in block["implementations"]]
    checks = select(checks, options.names, parser)
    if options.list:
        for block, impl in checks:
            print(f"  {provider_of(impl)} · {block['id']}")
        print(f"\n{len(checks)} check" + ("" if len(checks) == 1 else "s"))
        return 0

    failures, passed = [], 0
    with ThreadPoolExecutor(options.jobs) as pool:
        results = pool.map(lambda item: check(registry, pipeline, *item), checks)
        for (block, impl), (ok, line) in zip(checks, results):
            print(line, flush=True)
            if ok:
                passed += 1
            else:
                failures.append(f"{provider_of(impl)} · {block['id']}")
    print(f"\n{passed} passed · {len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
