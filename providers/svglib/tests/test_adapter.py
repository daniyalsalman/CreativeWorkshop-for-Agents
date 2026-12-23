"""Provider tests for svglib adapter."""
from io import BytesIO
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from reportlab.pdfgen import textobject

from svglib.svglib import svg2rlg

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
SVG = os.path.join(ROOT, "conformance", "fixtures", "vector", "mark.svg")

ORIGINAL_FORMAT = textobject.PDFTextObject._formatText
sys.path.insert(0, os.path.dirname(ADAPTER))
import adapter  # noqa: E402


class SvglibTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True,
                             text=True, encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def test_converts_svg_to_pdf(self):
        doc = self.call({"method": "invoke", "params": {
            "capability": "vector.convert.pdf@1", "settings": {},
            "inputs": {"vector": {"path": SVG, "format": "svg"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        with open(doc["path"], "rb") as f:
            self.assertTrue(f.read(5).startswith(b"%PDF-"))
        self.assertGreater(doc["props"]["bytes"], 100)

    def convert_text(self, svg):
        path = os.path.join(self.tmp, "in.svg")
        with open(path, "w", encoding="utf-8") as f:
            f.write(svg)
        return self.call({"method": "invoke", "params": {
            "capability": "vector.convert.pdf@1", "settings": {},
            "inputs": {"vector": {"path": path, "format": "svg"}}, "output_dir": self.tmp,
        }})[0]

    def test_import_does_not_change_reportlab(self):
        self.assertIs(textobject.PDFTextObject._formatText, ORIGINAL_FORMAT)

    def test_rejected_glyphs_do_not_leak_into_the_next_file(self):
        src = os.path.join(self.tmp, "text.svg")
        out = os.path.join(self.tmp, "vector.pdf")
        template = '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="50"><text x="5" y="30">%s</text></svg>'
        with open(out, "wb") as f:
            f.write(b"previous PDF")
        with open(src, "w", encoding="utf-8") as f:
            f.write(template % "price \u20b9")
        with self.assertRaisesRegex(ValueError, "cannot draw"):
            adapter.convert_pdf(src, {}, self.tmp)
        with open(out, "rb") as f:
            self.assertEqual(f.read(32), b"previous PDF")
        self.assertIs(textobject.PDFTextObject._formatText, ORIGINAL_FORMAT)
        with open(src, "w", encoding="utf-8") as f:
            f.write(template % "price 25")
        adapter.convert_pdf(src, {}, self.tmp)
        with open(out, "rb") as f:
            self.assertTrue(f.read(5).startswith(b"%PDF-"))
        self.assertIs(textobject.PDFTextObject._formatText, ORIGINAL_FORMAT)

    def test_characters_the_font_lacks_are_refused(self):
        svg = '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="50"><text x="5" y="30">%s</text></svg>'
        self.assertIn("cannot draw these characters: '\u0141\u20b9'", self.convert_text(svg % "\u20b9 \u0141")["error"]["message"])
        self.assertIn("result", self.convert_text(svg % "Caf\u00e9 \u20ac9 \u2013 \u25a0 a\u202fb\u200b"))

    def test_sizes_unsized_svg_to_its_content(self):
        rect = '<rect x="10" y="10" width="200" height="100"/>'
        for attrs, size in (("", (210, 110)), ('width="200"', (150, 82.5)), ('height="100"', (157.5, 75))):
            doc = self.convert_text(f'<svg xmlns="http://www.w3.org/2000/svg" {attrs}>{rect}</svg>')
            props = doc["result"]["outputs"]["document"]["props"]
            self.assertEqual((props["width"], props["height"]), size, attrs)

    def test_keeps_negative_coordinates_on_the_page(self):
        # Check the artwork's position too. A correctly sized page can still be blank.
        for attrs, shape, size, bounds in (
            ("", '<circle r="25"/>', (50, 50), (0, 0, 50, 50)),
            ("", '<rect width="20" height="40" transform="rotate(90)"/>', (40, 20), (0, 0, 40, 20)),
            ('width="120"', '<rect x="20" y="-30" width="60" height="80"/>', (90, 60), (15, 0, 60, 60)),
            ('height="200"', '<rect x="-20" y="30" width="60" height="80"/>', (45, 150), (0, 67.5, 45, 127.5)),
        ):
            with self.subTest(attrs=attrs, shape=shape):
                svg = f'<svg xmlns="http://www.w3.org/2000/svg" {attrs}>{shape}</svg>'
                drawing = svg2rlg(BytesIO(svg.encode()))
                adapter._size_to_content(drawing)
                self.assertEqual((round(drawing.width, 2), round(drawing.height, 2)), size)
                self.assertEqual(tuple(round(n, 2) for n in drawing.getBounds()), bounds)

    def test_includes_stroke_width_before_scaling(self):
        svg = ('<svg xmlns="http://www.w3.org/2000/svg"><g transform="scale(2)">'
               '<line x1="50" stroke="black" stroke-linecap="round" stroke-width="4"/></g></svg>')
        doc = self.convert_text(svg)["result"]["outputs"]["document"]
        self.assertEqual((doc["props"]["width"], doc["props"]["height"]), (108, 8))

    def test_rejects_unsized_svg_with_nothing_to_size_from(self):
        response = self.convert_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        self.assertIn("no size", response["error"]["message"])

    def test_sizes_percentage_svg_from_its_viewbox(self):
        path = os.path.join(self.tmp, "in.svg")
        with open(path, "w", encoding="utf-8") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg" width="100%" height="100%" viewBox="0 0 400 200">'
                    '<rect width="400" height="200"/></svg>')
        props = self.call({"method": "invoke", "params": {
            "capability": "vector.convert.pdf@1", "settings": {},
            "inputs": {"vector": {"path": path, "format": "svg"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]["props"]
        self.assertEqual((props["width"], props["height"]), (300, 150))


if __name__ == "__main__":
    unittest.main()
