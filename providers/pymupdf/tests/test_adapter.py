"""Provider tests for PyMuPDF redaction adapter."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import fitz

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
PDF = os.path.join(ROOT, "conformance", "fixtures", "document", "sample.pdf")


class PyMuPdfTests(unittest.TestCase):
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

    def test_redacts_matching_text_permanently(self):
        res = self.call({"method": "invoke", "params": {
            "capability": "document.pdf.redact@1",
            "settings": {"terms": "CreativeWorkshop", "box": "", "page": 0, "fill": "#000000"},
            "inputs": {"document": {"path": PDF, "format": "pdf"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        self.assertGreater(res["props"]["redactions"], 0)
        with fitz.open(res["path"]) as doc:
            text = "\n".join(p.get_text() for p in doc)
        self.assertNotIn("CreativeWorkshop", text)

    def test_box_must_intersect_the_selected_page(self):
        valid, *invalid = self.call(*({"method": "invoke", "params": {
            "capability": "document.pdf.redact@1",
            "settings": {"terms": "", "box": box, "page": page},
            "inputs": {"document": {"path": PDF}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }} for page, box in [(2, "0,0,20,20"), (3, "0,0,20,20"), (1, "20,0,10,20"),
                            (1, "3000,3000,3050,3050"), (1, "0,0,inf,10")]))
        self.assertEqual(valid["result"]["outputs"]["document"]["props"]["redactions"], 1)
        for response in invalid:
            self.assertIn("error", response)

    def test_redacts_notes_fields_bookmarks_and_metadata(self):
        source = os.path.join(self.tmp, "hidden.pdf")
        with fitz.open() as doc:
            page = doc.new_page()
            page.add_text_annot((72, 200), "SECRET note")
            field = fitz.Widget()
            field.field_type, field.field_name, field.field_value = fitz.PDF_WIDGET_TYPE_TEXT, "n", "SECRET"
            field.rect = fitz.Rect(72, 300, 350, 330)
            page.add_widget(field)
            doc.set_toc([[1, "SECRET chapter", 1]])
            doc.set_metadata({"title": "SECRET title"})
            doc.save(source)
        for settings in ({"terms": "secret"}, {"terms": "", "box": "60,180,400,340"}):
            with self.subTest(settings=settings):
                res = self.call({"method": "invoke", "params": {
                    "capability": "document.pdf.redact@1", "settings": settings,
                    "inputs": {"document": {"path": source}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
                }})[0]["result"]["outputs"]["document"]
                with fitz.open(res["path"]) as doc:
                    self.assertEqual(list(doc[0].annots()), [])
                    self.assertEqual(list(doc[0].widgets()), [])
                    if settings["terms"]:
                        self.assertEqual(doc.get_toc(), [[1, "[redacted]", 1]])
                        self.assertEqual(doc.metadata["title"], "")

    def test_redacts_link_and_bookmark_addresses(self):
        source = os.path.join(self.tmp, "links.pdf")
        area = fitz.Rect(72, 60, 150, 76)
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((72, 72), "Email me")
            for uri in ("mailto:jane.roe@example.com", "https://example.com/?q=jane%2Eroe", "https://example.com/ok"):
                page.insert_link({"kind": fitz.LINK_URI, "from": area, "uri": uri})
            page.insert_link({"kind": fitz.LINK_GOTOR, "from": area, "file": "jane.roe.pdf", "page": 0})
            doc.set_toc([[1, "Contact", 1, {"kind": fitz.LINK_URI, "uri": "mailto:jane.roe@example.com"}],
                         [1, "Start", 1]])
            doc.save(source)
        res = self.call({"method": "invoke", "params": {
            "capability": "document.pdf.redact@1", "settings": {"terms": "Jane.Roe"},
            "inputs": {"document": {"path": source}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        self.assertEqual(res["props"]["redactions"], 4)
        with fitz.open(res["path"]) as doc:
            self.assertEqual([link["uri"] for link in doc[0].get_links()], ["https://example.com/ok"])
            contact, start = doc.get_toc(simple=False)
            self.assertEqual((contact[1], contact[3].get("uri")), ("Contact", None))
            self.assertEqual(start[1:3], ["Start", 1])
            objects = "".join(doc.xref_object(x) for x in range(1, doc.xref_length()))
        self.assertNotIn("roe", objects)

    def test_refuses_terms_when_files_are_attached(self):
        embedded, pinned = os.path.join(self.tmp, "embedded.pdf"), os.path.join(self.tmp, "pinned.pdf")
        with fitz.open() as doc:
            doc.new_page()
            doc.embfile_add("notes.txt", b"SECRET")
            doc.save(embedded)
        with fitz.open() as doc:
            doc.new_page().add_file_annot((72, 72), b"SECRET", "notes.txt")
            doc.save(pinned)
        for source in (embedded, pinned):
            with self.subTest(source=os.path.basename(source)):
                by_term, by_box = self.call(*({"method": "invoke", "params": {
                    "capability": "document.pdf.redact@1", "settings": settings,
                    "inputs": {"document": {"path": source}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
                }} for settings in ({"terms": "SECRET"}, {"terms": "", "box": "300,300,350,350"})))
                self.assertIn("files attached", by_term["error"]["message"])
                self.assertIn("result", by_box)

    def test_compress_and_to_svg(self):
        comp = self.call({"method": "invoke", "params": {
            "capability": "document.pdf.compress@1",
            "settings": {"dpi": 120, "jpeg_quality": 70, "deflate": True},
            "inputs": {"document": {"path": PDF, "format": "pdf"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        self.assertTrue(os.path.isfile(comp["path"]))
        self.assertGreaterEqual(comp["props"]["pages"], 1)

        svg = self.call({"method": "invoke", "params": {
            "capability": "vector.convert.to-svg@1",
            "settings": {"page": 1, "text_as_path": True},
            "inputs": {"document": {"path": PDF, "format": "pdf"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["vector"]
        with open(svg["path"], encoding="utf-8") as f:
            self.assertIn("<svg", f.read())

    def test_fill_reads_short_hex_and_rejects_other_text(self):
        short, named = self.call(*({"method": "invoke", "params": {
            "capability": "document.pdf.redact@1",
            "settings": {"terms": "", "box": "0,0,20,20", "page": 1, "fill": fill},
            "inputs": {"document": {"path": PDF}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }} for fill in ("#fff", "white")))
        with fitz.open(short["result"]["outputs"]["document"]["path"]) as doc:
            self.assertEqual(doc[0].get_pixmap().pixel(10, 10), (255, 255, 255))
        self.assertIn("hex colour", named["error"]["message"])


if __name__ == "__main__":
    unittest.main()
