"""Provider tests for pdf2docx adapter."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

import docx
import fitz
from pdf2docx.page.Page import Page

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
PDF = os.path.join(ROOT, "conformance", "fixtures", "document", "sample.pdf")
sys.path.insert(0, os.path.dirname(ADAPTER))
import adapter  # noqa: E402

LINES = ["Quarterly report", "First line of the report", "Second line of the report", "The last line"]


class Pdf2DocxTests(unittest.TestCase):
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

    def test_converts_pdf_to_valid_docx(self):
        doc = self.call({"method": "invoke", "params": {
            "capability": "document.convert.pdf-to-docx@1", "settings": {"start_page": 0, "end_page": 0},
            "inputs": {"document": {"path": PDF, "format": "pdf"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        self.assertEqual(doc["format"], "docx")
        self.assertTrue(zipfile.is_zipfile(doc["path"]))
        with zipfile.ZipFile(doc["path"]) as zf:
            self.assertIn("word/document.xml", zf.namelist())

    def test_names_the_settings_when_no_page_is_selected(self):
        response = self.call({"method": "invoke", "params": {
            "capability": "document.convert.pdf-to-docx@1", "settings": {"start_page": 99},
            "inputs": {"document": {"path": PDF, "format": "pdf"}}, "output_dir": self.tmp,
        }})[0]
        self.assertIn("start_page 99", response["error"]["message"])

    def convert(self, draw, **settings):
        """Draw a PDF, convert it and return the Word document."""
        source = os.path.join(self.tmp, "drawn.pdf")
        with fitz.open() as pdf:
            save = draw(pdf) or {}
            pdf.save(source, **save)
        return docx.Document(adapter.convert_pdf_to_docx(source, settings, self.tmp)["document"]["path"])

    def words(self, document):
        text = [p.text for p in document.paragraphs]
        for table in document.tables:
            text += [cell.text for row in table.rows for cell in row.cells]
        return " ".join(" ".join(text).split())

    def report(self, angle=0, rotation=0):
        def draw(pdf):
            page = pdf.new_page()
            for i, line in enumerate(LINES):
                page.insert_text((150, 300 + i * 40), line, morph=(fitz.Point(300, 400), fitz.Matrix(angle)))
            page.set_rotation(rotation)
        return draw

    def test_keeps_text_whichever_way_the_page_is_turned(self):
        for angle in (0, 0.05, -0.5, 2, -7, 30, 90, 180, 270):
            for rotation in (0, 90, 180, 270):
                with self.subTest(angle=angle, rotation=rotation):
                    paragraphs = [p.text.strip() for p in self.convert(self.report(angle, rotation)).paragraphs]
                    self.assertEqual([p for p in paragraphs if p], LINES)

    def test_keeps_table_headings_that_read_downwards(self):
        def draw(pdf):
            page = pdf.new_page()
            for x in (100, 160, 220):
                page.draw_line((x, 100), (x, 230))
            for y in (100, 200, 230):
                page.draw_line((100, y), (220, y))
            for i, side in enumerate(("North", "South")):
                page.insert_text((135 + 60 * i, 106), side, rotate=270)
                page.insert_text((120 + 60 * i, 106), "region", rotate=270)
                page.insert_text((108 + 60 * i, 220), f"value {i}")
            page.insert_text((100, 300), "Normal text below the table")
        rows = self.convert(draw).tables[0].rows
        self.assertEqual([[" ".join(cell.text.split()) for cell in row.cells] for row in rows],
                         [["North region", "South region"], ["value 0", "value 1"]])

    def test_keeps_vertical_japanese(self):
        def draw(pdf):
            page = pdf.new_page()
            page.insert_text((400, 100), "\u65e5\u672c\u8a9e", fontname="japan")
            page.insert_text((370, 100), "\u4e8c\u884c\u76ee", fontname="japan")
            for xref in range(1, pdf.xref_length()):
                encoding = pdf.xref_get_key(xref, "Encoding")[1]
                if encoding.endswith("-H"):
                    pdf.xref_set_key(xref, "Encoding", encoding[:-1] + "V")
        self.assertEqual(self.words(self.convert(draw)), "\u65e5\u672c\u8a9e \u4e8c\u884c\u76ee")

    def test_slanted_label_stays_and_watermark_does_not_break_the_text(self):
        def draw(pdf):
            page = pdf.new_page()
            page.insert_text((72, 100), "Body text of the page")
            page.insert_text((100, 130), "DRAFT", fontsize=40, morph=(fitz.Point(100, 130), fitz.Matrix(45)))
            page.insert_text((300, 500), "Label", morph=(fitz.Point(300, 500), fitz.Matrix(45)))
        self.assertEqual(self.words(self.convert(draw)), "Body text of the page Label")

    def test_picture_is_not_turned_for_a_sideways_credit(self):
        def draw(pdf):
            page = pdf.new_page()
            page.insert_image(fitz.Rect(72, 72, 372, 172), pixmap=fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 60, 20)))
            page.insert_text((400, 80), "Photo: A. Person", rotate=270)
        document = self.convert(draw)
        self.assertGreater(document.inline_shapes[0].width, document.inline_shapes[0].height)
        self.assertIn("Photo: A. Person", self.words(document))

    def test_invisible_text_does_not_take_visible_text_with_it(self):
        def draw(pdf):
            page = pdf.new_page()
            page.insert_text((72, 100), "Visible title")
            page.insert_text((72, 103), "Visible title", render_mode=3)
            page.insert_text((72, 118), "Second visible line")
        self.assertEqual(self.words(self.convert(draw)), "Visible title Second visible line")

    def test_names_a_page_that_cannot_be_converted(self):
        def draw(pdf):
            for number in range(3):
                pdf.new_page().insert_text((72, 100), f"Page {number}")
        real = Page.parse

        def fail(page, **settings):
            if page.id == 1:
                raise IndexError("broken table")
            return real(page, **settings)
        with mock.patch.object(Page, "parse", fail), self.assertRaisesRegex(ValueError, "page 2.*start_page"):
            self.convert(draw)

    def test_locked_pdf_says_what_to_do(self):
        def draw(pdf):
            pdf.new_page()
            return {"encryption": fitz.PDF_ENCRYPT_AES_256, "user_pw": "u", "owner_pw": "o"}
        with self.assertRaisesRegex(ValueError, "document.pdf.decrypt"):
            self.convert(draw)


if __name__ == "__main__":
    unittest.main()
