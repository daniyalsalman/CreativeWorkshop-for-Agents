"""Provider tests for pdfplumber adapter."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
TABLE_PDF = os.path.join(ROOT, "conformance", "fixtures", "document", "table.pdf")

sys.path.insert(0, os.path.dirname(ADAPTER))
import adapter  # noqa: E402


def write_pdf(path, cells):
    """One page of bordered cells: (x, y, width, height, text, quarter turns counterclockwise)."""
    draw = []
    for x, y, w, h, text, turns in cells:
        matrix, dx, dy = [("1 0 0 1", 5, 8), ("0 1 -1 0", 15, 5), ("-1 0 0 -1", w - 5, h - 8), ("0 -1 1 0", 22, h - 5)][turns]
        draw.append(f"{x} {y} {w} {h} re S")
        for i, line in enumerate(text.split("\n")):
            step = [(0, -11), (11, 0), (0, 11), (-11, 0)][turns]
            draw.append(f"BT /F 9 Tf {matrix} {x + dx + i * step[0]} {y + dy + i * step[1]} Tm ({line}) Tj ET")
    stream = "\n".join(draw)
    objects = ["<</Type/Catalog/Pages 2 0 R>>", "<</Type/Pages/Kids[3 0 R]/Count 1>>",
               "<</Type/Page/Parent 2 0 R/MediaBox[0 0 400 400]/Contents 4 0 R/Resources<</Font<</F 5 0 R>>>>>>",
               f"<</Length {len(stream)}>>stream\n{stream}\nendstream",
               "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    data, offsets = "%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{number} 0 obj\n{body}\nendobj\n"
    table = "".join(f"{offset:010} 00000 n \n" for offset in offsets)
    data += f"xref\n0 6\n0000000000 65535 f \n{table}trailer<</Size 6/Root 1 0 R>>\nstartxref\n{len(data)}\n%%EOF"
    with open(path, "w", encoding="latin-1", newline="") as f:
        f.write(data)


class PdfplumberTests(unittest.TestCase):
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

    def test_rejects_empty_page_in_nonempty_selection(self):
        response = self.call({"method": "invoke", "params": {
            "capability": "document.extract.tables@1", "settings": {"pages": "1,,1"},
            "inputs": {"document": {"path": TABLE_PDF}}, "output_dir": self.tmp,
        }})[0]
        self.assertIn("empty page", response["error"]["message"])

    def test_extracts_tables_as_json_and_csv(self):
        res_json = self.call({"method": "invoke", "params": {
            "capability": "document.extract.tables@1", "settings": {"format": "json", "pages": ""},
            "inputs": {"document": {"path": TABLE_PDF, "format": "pdf"}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }})[0]["result"]["outputs"]["tables"]
        self.assertGreaterEqual(res_json["props"]["table_count"], 1)
        with open(res_json["path"], encoding="utf-8") as f:
            data = json.load(f)
        self.assertIn("Blur", json.dumps(data))

        res_csv = self.call({"method": "invoke", "params": {
            "capability": "document.extract.tables@1", "settings": {"format": "csv", "pages": "1"},
            "inputs": {"document": {"path": TABLE_PDF, "format": "pdf"}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }})[0]["result"]["outputs"]["tables"]
        self.assertEqual(res_csv["format"], "csv")
        with open(res_csv["path"], encoding="utf-8") as f:
            self.assertIn("Blur", f.read())

    def test_accepts_open_ended_page_ranges(self):
        for pages in ("1-", "-1"):
            response = self.call({"method": "invoke", "params": {
                "capability": "document.extract.tables@1", "settings": {"pages": pages},
                "inputs": {"document": {"path": TABLE_PDF}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
            }})[0]
            self.assertGreaterEqual(response["result"]["outputs"]["tables"]["props"]["table_count"], 1, pages)

    def test_open_ended_ranges_select_only_requested_pages(self):
        self.assertEqual(adapter._parse_pages("-2", 5), [1, 2])
        self.assertEqual(adapter._parse_pages("3-", 5), [3, 4, 5])
        self.assertEqual(adapter._parse_pages("4-, -2", 5), [4, 5, 1, 2])
        for pages in ("0-", "-0", "6-", "-6"):
            with self.subTest(pages=pages), self.assertRaises(ValueError):
                adapter._parse_pages(pages, 5)

    def tables(self, cells):
        path = os.path.join(self.tmp, "in.pdf")
        write_pdf(path, cells)
        out = adapter.extract_tables(path, {"format": "json"}, self.tmp)["tables"]
        with open(out["path"], encoding="utf-8") as f:
            return [table["rows"] for table in json.load(f)["tables"]]

    def test_reads_sideways_headings(self):
        for turns in (1, 3):
            with self.subTest(turns=turns):
                cells = [(40 + 100 * c, 200, 100, 80, text, turns) for c, text in enumerate(("Product", "Unit price\nper box"))]
                cells += [(40 + 100 * c, 170 - 30 * r, 100, 30, f"r{r}c{c}", 0) for r in range(2) for c in range(2)]
                self.assertEqual(self.tables(cells), [[["Product", "Unit price\nper box"], ["r0c0", "r0c1"], ["r1c0", "r1c1"]]])

    def test_reads_whole_table_turned_sideways(self):
        expected = [[f"Row {r}", f"Qty {r}", "" if r == 1 else f"Cost {r}"] for r in range(4)]
        place = {1: lambda r, c: (40 + 40 * r, 40 + 100 * c, 40, 100),
                 2: lambda r, c: (240 - 100 * c, 40 + 40 * r, 100, 40),
                 3: lambda r, c: (160 - 40 * r, 240 - 100 * c, 40, 100)}
        for turns, box in place.items():
            with self.subTest(turns=turns):
                cells = [(*box(r, c), expected[r][c], turns) for r in range(4) for c in range(3)]
                self.assertEqual(self.tables(cells), [expected])

    def test_upright_table_is_read_as_the_library_reads_it(self):
        with adapter.pdfplumber.open(TABLE_PDF) as pdf:
            for page in pdf.pages:
                self.assertEqual([adapter._table_rows(t) for t in page.find_tables()], page.extract_tables())

    def test_rejects_range_with_no_numbers(self):
        response = self.call({"method": "invoke", "params": {
            "capability": "document.extract.tables@1", "settings": {"pages": "-"},
            "inputs": {"document": {"path": TABLE_PDF}}, "output_dir": self.tmp,
        }})[0]
        self.assertIn("page range '-'", response["error"]["message"])


if __name__ == "__main__":
    unittest.main()
