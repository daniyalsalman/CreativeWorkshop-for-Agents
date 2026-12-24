import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import fitz
import numpy as np
from PIL import ExifTags, Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import adapter  # noqa: E402


class TestRapidOcrAdapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.img = os.path.join(self.tmp.name, "text.png")
        im = Image.new("RGB", (560, 120), (255, 255, 255))
        d = ImageDraw.Draw(im)
        font = ImageFont.load_default(size=42)
        d.text((28, 34), "HELLO WORKSHOP 2026", fill=(0, 0, 0), font=font)
        im.save(self.img)

        self.pdf = os.path.join(self.tmp.name, "scan.pdf")
        doc = fitz.open()
        page = doc.new_page(width=420, height=120)
        page.insert_image(fitz.Rect(10, 10, 410, 100), filename=self.img)
        doc.save(self.pdf)
        doc.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_image_ocr_and_searchable_pdf(self):
        out_dir = os.path.join(self.tmp.name, "out")
        os.makedirs(out_dir)

        r1 = adapter.invoke({
            "capability": "image.analyze.text@1",
            "inputs": {"image": {"path": self.img, "format": "png"}},
            "settings": {"format": "json"},
            "output_dir": out_dir,
        })
        with open(r1["outputs"]["result"]["path"], encoding="utf-8") as f:
            data = json.load(f)
        self.assertIn("HELLO", data["text"].upper())
        self.assertGreaterEqual(data["line_count"], 1)

        r2 = adapter.invoke({
            "capability": "document.ocr.searchable-pdf@1",
            "inputs": {"document": {"path": self.pdf, "format": "pdf"}},
            "settings": {"dpi": 200},
            "output_dir": out_dir,
        })
        out_pdf = r2["outputs"]["document"]["path"]
        self.assertTrue(os.path.isfile(out_pdf))
        doc = fitz.open(out_pdf)
        try:
            extracted = doc[0].get_text()
        finally:
            doc.close()
        self.assertIn("HELLO", extracted.upper())

    def _searchable(self, doc):
        path = os.path.join(self.tmp.name, "in.pdf")
        doc.save(path)
        result = adapter.invoke({
            "capability": "document.ocr.searchable-pdf@1", "inputs": {"document": {"path": path}},
            "settings": {}, "output_dir": self.tmp.name})["outputs"]["document"]
        with open(result["path"], "rb") as f:
            return fitz.open("pdf", f.read()), result["props"]["ocr_lines"]

    @staticmethod
    def _page(real, scanned, rotation=0):
        scan = fitz.open()
        page = scan.new_page(width=400, height=200)
        for x, y, text in scanned:
            page.insert_text((x, y), text, fontsize=20)
        doc = fitz.open()
        page = doc.new_page(width=400, height=200)
        page.insert_image(page.rect, pixmap=scan[0].get_pixmap(dpi=200))
        for x, y, text in real:
            page.insert_text((x, y), text, fontsize=20)
        page.set_rotation(rotation)
        return doc

    def test_only_missing_text_is_added(self):
        invoice, total = (40, 60, "INVOICE 4821"), (40, 130, "Total due 250")
        cases = {
            "text only": ([invoice, total], [], 0, 0),
            "text and scan": ([invoice], [total], 0, 1),
            "one line": ([(40, 60, "Name:")], [(110, 60, "Jonathan Smith")], 0, 1),
            "same word twice": ([(30, 60, "Rent 250")], [(125, 60, "250 paid")], 0, 1),
            "same line elsewhere": ([invoice], [(40, 130, "INVOICE 4821")], 0, 1),
            "sideways": ([(40, 60, "Name:")], [(110, 60, "Jonathan Smith")], 90, 1),
            "upside down": ([invoice], [total], 180, 1),
        }
        for name, (real, scanned, rotation, added) in cases.items():
            with self.subTest(name):
                first, lines = self._searchable(self._page(real, scanned, rotation))
                self.assertEqual(lines, added)
                expected = "".join(text for _, _, text in real + scanned)
                squeeze = lambda text: sorted("".join(text.split()))  # noqa: E731
                self.assertEqual(squeeze(first[0].get_text()), squeeze(expected))
                again, lines = self._searchable(first)
                self.assertEqual(lines, 0)
                self.assertEqual(again[0].get_text(), first[0].get_text())

    def test_text_that_does_not_match_the_page_is_not_trusted(self):
        doc = self._page([], [(40, 60, "INVOICE 4821")])
        doc[0].insert_text((40, 60), "zzqx kkwv", fontsize=20, render_mode=3)
        result, lines = self._searchable(doc)
        self.assertEqual(lines, 1)
        self.assertIn("INVOICE", result[0].get_text())

    def test_wrong_digit_in_hidden_text_does_not_hide_the_visible_number(self):
        doc = self._page([], [(40, 60, "INVOICE 4821")])
        doc[0].insert_text((40, 60), "INVOICE 4820", fontsize=20, render_mode=3)
        result, lines = self._searchable(doc)
        self.assertEqual(lines, 1)
        self.assertIn("4821", result[0].get_text())
        self.assertEqual(result[0].get_text().count("INVOICE"), 1)
        again, lines = self._searchable(result)
        self.assertEqual(lines, 0)
        self.assertEqual(again[0].get_text(), result[0].get_text())

    def test_boxes_of_a_tagged_photo_fit_the_upright_picture(self):
        results = []
        for orientation, stored in ((1, None), (6, Image.Transpose.ROTATE_90), (3, Image.Transpose.ROTATE_180)):
            path = os.path.join(self.tmp.name, f"photo{orientation}.png")
            exif = Image.Exif()
            exif[ExifTags.Base.Orientation] = orientation
            with Image.open(self.img) as im:
                (im if stored is None else im.transpose(stored)).save(path, exif=exif)
            result = adapter.invoke({
                "capability": "image.analyze.text@1", "inputs": {"image": {"path": path}},
                "settings": {"format": "json"}, "output_dir": self.tmp.name,
            })
            with open(result["outputs"]["result"]["path"], encoding="utf-8") as f:
                results.append(json.load(f)["lines"])
        self.assertTrue(results[0])
        self.assertEqual(results[1], results[0])
        self.assertEqual(results[2], results[0])

    def test_searchable_pdf_text_on_rotated_page(self):
        rotated = os.path.join(self.tmp.name, "rotated.png")
        with Image.open(self.img) as im:
            im.rotate(90, expand=True).save(rotated)
        doc = fitz.open()
        page = doc.new_page(width=120, height=560)
        page.insert_image(page.rect, filename=rotated)
        page.set_rotation(90)
        doc.save(self.pdf)
        doc.close()

        result = adapter.invoke({
            "capability": "document.ocr.searchable-pdf@1",
            "inputs": {"document": {"path": self.pdf, "format": "pdf"}},
            "output_dir": self.tmp.name,
        })
        with fitz.open(result["outputs"]["document"]["path"]) as out:
            self.assertIn("2026", out[0].get_text())

    def test_searchable_pdf_keeps_chinese_text(self):
        items = [{"text": "你好世界", "box": [[30, 30], [300, 30], [300, 90], [30, 90]]}]
        with mock.patch.object(adapter, "_run_ocr", return_value=items):
            result = adapter.invoke({
                "capability": "document.ocr.searchable-pdf@1",
                "inputs": {"document": {"path": self.pdf, "format": "pdf"}},
                "output_dir": self.tmp.name,
            })
        with fitz.open(result["outputs"]["document"]["path"]) as out:
            self.assertIn("你好世界", out[0].get_text())

    def test_cmyk_and_16_bit_images_are_read(self):
        with Image.open(self.img) as im:
            cmyk = os.path.join(self.tmp.name, "cmyk.jpg")
            im.convert("CMYK").save(cmyk)
            grey = os.path.join(self.tmp.name, "grey16.png")
            Image.fromarray(np.asarray(im.convert("L")).astype(np.uint16) * 257).save(grey)
        for path in (cmyk, grey):
            result = adapter.invoke({
                "capability": "image.analyze.text@1",
                "inputs": {"image": {"path": path}},
                "settings": {"format": "txt"},
                "output_dir": self.tmp.name,
            })
            with open(result["outputs"]["result"]["path"], encoding="utf-8") as f:
                self.assertIn("HELLO", f.read().upper(), path)


if __name__ == "__main__":
    unittest.main()
