"""Provider tests for fontTools adapter."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from fontTools.fontBuilder import FontBuilder
from fontTools.ttLib import TTFont

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
FONT = os.path.join(ROOT, "conformance", "fixtures", "font", "sample.ttf")


class FontToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True, text=True,
                             encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def invoke(self, cap, font_path=FONT, settings=None):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        fmt = os.path.splitext(font_path)[1].lstrip(".")
        return self.call({"method": "invoke", "params": {
            "capability": cap, "settings": settings or {},
            "inputs": {"font": {"path": font_path, "format": fmt}}, "output_dir": out_dir,
        }})[0]

    def test_web_and_desktop_roundtrip(self):
        web = self.invoke("font.convert.web@1", settings={"format": "woff2"})["result"]["outputs"]["font"]
        self.assertEqual(web["format"], "woff2")
        desk = self.invoke("font.convert.desktop@1", font_path=web["path"])["result"]["outputs"]["font"]
        self.assertEqual(desk["format"], "ttf")

    def test_static_instance_pins_unspecified_axes_at_defaults(self):
        path = os.path.join(self.tmp, "variable.ttf")
        with TTFont(FONT) as font:
            builder = FontBuilder(font=font)
            builder.setupFvar([("wght", 100, 400, 900, "Weight"), ("wdth", 50, 100, 150, "Width")], [])
            builder.setupGvar({})
            builder.save(path)
        result = self.invoke("font.instance.static@1", path, {"axes": "wght=700"})["result"]["outputs"]["font"]
        with TTFont(result["path"]) as static:
            self.assertNotIn("fvar", static)
            self.assertEqual(static["OS/2"].usWeightClass, 700)

    def test_static_instance_rejects_unusable_axes(self):
        path = os.path.join(self.tmp, "variable.ttf")
        with TTFont(FONT) as font:
            builder = FontBuilder(font=font)
            builder.setupFvar([("wdth", 50, 100, 150, "Width")], [])
            builder.setupGvar({})
            builder.save(path)
        for axes, message in (("WDTH=80", "no axis WDTH"), ("wdth:80", "axis=value"), ("80", "axis=value")):
            with self.subTest(axes=axes):
                response = self.invoke("font.instance.static@1", path, {"axes": axes})
                self.assertIn(message, response["error"]["message"])
        self.assertIn("result", self.invoke("font.instance.static@1", path))

    def test_outline_conversion_keeps_names_metrics_and_features(self):
        path = os.path.join(self.tmp, "featured.ttf")
        with TTFont(FONT) as font:
            font["name"].setName("Test license", 13, 3, 1, 0x409)
            first = font.getGlyphOrder()[1]
            FontBuilder(font=font).addOpenTypeFeatures(f"feature kern {{ pos {first} {first} -20; }} kern;")
            font.save(path)
            ascent = font["OS/2"].usWinAscent
        for target in ("otf", "ttf"):
            path = self.invoke("font.convert.outlines@1", path, {"target": target})["result"]["outputs"]["font"]["path"]
            with TTFont(path) as converted:
                self.assertEqual("CFF " in converted, target == "otf")
                self.assertIn("GPOS", converted)
                self.assertEqual(converted["name"].getDebugName(13), "Test license")
                self.assertEqual(converted["OS/2"].usWinAscent, ascent)

    def test_coverage_lists_every_codepoint(self):
        path = os.path.join(self.tmp, "many.ttf")
        with TTFont(FONT) as font:
            font.getBestCmap().update(dict.fromkeys(range(0x400, 0x500), "A"))
            font.save(path)
        coverage = self.invoke("font.inspect.coverage@1", path)["result"]["outputs"]["coverage"]
        with open(coverage["path"], encoding="utf-8") as f:
            report = json.load(f)
        self.assertEqual(len(report["codepoints_hex"]), report["codepoint_count"])
        self.assertEqual(report["sample_checked"], "ABC")

    def test_rename_leaves_no_old_names(self):
        path = os.path.join(self.tmp, "localized.ttf")
        with TTFont(FONT) as font:
            font["name"].setName("Old Name", 1, 1, 0, 0)
            font["name"].setName("Old Name", 4, 3, 1, 0x411)
            for name_id in (3, 21, 25):
                font["name"].setName("Old Name", name_id, 3, 1, 0x409)
            font.save(path)
        renamed = self.invoke("font.edit.rename@1", path, {"family": "New", "style": "Bold"})["result"]["outputs"]["font"]
        with TTFont(renamed["path"]) as font:
            names = {r.toUnicode() for r in font["name"].names if r.nameID in (1, 3, 4, 21, 25)}
        self.assertEqual(names, {"New", "New Bold", "New-Bold"})

    def test_metadata_coverage_rename_subset_and_svg(self):
        meta = self.invoke("font.inspect.metadata@1")["result"]["outputs"]["metadata"]
        self.assertGreater(meta["props"]["glyph_count"], 3)

        cov = self.invoke("font.inspect.coverage@1", settings={"text": "ABC"})["result"]["outputs"]["coverage"]
        self.assertTrue(cov["props"]["all_covered"])

        renamed = self.invoke("font.edit.rename@1", settings={"family": "Studio Sans", "style": "Bold"})["result"]["outputs"]["font"]
        meta2 = self.invoke("font.inspect.metadata@1", font_path=renamed["path"])["result"]["outputs"]["metadata"]
        self.assertEqual(meta2["props"]["family"], "Studio Sans")

        sub = self.invoke("font.subset.characters@1", settings={"text": "A", "unicodes": "", "format": "woff2"})["result"]["outputs"]["font"]
        self.assertLess(sub["props"]["glyphs_after"], sub["props"]["glyphs_before"])

        svg = self.invoke("font.convert.glyphs-to-svg@1", settings={"text": "AB"})["result"]["outputs"]["vector"]
        with open(svg["path"], encoding="utf-8") as f:
            self.assertIn("<path", f.read())
        boxes = self.invoke("font.convert.glyphs-to-svg@1", settings={"text": "A\u4f60B\u597d"})
        self.assertIn("does not have these characters: '\u4f60\u597d'", boxes["error"]["message"])

        static = self.invoke("font.instance.static@1", settings={"axes": "wght=600"})["result"]["outputs"]["font"]
        self.assertTrue(os.path.isfile(static["path"]))


if __name__ == "__main__":
    unittest.main()
