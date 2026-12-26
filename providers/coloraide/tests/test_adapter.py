"""Provider tests: run inside the provider's own environment, against the protocol only.

    .cw/envs/coloraide/bin/python -I providers/coloraide/tests/test_adapter.py
"""
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
sys.path.insert(0, os.path.dirname(ADAPTER))
import adapter  # noqa: E402


class Adapter(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    # ------------------------------------------------------------ helpers

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines,
                             capture_output=True, text=True, encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def write(self, name, payload):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        return path

    def invoke(self, capability, settings, input_path, port):
        output_dir = tempfile.mkdtemp(dir=self.dir)
        return self.call({"method": "invoke", "params": {
            "capability": capability, "settings": settings,
            "inputs": {port: {"path": input_path, "format": "json"}},
            "output_dir": output_dir}})[0]

    def output(self, capability, settings, input_path, port, name):
        response = self.invoke(capability, settings, input_path, port)
        self.assertNotIn("error", response, response.get("error"))
        return response["result"]["outputs"][name]

    def read(self, ref):
        with open(ref["path"], encoding="utf-8") as f:
            return json.load(f)

    # ------------------------------------------------------------ protocol

    def test_css_follows_the_gamut_mapping(self):
        path = self.write("color.json", {"color": "oklch(70% 0.4 150)"})
        for mapping, green in (("clip", "213.86"), ("oklch-chroma", "193.")):
            with self.subTest(mapping=mapping):
                out = self.output("color.convert.values@1", {"space": "srgb", "mapping": mapping},
                                  path, "color", "converted")
                self.assertIn(f"rgb(0 {green}", self.read(out)["css"])

    def test_describe_lists_bindings(self):
        result = self.call({"method": "describe"})[0]["result"]
        self.assertEqual(result["provider"], "coloraide")
        self.assertEqual(result["upstream_version"], "8.17.2")
        for binding in ("color.convert.values@1", "color.accessibility.contrast@1",
                        "color.accessibility.simulate-cvd@1", "color.palette.harmony@1",
                        "color.palette.scale@1", "color.palette.swatches@1", "color.palette.export-tokens@1"):
            self.assertIn(binding, result["bindings"])

    def test_unsupported_capability_is_an_error_not_a_crash(self):
        path = self.write("color.json", {"color": "#ff6600"})
        response = self.invoke("image.adjust.invert@1", {}, path, "color")
        self.assertEqual(response["error"]["data"]["code"], "provider.unsupported")

    # ------------------------------------------------------------ convert.values

    def test_convert_values_to_oklch(self):
        path = self.write("color.json", {"color": "#ff6600"})
        ref = self.output("color.convert.values@1",
                          {"space": "oklch", "mapping": "oklch-chroma"}, path, "color", "converted")
        self.assertEqual(ref["format"], "json")
        self.assertEqual(ref["props"], {"space": "oklch", "hex": "#ff6600"})
        report = self.read(ref)
        self.assertEqual(report["input"], "#ff6600")
        self.assertEqual(report["space"], "oklch")
        self.assertAlmostEqual(report["values"]["l"], 0.69579, places=4)
        self.assertAlmostEqual(report["values"]["c"], 0.20426, places=4)
        self.assertAlmostEqual(report["values"]["h"], 43.491, places=2)
        self.assertEqual(report["values"]["alpha"], 1.0)
        self.assertEqual(report["hex"], "#ff6600")
        self.assertEqual(report["rgb"], [255, 102, 0])
        self.assertTrue(report["in_srgb_gamut"])
        self.assertIn("oklch(", report["css"])

    def test_convert_values_reports_srgb_channels_and_alpha(self):
        path = self.write("color.json", {"color": "#ff660080"})
        ref = self.output("color.convert.values@1",
                          {"space": "srgb", "mapping": "oklch-chroma"}, path, "color", "converted")
        report = self.read(ref)
        self.assertEqual(set(report["values"]), {"r", "g", "b", "alpha"})
        self.assertAlmostEqual(report["values"]["r"], 1.0)
        self.assertAlmostEqual(report["values"]["g"], 0.4)
        self.assertAlmostEqual(report["values"]["b"], 0.0)
        self.assertAlmostEqual(report["values"]["alpha"], 0.502, places=3)
        self.assertEqual(report["hex"], "#ff6600")

    def test_convert_values_accepts_bare_string_and_other_spaces(self):
        path = self.write("color.json", "#0066ff")
        ref = self.output("color.convert.values@1",
                          {"space": "hsl", "mapping": "oklch-chroma"}, path, "color", "converted")
        report = self.read(ref)
        self.assertEqual(set(report["values"]), {"h", "s", "l", "alpha"})
        self.assertAlmostEqual(report["values"]["h"], 216.0, places=1)
        self.assertAlmostEqual(report["values"]["s"], 1.0, places=3)
        self.assertAlmostEqual(report["values"]["l"], 0.5, places=3)
        self.assertIn("hsl(", report["css"])

    def test_achromatic_hue_is_valid_json(self):
        path = self.write("gray.json", "#555")
        report = self.read(self.output("color.convert.values@1", {"space": "oklch", "mapping": "clip"},
                                       path, "color", "converted"))
        self.assertEqual(report["values"]["h"], 0.0)

    def test_convert_values_maps_out_of_gamut_colour(self):
        path = self.write("wide.json", {"color": "color(display-p3 1 0 0)"})
        mapped = self.read(self.output("color.convert.values@1",
                                       {"space": "srgb", "mapping": "oklch-chroma"},
                                       path, "color", "converted"))
        clipped = self.read(self.output("color.convert.values@1",
                                        {"space": "srgb", "mapping": "clip"},
                                        path, "color", "converted"))
        self.assertFalse(mapped["in_srgb_gamut"])
        self.assertEqual(mapped["hex"], "#ff0b0c")
        self.assertEqual(clipped["hex"], "#ff0000")

    def test_convert_values_rejects_bad_colour_without_crashing(self):
        path = self.write("bad.json", {"color": "not-a-colour"})
        response = self.invoke("color.convert.values@1",
                               {"space": "oklch", "mapping": "oklch-chroma"}, path, "color")
        self.assertEqual(response["error"]["data"]["code"], "provider.failed")
        self.assertIn("not a valid color", response["error"]["message"])

    # ------------------------------------------------------------ accessibility.contrast

    def test_contrast_reports_ratio_and_wcag_passes(self):
        path = self.write("pair.json", {"foreground": "#1a1a1a", "background": "#fafafa"})
        ref = self.output("color.accessibility.contrast@1", {}, path, "colors", "report")
        report = self.read(ref)
        self.assertEqual(report["foreground"], "#1a1a1a")
        self.assertEqual(report["background"], "#fafafa")
        self.assertAlmostEqual(report["ratio"], 16.67, places=2)
        self.assertTrue(all(report["passes"].values()))
        self.assertEqual(ref["props"]["ratio"], report["ratio"])
        self.assertTrue(ref["props"]["aa_normal"])

    def test_json_with_a_byte_order_mark_is_read(self):
        path = os.path.join(self.dir, "marked.json")
        with open(path, "w", encoding="utf-8-sig") as f:
            json.dump({"foreground": "#000000", "background": "#ffffff"}, f)
        ref = self.output("color.accessibility.contrast@1", {}, path, "colors", "report")
        self.assertEqual(self.read(ref)["ratio"], 21)

    def test_contrast_flags_failed_thresholds(self):
        path = self.write("pair.json", {"foreground": "#767676", "background": "#ffffff"})
        report = self.read(self.output("color.accessibility.contrast@1", {}, path, "colors", "report"))
        self.assertAlmostEqual(report["ratio"], 4.54, places=2)
        self.assertTrue(report["passes"]["aa_normal"])
        self.assertTrue(report["passes"]["aa_large"])
        self.assertFalse(report["passes"]["aaa_normal"])
        self.assertTrue(report["passes"]["aaa_large"])

    def test_contrast_blends_foreground_against_background(self):
        path = self.write("pair.json", {"foreground": "#00000080", "background": "#fff"})
        report = self.read(self.output("color.accessibility.contrast@1", {}, path, "colors", "report"))
        self.assertEqual(report["ratio"], 4.0)
        self.assertFalse(report["passes"]["aa_normal"])

    def test_contrast_requires_two_colours(self):
        path = self.write("bad.json", {"foreground": "#000000"})
        response = self.invoke("color.accessibility.contrast@1", {}, path, "colors")
        self.assertEqual(response["error"]["data"]["code"], "provider.failed")
        self.assertIn("background", response["error"]["message"])

    # ------------------------------------------------------------ palette.harmony

    def test_harmony_triad(self):
        path = self.write("color.json", {"color": "#ff6600"})
        ref = self.output("color.palette.harmony@1",
                          {"harmony": "triad", "space": "oklch", "count": 5}, path, "color", "palette")
        self.assertEqual(ref["format"], "palette")
        self.assertTrue(ref["path"].endswith(".palette"))
        payload = self.read(ref)
        self.assertEqual(payload["count"], 3)
        self.assertEqual([c["hex"] for c in payload["colors"]], ["#ff6600", "#00bd7e", "#9188ff"])
        self.assertEqual(payload["colors"][0]["rgb"], [255, 102, 0])
        self.assertEqual(ref["props"]["harmony"], "triad")
        self.assertEqual(ref["props"]["colors"], ["#ff6600", "#00bd7e", "#9188ff"])

    def test_every_harmony_returns_expected_size(self):
        path = self.write("color.json", {"color": "#ff6600"})
        expected = {"complement": 2, "split": 3, "triad": 3, "square": 4,
                    "rectangle": 4, "analogous": 3, "mono": 5}
        for name, size in expected.items():
            with self.subTest(harmony=name):
                ref = self.output("color.palette.harmony@1",
                                  {"harmony": name, "space": "oklch", "count": 5},
                                  path, "color", "palette")
                payload = self.read(ref)
                self.assertEqual(payload["count"], size)
                self.assertEqual(len(payload["colors"]), size)
                for swatch in payload["colors"]:
                    self.assertRegex(swatch["hex"], r"^#[0-9a-f]{6}$")

    def test_harmony_mono_uses_count_and_space(self):
        path = self.write("color.json", {"color": "#ff6600"})
        ref = self.output("color.palette.harmony@1",
                          {"harmony": "mono", "space": "hsl", "count": 7}, path, "color", "palette")
        payload = self.read(ref)
        self.assertEqual(payload["count"], 7)
        self.assertEqual([c["hex"] for c in payload["colors"]],
                         ["#1f1814", "#472f1f", "#7a431f", "#b85614", "#ff6600", "#f19c63", "#f1cfb8"])

    # ------------------------------------------------------------ palette.scale

    def palette_file(self, colors):
        return self.write("in.palette", {"colors": colors, "count": len(colors)})

    def test_scale_interpolates_between_colors(self):
        path = self.palette_file([{"hex": "#ff6600"}, {"hex": "#0066ff"}])
        ref = self.output("color.palette.scale@1", {"steps": 5, "space": "oklch"}, path, "palette", "palette")
        self.assertEqual(ref["format"], "palette")
        payload = self.read(ref)
        self.assertEqual(payload["count"], 5)
        self.assertEqual([c["hex"] for c in payload["colors"]],
                         ["#ff6600", "#f7477a", "#d144c3", "#9151f5", "#0066ff"])
        self.assertEqual(ref["props"]["count"], 5)
        self.assertEqual(ref["props"]["space"], "oklch")

    def test_scale_accepts_three_colors_rgb_swatches_and_bare_strings(self):
        path = self.palette_file(["#ff0000", {"rgb": [0, 255, 0]}, "#0000ff"])
        ref = self.output("color.palette.scale@1", {"steps": 9, "space": "srgb"}, path, "palette", "palette")
        payload = self.read(ref)
        self.assertEqual(payload["count"], 9)
        self.assertEqual(payload["colors"][0]["hex"], "#ff0000")
        self.assertEqual(payload["colors"][-1]["hex"], "#0000ff")

    def test_scale_needs_at_least_two_colors(self):
        path = self.palette_file([{"hex": "#ff6600"}])
        response = self.invoke("color.palette.scale@1", {"steps": 5, "space": "oklch"}, path, "palette")
        self.assertEqual(response["error"]["data"]["code"], "provider.failed")
        self.assertIn("at least two", response["error"]["message"])

    def swatches(self, colors, columns=6, size=200):
        ref = self.output("color.palette.swatches@1", {"columns": columns, "size": size},
                          self.palette_file(colors), "palette", "vector")
        self.assertEqual(ref["format"], "svg")
        svg = ET.parse(ref["path"]).getroot()
        self.assertEqual(svg.tag, "{http://www.w3.org/2000/svg}svg")
        self.assertEqual(int(svg.get("width")), ref["props"]["width"])
        self.assertEqual(int(svg.get("height")), ref["props"]["height"])
        tiles = svg.findall("{*}g")
        self.assertEqual(len(tiles), len(colors))
        return ref["props"], tiles

    def test_swatches_wrap_in_order_and_map_colours_to_srgb(self):
        colors = ["#fff", {"rgb": [0, 102, 255]}, {"hex": "#123"}, "hsl(120 100% 50%)",
                  "color(display-p3 1 0 0)"]
        props, tiles = self.swatches(colors, columns=3, size=240)
        self.assertEqual(props, {"width": 720, "height": 480, "count": 5, "columns": 3, "rows": 2})
        self.assertIn("translate(0 240)", tiles[3].get("transform"))
        expected = ["#ffffff", "#0066ff", "#112233", "#00ff00", "#ff0b0c"]
        self.assertEqual([t.find("{*}rect").get("fill") for t in tiles], expected)
        for tile, code in zip(tiles, expected):
            self.assertIn(code.upper(), [t.text for t in tile.findall("{*}text")])

    def test_swatches_choose_text_contrast_against_the_visible_colour(self):
        props, tiles = self.swatches(["white", "#000", {"hex": "#000", "alpha": 0.2}])
        self.assertEqual((props["width"], props["height"]), (600, 200))
        self.assertEqual([t.get("fill") for t in tiles], ["#000000", "#ffffff", "#000000"])
        self.assertEqual(float(tiles[2].find("{*}rect").get("fill-opacity")), 0.2)
        self.assertIn("#00000033", [t.text for t in tiles[2].findall("{*}text")])

    def test_single_swatch_shows_coverage_without_inserting_input_markup(self):
        props, tiles = self.swatches([{"hex": "#abc", "name": "<script>bad()</script>", "share": 0.375}])
        self.assertEqual((props["width"], props["height"]), (200, 200))
        self.assertIn("37.5%", [t.text for t in tiles[0].findall("{*}text")])
        self.assertNotIn("script", ET.tostring(tiles[0], encoding="unicode"))

    def test_swatches_ignore_boolean_coverage(self):
        _, tiles = self.swatches([{"hex": "#abc", "share": True}])
        self.assertNotIn("%", "".join(tiles[0].itertext()))

    def test_swatches_reject_empty_and_malformed_palettes(self):
        for colors in ([], ["not-a-colour"], [{"rgb": [1, 2]}], [{"rgb": [True, 0, 0]}],
                       [{"rgb": ["Infinity", "NaN", "-Infinity"]}], [{"hex": "#123", "alpha": "NaN"}],
                       [{"hex": "#123", "alpha": False}]):
            with self.subTest(colors=colors):
                response = self.invoke("color.palette.swatches@1", {"columns": 2, "size": 200},
                                       self.palette_file(colors), "palette")
                self.assertEqual(response["error"]["data"]["code"], "provider.failed")

    def test_tokens_preserve_order_duplicates_names_and_alpha(self):
        path = self.palette_file([{"hex": "#f60", "name": "Sunset"}, {"rgb": [255, 102, 0], "alpha": 0.25},
                                  "#ff660080", "hsl(120 100% 50%)"])
        ref = self.output("color.palette.export-tokens@1", {"prefix": "brand"}, path, "palette", "tokens")
        self.assertEqual(ref["format"], "json")
        self.assertEqual(ref["props"]["count"], 4)
        tokens = self.read(ref)
        self.assertEqual(list(tokens), ["brand-1", "brand-2", "brand-3", "brand-4"])
        self.assertEqual(tokens["brand-1"], {"$type": "color", "$description": "Sunset",
                                             "$value": {"colorSpace": "srgb", "components": [1, 0.4, 0],
                                                        "alpha": 1, "hex": "#ff6600"}})
        self.assertNotIn("$description", tokens["brand-2"])
        self.assertEqual(tokens["brand-2"]["$value"]["alpha"], 0.25)
        self.assertAlmostEqual(tokens["brand-3"]["$value"]["alpha"], 128 / 255)
        self.assertEqual(tokens["brand-4"]["$value"]["hex"], "#00ff00")

    def test_tokens_match_swatch_card_after_gamut_mapping(self):
        colors = ["color(display-p3 1 0 0)", "oklch(65% 0.15 240)", "#123"]
        _, tiles = self.swatches(colors)
        ref = self.output("color.palette.export-tokens@1", {"prefix": "color"},
                          self.palette_file(colors), "palette", "tokens")
        for tile, token in zip(tiles, self.read(ref).values()):
            value = token["$value"]
            self.assertEqual(value["hex"], tile.find("{*}rect").get("fill"))
            self.assertTrue(all(0 <= channel <= 1 for channel in value["components"]))

    def test_tokens_reject_reserved_names_and_empty_palettes(self):
        for prefix, colors in [("", ["red"]), ("$type", ["red"]), ("a.b", ["red"]),
                               ("{ref}", ["red"]), ("accent", [])]:
            with self.subTest(prefix=prefix):
                response = self.invoke("color.palette.export-tokens@1", {"prefix": prefix},
                                       self.palette_file(colors), "palette")
                self.assertEqual(response["error"]["data"]["code"], "provider.failed")

    # ------------------------------------------------------------ accessibility.simulate-cvd

    def cvd_palette(self):
        return self.write("in.palette", {
            "colors": [
                {"hex": "#ff6600", "rgb": [255, 102, 0], "share": 0.6},
                {"hex": "#0066ff", "rgb": [0, 102, 255], "share": 0.4},
            ], "count": 2})

    def test_simulate_cvd_transforms_palette_and_keeps_shares(self):
        path = self.cvd_palette()
        ref = self.output("color.accessibility.simulate-cvd@1",
                          {"condition": "deutan", "amount": 1.0, "method": "vienot"},
                          path, "palette", "palette")
        payload = self.read(ref)
        self.assertEqual(payload["count"], 2)
        self.assertEqual([c["hex"] for c in payload["colors"]], ["#a7a700", "#5656ff"])
        self.assertEqual([c["share"] for c in payload["colors"]], [0.6, 0.4])
        self.assertEqual(ref["props"]["condition"], "deutan")
        self.assertEqual(ref["props"]["colors"], ["#a7a700", "#5656ff"])

    def test_simulate_cvd_amount_zero_leaves_colours_unchanged(self):
        path = self.cvd_palette()
        ref = self.output("color.accessibility.simulate-cvd@1",
                          {"condition": "deutan", "amount": 0.0, "method": "vienot"},
                          path, "palette", "palette")
        payload = self.read(ref)
        self.assertEqual([c["hex"] for c in payload["colors"]], ["#ff6600", "#0066ff"])

    def test_simulate_cvd_conditions_and_methods_all_work(self):
        path = self.cvd_palette()
        results = {}
        for condition in ("protan", "deutan", "tritan"):
            for method in ("vienot", "brettel", "machado"):
                with self.subTest(condition=condition, method=method):
                    ref = self.output("color.accessibility.simulate-cvd@1",
                                      {"condition": condition, "amount": 1.0, "method": method},
                                      path, "palette", "palette")
                    payload = self.read(ref)
                    self.assertEqual(payload["count"], 2)
                    self.assertNotEqual([c["hex"] for c in payload["colors"]], ["#ff6600", "#0066ff"])
                    results[(condition, method)] = tuple(c["hex"] for c in payload["colors"])
        self.assertNotEqual(results[("protan", "vienot")], results[("deutan", "vienot")])
        self.assertNotEqual(results[("deutan", "vienot")], results[("deutan", "brettel")])


    def test_reads_a_gimp_palette(self):
        path = os.path.join(self.dir, "brand.gpl")
        with open(path, "w", encoding="utf-8-sig") as f:
            f.write("GIMP Palette\nName: Brand\nColumns: 2\n# made by hand\n255 102   0\tDeep Orange\n  0 102 255\n")
        payload = self.read(self.output("color.accessibility.simulate-cvd@1",
                                        {"condition": "protan", "amount": 0.0, "method": "brettel"},
                                        path, "palette", "palette"))
        self.assertEqual([c["hex"] for c in payload["colors"]], ["#ff6600", "#0066ff"])

    def test_contrast_needs_a_solid_background(self):
        for background in ("transparent", "#ffffff80"):
            error = self.invoke("color.accessibility.contrast@1", {},
                                self.write("pair.json", {"foreground": "#000", "background": background}), "colors")["error"]
            self.assertIn("see-through", error["message"])

    def test_contrast_is_never_rounded_up_to_a_pass(self):
        ref = self.output("color.accessibility.contrast@1", {},
                          self.write("pair.json", {"foreground": "#0078D7", "background": "white"}), "colors", "report")
        report = self.read(ref)
        self.assertFalse(report["passes"]["aa_normal"])
        self.assertLess(report["ratio"], 4.5)

    def test_accepts_colours_as_people_paste_them(self):
        for text in ("FF6600", " #ff6600 ", "f60"):
            with self.subTest(text=text):
                ref = self.output("color.convert.values@1", {"space": "srgb", "mapping": "clip"},
                                  self.write("color.json", {"color": text}), "color", "converted")
                self.assertEqual(self.read(ref)["hex"], "#ff6600")


class Patterns(unittest.TestCase):
    STYLES = ("dots", "blobs", "stripes", "waves", "triangles", "hexagons")
    DEFAULTS = {"style": "triangles", "seed": 1, "size": 512, "cells": 8, "shade": 0.06,
                "background": "palette", "repeat": 1}
    SVG = "{http://www.w3.org/2000/svg}"

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, colors=("#112233", "#ff6600", "#0066ff"), **settings):
        out = tempfile.mkdtemp(dir=self.dir)
        source = os.path.join(out, "in.palette")
        with open(source, "w", encoding="utf-8") as f:
            json.dump({"colors": list(colors)}, f)
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": "color.generate.pattern@1", "settings": {**self.DEFAULTS, **settings},
            "inputs": {"palette": {"path": source}}, "output_dir": out}}
        done = subprocess.run([sys.executable, "-I", ADAPTER], input=json.dumps(request) + "\n",
                              capture_output=True, text=True, check=True)
        reply = json.loads(done.stdout)
        if "error" in reply:
            return reply["error"]
        with open(reply["result"]["outputs"]["vector"]["path"], "rb") as f:
            return f.read()

    def shapes(self, data):
        return [e for e in ET.fromstring(data).iter() if e.tag in (self.SVG + "path", self.SVG + "circle")]

    def test_the_same_seed_gives_the_same_file_and_another_seed_does_not(self):
        for style in self.STYLES:
            with self.subTest(style):
                self.assertEqual(self.make(style=style, seed=7), self.make(style=style, seed=7))
                self.assertNotEqual(self.make(style=style, seed=7), self.make(style=style, seed=8))

    def test_every_style_is_seamless_at_every_density(self):
        for style in self.STYLES:
            for cells in (2, 3, 9, 32):
                with self.subTest(style=style, cells=cells):
                    shapes, _ = adapter._pattern_layout(style, 3, 512, cells)
                    height = adapter._pattern_height(style, 512, cells)
                    drawn = [c for shape in shapes for c in adapter._pattern_wrap(shape, 512, 1, height)]
                    corners = {tuple(round(v, 3) for v in adapter._pattern_bounds(c)) for c in drawn}
                    # whatever shows at one edge must also arrive from the opposite side
                    for copy in drawn:
                        for dx, dy in ((512, 0), (-512, 0), (0, height), (0, -height)):
                            left, top, right, bottom = adapter._pattern_bounds(adapter._pattern_shifted(copy, dx, dy))
                            if right > 0.01 and bottom > 0.01 and left < 511.99 and top < height - 0.01:
                                self.assertIn(tuple(round(v, 3) for v in (left, top, right, bottom)), corners)

    def test_only_palette_colours_are_used_when_shade_is_off(self):
        for style in self.STYLES:
            with self.subTest(style):
                data = self.make(style=style, shade=0)
                self.assertLessEqual({e.get("fill") for e in self.shapes(data)}, {"#112233", "#ff6600", "#0066ff"})

    def test_bands_that_touch_never_share_a_colour(self):
        for style in ("stripes", "waves"):
            for seed in range(8):
                fills = []
                for e in self.shapes(self.make(style=style, seed=seed, shade=0, cells=7)):
                    if not fills or fills[-1] != e.get("fill"):
                        fills.append(e.get("fill"))
                self.assertGreaterEqual(len(fills), 7, (style, seed))

    def test_one_colour_still_shows_a_pattern(self):
        data = self.make(colors=["#336699"], style="dots", shade=0)
        self.assertNotIn("#336699", {e.get("fill") for e in self.shapes(data)})

    def test_one_colour_has_contrast_in_every_tiled_style(self):
        for style in ("stripes", "waves", "triangles", "hexagons"):
            with self.subTest(style=style):
                shapes = self.shapes(self.make(colors=["#336699"], style=style, shade=0))
                self.assertGreater(len({e.get("fill") for e in shapes}), 1)

    def test_transparency_background_and_repeat(self):
        data = self.make(colors=["#00000000", "#ff000080"], style="dots", shade=0)
        self.assertEqual({e.get("fill-opacity") for e in self.shapes(data)}, {"0.502"})
        self.assertIsNone(ET.fromstring(self.make(style="dots", background="none")).find(f".//{self.SVG}rect"))
        root = ET.fromstring(self.make(repeat=3, size=100))
        self.assertEqual(root.get("width"), "300")
        self.assertGreater(len(self.shapes(self.make(repeat=3))), 6 * len(self.shapes(self.make())))

    def test_hexagons_stay_regular(self):
        for cells in (2, 3, 8, 32):
            with self.subTest(cells=cells):
                shape = adapter._pattern_layout("hexagons", 1, 512, cells)[0][0][1]
                sides = [math.dist(shape[i - 1], shape[i]) for i in range(6)]
                # the height is a whole number of pixels, which is the only unevenness left
                self.assertLess(max(sides) - min(sides), 0.5)

    def test_nothing_reaches_past_the_picture(self):
        for style in self.STYLES:
            with self.subTest(style):
                height = adapter._pattern_height(style, 512, 8)
                for shape in adapter._pattern_layout(style, 1, 512, 8)[0]:
                    for copy in adapter._pattern_wrap(shape, 512, 1, height):
                        cut = adapter._pattern_clip(copy, 512, height)
                        if cut:
                            left, top, right, bottom = adapter._pattern_bounds(cut)
                            # curves wholly inside keep their generous bounds
                            self.assertTrue(left > -0.01 and top > -0.01 and right < 512.01 and bottom < height + 0.01)

    def test_a_bad_palette_says_so(self):
        self.assertEqual(self.make(colors=[])["data"]["code"], "provider.failed")


if __name__ == "__main__":
    unittest.main()
