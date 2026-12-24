"""Provider tests for xhtml2pdf adapter."""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from pypdf import PdfReader
from reportlab.pdfgen import textobject
from xhtml2pdf import reportlab_paragraph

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

    def test_content_that_would_be_missing_stops_the_conversion(self):
        pages = {
            "photo.png": "<img src='photo.png'>",
            "https://example.com/a.png": "<table><tr><td><img src='https://example.com/a.png'></td></tr></table>",
            "back.png": "<p style='background-image:url(back.png)'>text</p>",
            "dot.png": "<ul style='list-style-image:url(dot.png)'><li>text</li></ul>",
            "print.css": "<link rel='stylesheet' href='print.css'><p>text</p>",
            "theme.css": "<style>@import url('theme.css');</style><p>text</p>",
            "an image on the page cannot be read": "<img src='data:image/png;base64,AAAA'>",
            "inner.png": "<svg width='20' height='20'><image href='inner.png' width='20' height='20'/></svg>",
            "<use> icons.svg#a": "<svg width='20' height='20'><use href='icons.svg#a'/></svg>",
            "<foreignObject>": "<svg width='20' height='20'><foreignObject><p>text</p></foreignObject></svg>",
            "<object>": "<object data='chart.svg'></object>",
        }
        for name, html in pages.items():
            with self.subTest(name=name):
                src = os.path.join(self.tmp, "page.html")
                with open(src, "w", encoding="utf-8") as f:
                    f.write(html)
                with patch.object(adapter.files.NetworkFileUri, "get_data", return_value=None), \
                        self.assertRaisesRegex(adapter.MissingResource, re.escape(name)):
                    adapter.html_to_pdf(src, {}, self.tmp)
                self.assertEqual(os.listdir(self.tmp), ["page.html"])
        self.assertIn("data: URLs", self.convert(pages["photo.png"])["error"]["data"]["fix"])
        self.assertFalse(hasattr(adapter.parser, "pisaTagSVG"))

    def test_embedded_images_and_unused_links_convert(self):
        svg = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='9' height='9'%3E%3Crect width='9' height='9'/%3E%3C/svg%3E"
        with open(os.path.join(ROOT, "conformance", "fixtures", "image", "landscape.png"), "rb") as f:
            png = "data:image/png;base64," + base64.b64encode(f.read()).decode()
        page = f"""<link rel="icon" href="favicon.ico"><link rel="stylesheet" media="screen" href="screen.css">
            <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter">
            <style>@font-face{{font-family:Own;src:url(own.woff2)}} p{{font-family:Own,Helvetica}} .unused{{background-image:url(unused.png)}}</style>
            <p>text <a href="next.html">next</a></p><img src="{png}" width="40"><img src="{png.replace('data:', 'DATA:', 1)}" width="40">
            <img src="{svg}"><div style="display:none"><img src="hidden.png"><svg></svg></div><svg width="0" height="0"></svg>"""
        self.assertNotIn("error", self.convert(page))

    def test_inline_drawings_are_drawn_at_their_own_size(self):
        page = """<style>.bar{fill:#ff0000}</style><p style="color:#0000ff">a
            <svg width="80" height="40"><rect class="bar" width="20" height="40"/><text x="30" y="20">Q1</text></svg>
            <svg width="20" height="20"><path fill="currentColor" d="M0 0h20v20H0z"/></svg>
            <svg width="20" height="20"><use href="#dot"/></svg> <svg width="20" height="20"></svg></p>
            <svg style="display:none"><symbol id="dot"><title>Hidden</title><rect width="20" height="20" fill="#00ff00"/></symbol></svg>"""
        src = os.path.join(self.tmp, "page.html")
        with open(src, "w", encoding="utf-8") as f:
            f.write(page)
        sizes = []
        draw = reportlab_paragraph._paintInlineImage
        with patch.object(reportlab_paragraph, "_paintInlineImage",
                          side_effect=lambda *args: (sizes.append(tuple(map(round, args[3][2:]))), draw(*args))):
            reader = PdfReader(adapter.html_to_pdf(src, {}, self.tmp)["document"]["path"])
        self.assertEqual(sizes, [(60, 30), (15, 15), (15, 15), (15, 15)])     # points, 3/4 of a pixel
        content = reader.pages[0].get_contents().get_data()
        for colour in (b"1 0 0 rg", b"0 0 1 rg", b"0 1 0 rg"):
            self.assertIn(colour, content)
        text = reader.pages[0].extract_text()
        self.assertEqual(text.count("Q1"), 1)
        self.assertNotIn("Hidden", text)

    def test_colour_keywords_in_visible_text_are_preserved(self):
        src = os.path.join(self.tmp, "page.html")
        with open(src, "w", encoding="utf-8") as f:
            f.write('<svg width="300" height="40"><text x="5" y="24" fill="currentColor">currentColor Test</text></svg>')
        reader = PdfReader(adapter.html_to_pdf(src, {}, self.tmp)["document"]["path"])
        self.assertIn("currentColor Test", reader.pages[0].extract_text())

    def test_remote_images_are_not_fetched(self):
        src = os.path.join(self.tmp, "page.html")
        for tag in ('<img src="https://example.com/a.png">',
                    '<svg width="20" height="20"><image href="https://example.com/a.png"/></svg>'):
            with open(src, "w", encoding="utf-8") as f:
                f.write(tag)
            with patch("socket.getaddrinfo") as resolve, self.assertRaisesRegex(adapter.MissingResource, "example.com"):
                adapter.html_to_pdf(src, {}, self.tmp)
            resolve.assert_not_called()
        self.assertIs(adapter.context.getFile, adapter.files.getFile)

    def test_names_an_unknown_encoding(self):
        error = self.call({"method": "invoke", "params": {
            "capability": "document.convert.html-to-pdf@1", "settings": {"encoding": "utf8x"},
            "inputs": {"document": {"path": HTML, "format": "html"}}, "output_dir": self.tmp,
        }})[0]["error"]["data"]
        self.assertEqual(error["code"], "provider.failed")
        self.assertIn("unknown encoding 'utf8x'", error["message"])


if __name__ == "__main__":
    unittest.main()
