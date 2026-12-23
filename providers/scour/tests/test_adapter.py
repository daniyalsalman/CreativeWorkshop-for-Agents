import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import adapter  # noqa: E402


class TestScourAdapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.svg = os.path.join(self.tmp.name, "icon.svg")
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write(
                '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200" viewBox="0 0 200 200">'
                '<!-- editor comment -->'
                '<rect x="40" y="50" width="60" height="40" fill="#ff0000" stroke="#0000ff"/>'
                '</svg>'
            )

    def tearDown(self):
        self.tmp.cleanup()

    def test_crop_follows_transforms(self):
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg"><g transform="translate(100 50)">'
                    '<rect width="10" height="20" transform="scale(2)"/></g></svg>')
        result = adapter.invoke({
            "capability": "vector.svg.crop-to-content@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {},
            "output_dir": self.tmp.name,
        })
        self.assertEqual(result["outputs"]["vector"]["props"]["viewBox"], "100 50 20 40")

    def test_crop_ignores_defs_and_other_non_rendered_containers(self):
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200">'
                    '<defs><rect x="500" y="500" width="100" height="100"/>'
                    '<clipPath id="clip"><rect x="-50" y="-50" width="10" height="10"/></clipPath></defs>'
                    '<symbol id="s"><circle cx="900" cy="900" r="10"/></symbol>'
                    '<rect x="10" y="10" width="20" height="20"/></svg>')
        result = adapter.invoke({
            "capability": "vector.svg.crop-to-content@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {},
            "output_dir": self.tmp.name,
        })
        self.assertEqual(result["outputs"]["vector"]["props"]["viewBox"], "10 10 20 20")

    def test_crop_keeps_artwork_drawn_by_use(self):
        dot = '<defs><circle id="c" cx="100" cy="100" r="50"/></defs>'
        square = '<rect x="10" y="10" width="20" height="20"/>'
        icon = '<symbol id="s" viewBox="0 0 24 24"><rect x="2" y="2" width="20" height="20"/></symbol>'
        for body, expected in (
                (f'{dot}{square}<use href="#c"/>', "10 10 140 140"),
                (f'{dot}{square}<use xlink:href="#c" x="200" y="100"/>', "10 10 340 240"),
                (f'{icon}<use href="#s" x="10" width="240" height="240"/>', "30 20 200 200"),
                (f'{icon}<use href="#s" width="480" height="240"/>', "140 20 200 200"),
                (f'{icon}<use href="#s"/>', "66.6667 66.6667 666.667 666.667"),
                (f'<g id="g">{square}<use href="#g" x="5"/></g>', "10 10 20 20")):
            with self.subTest(body=body):
                with open(self.svg, "w", encoding="utf-8") as f:
                    f.write('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
                            f'viewBox="0 0 800 800">{body}</svg>')
                result = adapter.invoke({
                    "capability": "vector.svg.crop-to-content@1",
                    "inputs": {"vector": {"path": self.svg, "format": "svg"}},
                    "settings": {},
                    "output_dir": self.tmp.name,
                })
                self.assertEqual(result["outputs"]["vector"]["props"]["viewBox"], expected)

    def test_crop_keeps_embedded_pictures(self):
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect x="10" y="10" width="10" height="10"/>'
                    '<image x="30" y="30" width="50" height="50" href="photo.png"/></svg>')
        result = adapter.invoke({
            "capability": "vector.svg.crop-to-content@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {},
            "output_dir": self.tmp.name,
        })
        self.assertEqual(result["outputs"]["vector"]["props"]["viewBox"], "10 10 70 70")

    def test_crop_stops_at_runaway_use(self):
        levels = "".join(f'<g id="l{i}"><use href="#l{i - 1}"/><use href="#l{i - 1}"/></g>' for i in range(1, 40))
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg"><defs><rect id="l0" width="1" height="1"/>'
                    f'{levels}</defs><use href="#l39"/></svg>')
        with self.assertRaisesRegex(ValueError, "too many"):
            adapter.invoke({"capability": "vector.svg.crop-to-content@1", "settings": {}, "output_dir": self.tmp.name,
                            "inputs": {"vector": {"path": self.svg, "format": "svg"}}})

    def assertCrops(self, body, expected, root='viewBox="0 0 100 100"'):
        with self.subTest(body=body):
            with open(self.svg, "w", encoding="utf-8") as f:
                f.write(f'<svg xmlns="http://www.w3.org/2000/svg" {root}>{body}</svg>')
            vector = adapter.invoke({"capability": "vector.svg.crop-to-content@1", "settings": {}, "output_dir": self.tmp.name,
                                     "inputs": {"vector": {"path": self.svg, "format": "svg"}}})["outputs"]["vector"]
            self.assertEqual(vector["props"]["viewBox"], expected)
            with open(vector["path"], encoding="utf-8") as f:
                return f.read()

    def test_crop_keeps_the_whole_stroke(self):
        rect = '<rect x="40" y="50" width="60" height="40" {}/>'
        for body, expected in (
                ('<circle cx="50" cy="50" r="20" fill="none" stroke="#000" stroke-width="10"/>', "25 25 50 50"),
                (rect.format('stroke="#000" stroke-width="10"'), "35 45 70 50"),
                (rect.format('rx="8" stroke="#000" stroke-width="10"'), "35 45 70 50"),
                (rect.format('stroke="currentColor"'), "39.5 49.5 61 41"),
                (rect.format(""), "40 50 60 40"),
                (rect.format('stroke-width="10"'), "40 50 60 40"),
                (rect.format('stroke="none" stroke-width="10"'), "40 50 60 40"),
                (rect.format('stroke="transparent" stroke-width="10"'), "40 50 60 40"),
                (rect.format('stroke="#000" stroke-width="0"'), "40 50 60 40"),
                ('<ellipse cx="50" cy="50" rx="30" ry="10" stroke="#000" stroke-width="4"/>', "18 38 64 24")):
            self.assertCrops(body, expected)

    def test_crop_keeps_the_area_a_filter_paints_in(self):
        rect = '<rect x="40" y="40" width="20" height="20" filter="url(#f)"/>'
        for defs, body, expected in (
                # The default region reaches 10% of the box beyond it on every side.
                ('<filter id="f"><feGaussianBlur stdDeviation="3"/></filter>', rect, "38 38 24 24"),
                ('<filter id="f" x="-50%" y="-50%" width="200%" height="200%"/>', rect, "30 30 40 40"),
                ('<filter id="f" x="-0.5" y="-0.5" width="2" height="2"/>', rect, "30 30 40 40"),
                ('<filter id="f" filterUnits="userSpaceOnUse" x="10" y="20" width="60" height="50"/>', rect, "10 20 60 50"),
                ('<filter id="g" x="-50%" y="-50%" width="200%" height="200%"/><filter id="f" href="#g"/>', rect, "30 30 40 40"),
                ('<filter id="f"/>', '<g filter="url(#f)"><rect x="0" y="0" width="10" height="10"/>'
                                     '<rect x="90" y="90" width="10" height="10"/></g>', "-10 -10 120 120"),
                ('<filter id="f"/>', '<rect x="40" y="40" width="20" height="20" style="filter:url(#f)"/>', "38 38 24 24"),
                # No such filter, or none at all: the shapes alone
                ('', rect, "40 40 20 20"),
                ('<filter id="f"/>', '<rect x="40" y="40" width="20" height="20"/>', "40 40 20 20")):
            self.assertCrops(f"<defs>{defs}</defs>{body}", expected)

    def test_crop_measures_filters_in_local_coordinates(self):
        wide = '<filter id="f" x="0" y="0" width="2" height="1"><feFlood/></filter>'
        box = '<rect width="20" height="10" filter="url(#f)"/>'
        self.assertCrops(wide + '<g transform="translate(60 10) rotate(90)">' + box + '</g>', "50 10 10 40")
        self.assertCrops(wide + '<g transform="translate(80 0) scale(-2 3)">' + box + '</g>', "0 0 80 30")
        self.assertCrops(wide + '<g filter="url(#f)" transform="translate(50 0) rotate(90)">'
                         '<rect width="10" height="10" transform="translate(5) scale(2 1)"/></g>', "40 5 10 40")

    def test_crop_resolves_filter_units_before_applying_transforms(self):
        base = '<filter id="base" filterUnits="userSpaceOnUse" x="-5" y="0" width="40" height="12"/>'
        self.assertCrops(base + '<filter id="f" href="#base"/><rect x="0" y="0" width="20" height="10"'
                         ' transform="translate(30 20)" filter="url(#f)"/>', "25 20 40 12")
        rect = '<rect width="20" height="10" filter="url(#f)"/>'
        self.assertCrops('<filter id="f" filterUnits="userSpaceOnUse" x="0" y="0" width="1in" height="12pt"/>'
                         + rect, "0 0 96 16")
        self.assertCrops('<filter id="f" filterUnits="userSpaceOnUse"/>' + rect, "-10 -10 120 120")

    def test_crop_preserves_the_original_percentage_filter_region(self):
        body = ('<filter id="f" filterUnits="userSpaceOnUse" x="10%" y="20%" width="60%" height="40%"><feFlood/></filter>'
                '<rect x="40" y="40" width="20" height="20" filter="url(#f)"/>')
        result = self.assertCrops(body, "20 20 120 40", 'viewBox="0 0 200 100"')
        self.assertNotIn("%", result)
        self.assertEqual(adapter._crop_svg(result, 0)[1], "20 20 120 40")

    def test_crop_measures_each_filtered_use_separately(self):
        defs = '<defs><filter id="f"/><rect id="r" width="20" height="10"/></defs>'
        self.assertCrops(defs + '<use x="20" y="10" href="#r" filter="url(#f)"/>', "18 9 24 12")
        self.assertCrops(defs + '<g filter="url(#f)"><use x="20" y="10" href="#r"/></g>', "18 9 24 12")
        self.assertCrops(defs.replace('id="r"', 'id="r" filter="url(#f)"') +
                         '<use x="10" href="#r"/><use x="70" href="#r"/>', "8 -1 84 12")
        self.assertCrops('<defs><filter id="f"/><symbol id="s" viewBox="0 0 20 10" filter="url(#f)">'
                         '<rect width="20" height="10"/></symbol></defs>'
                         '<use href="#s" x="50" y="20" width="40" height="20"/>', "46 18 48 24")

    def test_crop_reads_css_filters_without_inheriting_them(self):
        defs = '<defs><filter id="Glow"/></defs><style>.fx { filter: url("#Glow") }</style>'
        self.assertCrops(defs + '<rect width="20" height="10" class="fx"/>', "-2 -1 24 12")
        self.assertCrops(defs + '<rect width="20" height="10" class="fx" style="filter:none"/>', "0 0 20 10")
        self.assertCrops(defs + '<g class="fx"><rect width="20" height="10" transform="rotate(90)"/></g>', "-11 -2 12 24")
        self.assertCrops('<filter id="f" href="#g"/><filter id="g" href="#f"/>'
                         '<rect width="20" height="10" filter="url(#f)"/>', "-2 -1 24 12")

    def test_crop_fits_stroke_and_filter_independently(self):
        self.assertCrops('<filter id="f"><feGaussianBlur stdDeviation="1.5"/></filter>'
                         '<rect x="40" y="40" width="60" height="40" filter="url(#f)"'
                         ' fill="blue" stroke="red" stroke-width="20"/>', "30 30 80 60")

    def test_crop_finds_the_stroke_where_it_is_set(self):
        rect = '<rect class="a b" id="r" x="40" y="50" width="60" height="40" {}/>'
        group = '<g stroke="#000" stroke-width="10">{}</g>'
        plain, by4, by10 = "40 50 60 40", "38 48 64 44", "35 45 70 50"
        for body, expected in (
                (rect.format('style="stroke: #000; stroke-width: 10px"'), by10),
                (group.format("<g>" + rect.format("") + "</g>"), by10),
                (group.format(rect.format('stroke-width="4"')), by4),
                (group.format(rect.format('stroke="none"')), plain),
                (group.format(rect.format('stroke-width="inherit"')), by10),
                ('<style>rect{stroke:#000}.b{stroke-width:10}</style>' + rect.format(""), by10),
                ('<style>/* .a{stroke-width:2} */ .x, #r { STROKE: #000; stroke-width: 10 }</style>' + rect.format(""), by10),
                ('<style>&lt;!-- rect{stroke:#000;stroke-width:10} --></style>' + rect.format(""), by10),
                # A comment that is never closed runs to the end.
                ('<style>rect{stroke:#000;stroke-width:4}/* x, rect{stroke-width:10}</style>' + rect.format(""), by4),
                ('<style>g > rect.a{stroke:#000}svg .b{stroke-width:10}</style><g>' + rect.format("") + "</g>", by10),
                ('<style>g rect{stroke:#000}</style>' + rect.format(""), plain),
                ('<style>.a{stroke:#000;stroke-width:10}</style>' + rect.format('stroke-width="2"'), by10),
                ('<style>.a{stroke:#000;stroke-width:2}</style>' + rect.format('style="stroke-width:10"'), by10),
                ('<style>.a{stroke:#000;stroke-width:10!important}</style>' + rect.format('style="stroke-width:2"'), by10),
                ('<style>#r{stroke:#000;stroke-width:10}.a{stroke-width:2}rect{stroke-width:4}</style>' + rect.format(""), by10),
                ('<style>.a{stroke:#000;stroke-width:2}.b{stroke-width:10}</style>' + rect.format(""), by10),
                ('<style>.a{stroke:none}</style>' + rect.format('stroke="#000"'), plain),
                # Whether a media query applies depends on the viewer, so the crop fits both.
                ('<style>.a{stroke:#000;stroke-width:10}@media print{.a{stroke:none}}</style>' + rect.format(""), by10),
                ('<style>.a{stroke:#000}@media (min-width:9px){.a{stroke-width:10}}</style>' + rect.format(""), by10)):
            self.assertCrops(body, expected)
        self.assertCrops(rect.format(""), by10, 'stroke="#000" stroke-width="10"')

    def test_crop_reads_stroke_width_units(self):
        rect = '<rect x="40" y="50" width="60" height="40" stroke="#000" {}/>'
        for width, expected in (
                ("7.5pt", "35 45 70 50"), ("10PX", "35 45 70 50"), ("1e1", "35 45 70 50"), ("2.5mm", "35.2756 45.2756 69.4488 49.4488"),
                ("wide", "39.5 49.5 61 41"), ("", "39.5 49.5 61 41"), ("-4", "39.5 49.5 61 41"), ("4 px 3", "39.5 49.5 61 41")):
            self.assertCrops(rect.format(f'stroke-width="{width}"'), expected)
        self.assertCrops('<g font-size="20">' + rect.format('font-size="50%" stroke-width="1em"') + "</g>", "35 45 70 50")

    def test_crop_keeps_a_percentage_stroke_as_thick_as_it_was(self):
        rect = '<rect x="40" y="50" width="60" height="40" stroke="#000" {}/>'
        for body in (rect.format('stroke-width="10%"'), rect.format('style="fill:red; stroke-width:10%;"'),
                     "<style>rect{stroke-width:10%}</style>" + rect.format("")):
            self.assertIn('stroke-width:10"', self.assertCrops(body, "35 45 70 50"))

    def test_crop_scales_the_stroke_with_the_shape(self):
        rect = '<g transform="{}"><rect x="10" y="10" width="20" height="10" stroke="#000" stroke-width="2" {}/></g>'
        for body, expected in (
                (rect.format("scale(2 3)", ""), "18 27 44 36"),
                (f'<g transform="scale(2)">{rect.format("translate(5) scale(2)", "")}</g>', "46 36 88 48"),
                ('<rect x="-10" y="-10" width="20" height="20" stroke="#000" stroke-width="4" '
                 'transform="translate(50 50) rotate(45)"/>', "33.0294 33.0294 33.9411 33.9411"),
                ('<circle r="10" stroke="#000" stroke-width="4" transform="translate(50 50) rotate(45)"/>', "38 38 24 24"),
                ('<path d="M-10 0a10 10 0 0 0 20 0a10 10 0 0 0-20 0z" stroke="#000" stroke-width="4" '
                 'transform="translate(50 50) rotate(45)"/>', "38 38 24 24"),
                ('<circle r="10" stroke="#000" stroke-width="4" transform="translate(50 50) scale(1 2) rotate(45)"/>', "38 26 24 48"),
                # Some viewers scale a non-scaling stroke all the same, so the crop fits both.
                (rect.format("scale(2)", 'vector-effect="non-scaling-stroke"'), "18 18 44 24"),
                (rect.format("scale(.5)", 'style="vector-effect:non-scaling-stroke"'), "4 4 12 7")):
            self.assertCrops(body, expected)

    def test_crop_passes_the_stroke_through_use(self):
        dot = '<circle id="c" cx="50" cy="50" r="20"/>'
        icon = '<symbol id="s" viewBox="0 0 24 24" stroke-width="2"><rect x="2" y="2" width="20" height="20"/></symbol>'
        for body, expected in (
                (f'<defs>{dot}</defs><use href="#c" stroke="#000" stroke-width="10"/>', "25 25 50 50"),
                (f'<defs><g stroke="#000" stroke-width="10">{dot}</g></defs><use href="#c"/>', "30 30 40 40"),
                (f'<style>defs circle{{stroke:#000}}</style><defs>{dot}</defs><use href="#c" stroke-width="10"/>', "25 25 50 50"),
                (f'{icon}<use href="#s" stroke="#000" width="48" height="48"/>', "2 2 44 44")):
            self.assertCrops(body, expected)

    def test_crop_follows_joins_and_caps(self):
        right, sharp = 'd="M10 10L50 50L90 10"', 'd="M30 10L50 90L70 10"'
        line, dot = 'd="M20 50H80"', 'd="M50 50h0"'
        square = '<rect x="20" y="20" width="60" height="60" stroke="#000" stroke-width="10" stroke-linejoin="{}"/>'
        for attrs, expected in (
                (right, "6.46447 6.46447 87.0711 50.6066"),
                (f'{right} stroke-linejoin="bevel"', "6.46447 6.46447 87.0711 47.0711"),
                (f'{right} stroke-linejoin="round"', "6.46447 6.46447 87.0711 48.5355"),
                (f'{right} stroke-miterlimit="1"', "6.46447 6.46447 87.0711 47.0711"),
                (f'{right} stroke-miterlimit="0"', "6.46447 6.46447 87.0711 50.6066"),
                (sharp, "25.1493 8.78732 49.7014 82.4254"),
                (f'{sharp} stroke-miterlimit="10"', "25.1493 8.78732 49.7014 101.828"),
                (f'{sharp} stroke-linejoin="miter-clip"', "25.1493 8.78732 49.7014 101.213"),
                (line, "20 45 60 10"),
                (f'{line} stroke-linecap="square"', "15 45 70 10"),
                (f'{line} stroke-linecap="round"', "15 45 70 10"),
                ('d="M20 20L80 80" stroke-linecap="round"', "15 15 70 70"),
                ('d="M20 20L80 80" stroke-linecap="square"', "12.9289 12.9289 74.1421 74.1421"),
                (f'{dot} stroke-linecap="round"', "45 45 10 10"),
                (f'{dot} stroke-linecap="square"', "45 45 10 10"),
                ('d="M50 20 20 80H80z"', "11.9098 8.81966 76.1803 76.1803")):
            self.assertCrops(f'<path {attrs} fill="none" stroke="#000" stroke-width="10"/>', expected)
        for join in ("miter", "round", "bevel"):
            self.assertCrops(square.format(join), "15 15 70 70")
        self.assertCrops('<polygon points="50,20 20,80 80,80" stroke="#000" stroke-width="10"/>', "11.9098 8.81966 76.1803 76.1803")
        self.assertCrops('<line x1="20" y1="50" x2="80" y2="50" stroke="#000" stroke-width="10"/>', "20 45 60 10")
        self.assertCrops('<rect width="80" height="80"/><path d="M20 20H60V77" fill="none" stroke="#000" stroke-width="10" '
                         'stroke-linecap="square"/>', "0 0 80 82")

    def test_crop_follows_stroked_curves(self):
        for d, expected in (
                ("M10 50C10 20 90 20 90 50", "5 22.5 90 27.5"),
                ("M10 50Q50 10 90 50", "6.46447 25 87.0711 28.5355"),
                ("M10 50Q20 30 30 50T50 50", "5.52786 35 48.9443 30"),
                ("M10 50C10 40 30 40 30 50S50 60 50 50", "5 37.5 50 25"),
                ("M50 50L50 50L80 50", "50 45 30 10"),
                ("M10 50Q10 20 30 50zT50 50", "5 30 45 25"),  # nothing to mirror after a z, so the last piece is straight
                ("M50 50l-5.7 25.7-16.7 7.8 18.5 29.4 3.9-62.9z", "20.3506 48.9174 34.6398 79.7759")):  # no spike where the sums miss the start by 1e-15
            self.assertCrops(f'<path d="{d}" fill="none" stroke="#000" stroke-width="10"/>', expected)

    def test_crop_keeps_thick_strokes_on_tight_curves(self):
        # Inside a bend tighter than the line, the edge swings out past both ends and every turning point, here to x = 35.987.
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg"><path d="M10 10C30 30 30 30 31 30" fill="none" stroke="#000" '
                    'stroke-width="20"/></svg>')
        result = adapter.invoke({
            "capability": "vector.svg.crop-to-content@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {},
            "output_dir": self.tmp.name,
        })
        x, y, width, height = map(float, result["outputs"]["vector"]["props"]["viewBox"].split())
        self.assertAlmostEqual(x, 2.92893, 4)
        for edge, painted in ((x + width, 35.98669), (y + height, 40)):
            self.assertGreaterEqual(edge, painted)
            self.assertLess(edge, painted + 0.5)

    def test_crop_fits_every_dash(self):
        for attrs, expected in (
                ('d="M20 50H80"', "20 45 60 10"),
                ('d="M20 50H80" stroke-linecap="square"', "15 45 70 10"),
                ('d="M20 50H80" stroke-linecap="round"', "15 45 70 10"),
                # A round cap can end at the corner and reach further than the flat join.
                ('d="M10 10L50 50L90 10" stroke-linejoin="bevel" stroke-linecap="round"', "5 5 90 50")):
            self.assertCrops(f'<path {attrs} stroke-dasharray="5 8" fill="none" stroke="#000" stroke-width="10"/>', expected)

    def test_colors_in_a_style_block(self):
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg"><style>.a{fill:#f00}'
                    '.b{fill:none; stroke: #FF0000 !important;stroke-width:2}.c{fill:#00f}</style>'
                    '<path class="a" d="M0 0h9v9z"/><path class="b" d="M0 0h9v9z"/><path class="c" d="M0 0h9v9z"/></svg>')
        for source, replaced, expected in (
            ("#ff0000", 2, ".a{fill:#00aa88}.b{fill:none; stroke: #00aa88 !important;stroke-width:2}.c{fill:#00f}"),
            ("", 3, ".a{fill:#00aa88}.b{fill:none; stroke: #00aa88 !important;stroke-width:2}.c{fill:#00aa88}"),
        ):
            with self.subTest(source=source):
                out = adapter.invoke({
                    "capability": "vector.svg.recolor@1",
                    "inputs": {"vector": {"path": self.svg, "format": "svg"}},
                    "settings": {"from_color": source, "to_color": "#00aa88"},
                    "output_dir": self.tmp.name,
                })["outputs"]["vector"]
                self.assertEqual(out["props"]["replaced"], replaced)
                with open(out["path"], encoding="utf-8") as f:
                    self.assertIn(f"<style>{expected}</style>", f.read())
        with open(self.svg, encoding="utf-8") as f:
            self.assertEqual(adapter._properties(f.read())["colors"], 2)

    def recolor(self, body, settings):
        src = os.path.join(self.tmp.name, "spelled.svg")
        with open(src, "w", encoding="utf-8") as f:
            f.write(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9">{body}</svg>')
        vector = adapter.invoke({"capability": "vector.svg.recolor@1", "inputs": {"vector": {"path": src}},
                                 "settings": settings, "output_dir": self.tmp.name})["outputs"]["vector"]
        with open(vector["path"], encoding="utf-8") as f:
            return vector["props"]["replaced"], f.read()

    def test_recolor_matches_every_spelling_of_a_colour(self):
        spellings = ("#f00", "#F00F", "#ff0000", "#FF0000ff", "red", "Red", "rgb(255,0,0)", "rgb( 255 , 0 , 0 )",
                     "rgb(255 0 0)", "rgb(100%, 0%, 0%)", "rgba(255, 0, 0, 1)", "rgb(255 0 0 / 100%)")
        for wanted in spellings:
            for written in spellings:
                with self.subTest(wanted=wanted, written=written):
                    body = f'<style>.a{{fill:{written}}}</style><path fill="{written}" style="stroke: {written}"/>'
                    count, svg = self.recolor(body, {"from_color": wanted, "to_color": "#0000ff"})
                    self.assertEqual((count, svg.count("#0000ff")), (3, 3))

    def test_recolor_leaves_other_colours_as_written(self):
        others = ("none", "currentColor", "inherit", "url(#red)", "rgba(255, 0, 0, 0.5)", "#ff000080", "#f008",
                  "rgb(255/0/0)", "rgb(255,,0,0)", "rgb(255, 0 0)", "rgba(255, 0, 0, NaN)",
                  "rgb(255 0 0 1)", "rgb(255 0 0 / 1 /)", "rgb(254, 0, 0)", "darkred", "rgb(var(--r))", "rgb()", "rgb(255, 0)", "rgb(a, b, c)", "#ff00", "#ff00000")
        for other in others:
            with self.subTest(other=other):
                count, svg = self.recolor(f'<path fill="{other}"/>', {"from_color": "#ff0000", "to_color": "#0000ff"})
                self.assertEqual(count, 0)
                self.assertIn(f'fill="{other}"', svg)

    def test_optimize_recolor_crop(self):
        out_dir = os.path.join(self.tmp.name, "out")
        os.makedirs(out_dir)

        r1 = adapter.invoke({
            "capability": "vector.svg.optimize@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {"precision": 3, "strip_comments": True},
            "output_dir": out_dir,
        })
        with open(r1["outputs"]["vector"]["path"], encoding="utf-8") as f:
            opt = f.read()
        self.assertNotIn("editor comment", opt)

        r2 = adapter.invoke({
            "capability": "vector.svg.recolor@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {"from_color": "#ff0000", "to_color": "#00aa88"},
            "output_dir": out_dir,
        })
        with open(r2["outputs"]["vector"]["path"], encoding="utf-8") as f:
            rec = f.read()
        self.assertIn("#00aa88", rec)

        r3 = adapter.invoke({
            "capability": "vector.svg.crop-to-content@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {"padding": 5},
            "output_dir": out_dir,
        })
        self.assertEqual(r3["outputs"]["vector"]["props"]["viewBox"], "34.5 44.5 71 51")

    def test_declared_encoding_is_honoured(self):
        body = ('<svg xmlns="http://www.w3.org/2000/svg"><title>Caf\u00e9\\new</title>'
                '<rect width="5" height="5"/></svg>')
        for name, codec in (
            ("ISO-8859-1", "latin-1"), ("windows-1252", "cp1252"),
            ("UTF-16", "utf-16"), ("UTF-16LE", "utf-16-le"), ("UTF-16BE", "utf-16-be"),
            # The byte order mark wins over an incorrect declaration.
            ("ISO-8859-1", "utf-8-sig"), ("ISO-8859-1", "utf-16"),
            # Python transforms are not XML character encodings.
            ("unicode_escape", "utf-8"), ("base64", "utf-8"),
        ):
            gap = " " * 220 if codec == "cp1252" else " "
            data = f'<?xml version="1.0"{gap}encoding="{name}"?>{body}'.encode(codec)
            with open(self.svg, "wb") as f:
                f.write(data)
            for op in ("optimize", "recolor", "crop-to-content"):
                with self.subTest(name=name, codec=codec, op=op):
                    result = adapter.invoke({
                        "capability": f"vector.svg.{op}@1",
                        "inputs": {"vector": {"path": self.svg, "format": "svg"}},
                        "settings": {},
                        "output_dir": self.tmp.name,
                    })["outputs"]["vector"]
                    with open(result["path"], encoding="utf-8") as f:
                        out = f.read()
                    self.assertIn("Caf\u00e9\\new", out)
                    self.assertNotIn(name, out)
                    if op == "optimize":
                        self.assertEqual(result["props"]["bytes_in"], len(data))

    def test_crop_covers_the_whole_arc(self):
        with open(self.svg, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg"><path d="M10 50a40 40 0 1080 0a40 40 0 10-80 0z"/></svg>')
        result = adapter.invoke({
            "capability": "vector.svg.crop-to-content@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {},
            "output_dir": self.tmp.name,
        })
        self.assertEqual(result["outputs"]["vector"]["props"]["viewBox"], "10 10 80 80")

    def test_properties(self):
        result = adapter.invoke({
            "capability": "vector.analyze.properties@1",
            "inputs": {"vector": {"path": self.svg, "format": "svg"}},
            "settings": {},
            "output_dir": self.tmp.name,
        })
        props = result["outputs"]["properties"]["props"]
        self.assertEqual((props["width"], props["elements"], props["colors"]), ("200", 2, 2))


if __name__ == "__main__":
    unittest.main()
