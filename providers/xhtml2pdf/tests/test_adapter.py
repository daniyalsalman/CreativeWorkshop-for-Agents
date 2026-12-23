"""Provider tests for xhtml2pdf adapter."""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from reportlab.pdfgen import textobject

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
FONT = os.path.join(ROOT, "conformance", "fixtures", "font", "sample.ttf")
HTML = os.path.join(ROOT, "conformance", "fixtures", "document", "sample.html")


ORIGINAL_FORMAT = textobject.PDFTextObject._formatText
sys.path.insert(0, os.path.dirname(ADAPTER))
import adapter  # noqa: E402


class Xhtml2PdfTests(unittest.TestCase):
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

    def test_converts_html_to_pdf(self):
        doc = self.call({"method": "invoke", "params": {
            "capability": "document.convert.html-to-pdf@1", "settings": {"encoding": "utf-8"},
            "inputs": {"document": {"path": HTML, "format": "html"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        with open(doc["path"], "rb") as f:
            self.assertTrue(f.read(5).startswith(b"%PDF-"))
        self.assertGreater(doc["props"]["bytes"], 500)

    def convert(self, html):
        path = os.path.join(self.tmp, "page.html")
        with open(path, "w", encoding="utf-8") as f:
            f.write(html)
        return self.call({"method": "invoke", "params": {
            "capability": "document.convert.html-to-pdf@1", "settings": {},
            "inputs": {"document": {"path": path, "format": "html"}}, "output_dir": self.tmp,
        }})[0]

    def test_renderer_exception_restores_the_original_canvas(self):
        original = adapter.xhtml2pdf_reportlab.MarkedCanvas
        with patch.object(adapter.pisa, "CreatePDF", side_effect=RuntimeError("render failed")):
            with self.assertRaisesRegex(RuntimeError, "render failed"):
                adapter.html_to_pdf(HTML, {}, self.tmp)
        self.assertIs(adapter.xhtml2pdf_reportlab.MarkedCanvas, original)
        self.assertFalse(os.listdir(self.tmp))

    def test_import_does_not_change_reportlab(self):
        self.assertIs(textobject.PDFTextObject._formatText, ORIGINAL_FORMAT)

    def test_rejected_glyphs_do_not_leak_into_the_next_file(self):
        src = os.path.join(self.tmp, "text.html")
        out = os.path.join(self.tmp, "document.pdf")
        template = '<p>%s</p>'
        with open(out, "wb") as f:
            f.write(b"previous PDF")
        with open(src, "w", encoding="utf-8") as f:
            f.write(template % "price \u20b9")
        with self.assertRaisesRegex(ValueError, "cannot draw"):
            adapter.html_to_pdf(src, {}, self.tmp)
        with open(out, "rb") as f:
            self.assertEqual(f.read(32), b"previous PDF")
        self.assertIs(textobject.PDFTextObject._formatText, ORIGINAL_FORMAT)
        with open(src, "w", encoding="utf-8") as f:
            f.write(template % "price 25")
        adapter.html_to_pdf(src, {}, self.tmp)
        with open(out, "rb") as f:
            self.assertTrue(f.read(5).startswith(b"%PDF-"))
        self.assertIs(textobject.PDFTextObject._formatText, ORIGINAL_FORMAT)

    def test_characters_the_font_lacks_are_refused(self):
        res = self.convert("<h1>\u20b9500</h1><p>Caf\u00e9 \u0141</p>")
        self.assertIn("cannot draw these characters: '\u0141\u20b9'", res["error"]["message"])
        self.assertIn("result", self.convert("<ul><li>Caf\u00e9 \u00a35 \u20ac9 \u2013 \u201cok\u201d\u2026 \u25a0 a\u202fb\u200b \u2764\ufe0f</li></ul>"))

    def test_embedded_font_is_used(self):
        with open(FONT, "rb") as f:
            font = base64.b64encode(f.read()).decode()
        style = "<style>@font-face{font-family:Own;src:url(data:font/ttf;base64,%s)} p{font-family:Own}</style>" % font
        self.assertIn("result", self.convert(style + "<p>Creative</p>"))
        res = self.convert(style + "<p>Caf\u00e9</p>")
        self.assertIn("cannot draw these characters: '\u00e9'", res["error"]["message"])

    def test_names_an_unknown_encoding(self):
        error = self.call({"method": "invoke", "params": {
            "capability": "document.convert.html-to-pdf@1", "settings": {"encoding": "utf8x"},
            "inputs": {"document": {"path": HTML, "format": "html"}}, "output_dir": self.tmp,
        }})[0]["error"]["data"]
        self.assertEqual(error["code"], "provider.failed")
        self.assertIn("unknown encoding 'utf8x'", error["message"])


if __name__ == "__main__":
    unittest.main()
