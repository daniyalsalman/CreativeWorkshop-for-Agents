import csv
import datetime
import json
import os
import sys
import tempfile
import unittest
import zipfile

import openpyxl
import openpyxl.chart

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import adapter  # noqa: E402


class TestMarkitdownAdapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.xlsx = os.path.join(self.tmp.name, "data.xlsx")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Items"
        ws.append(["Name", "Cost"])
        ws.append(["Banner", 25])
        ws.append(["Icon", 5])
        wb.create_sheet("Other").append(["Private"])
        wb.create_sheet("Other ").append(["Public"])
        wb.save(self.xlsx)

        self.html = os.path.join(self.tmp.name, "page.html")
        with open(self.html, "w", encoding="utf-8") as f:
            f.write("<html><body><h1>Hello</h1><p>World</p></body></html>")

    def tearDown(self):
        self.tmp.cleanup()

    def convert(self, path, to, sheet=""):
        return adapter.invoke({
            "capability": "document.convert.office-format@1",
            "inputs": {"document": {"path": path}},
            "settings": {"to": to, "sheet": sheet},
            "output_dir": self.tmp.name,
        })["outputs"]["document"]["path"]

    def test_exports_only_the_selected_sheet(self):
        for sheet, included, excluded in [("", "Banner", "Private"), ("Other", "Private", "Banner"),
                                          ("Other ", "Public", "Private")]:
            with open(self.convert(self.xlsx, "md", sheet), encoding="utf-8") as f:
                text = f.read()
            self.assertIn(included, text)
            self.assertNotIn(excluded, text)
        with self.assertRaisesRegex(KeyError, "Missing"):
            self.convert(self.xlsx, "csv", "Missing")
        self.assertIn("Private", adapter._extract_markdown(self.xlsx))

    def test_reads_cells_outside_a_stale_sheet_size(self):
        path = os.path.join(self.tmp.name, "stale.xlsx")
        with zipfile.ZipFile(self.xlsx) as source, zipfile.ZipFile(path, "w") as target:
            for name in source.namelist():
                data = source.read(name)
                if name.endswith("sheet1.xml"):
                    data = data.replace(b'<dimension ref="A1:B3"', b'<dimension ref="A1"')
                target.writestr(name, data)
        _, rows = adapter._load_tabular(path)
        self.assertEqual(rows, [["Name", "Cost"], ["Banner", 25], ["Icon", 5]])
        self.assertIn("| Banner | 25 |", adapter._extract_markdown(path))

    def test_tabular_conversion_does_not_change_or_drop_cells(self):
        path = os.path.join(self.tmp.name, "table.csv")
        with open(path, "w", encoding="utf-8") as f:
            f.write("a,a\n=1+2,3\n")
        _, rows = adapter._load_tabular(self.convert(path, "xlsx"))
        self.assertEqual(rows[1], ["=1+2", "3"])
        with self.assertRaisesRegex(ValueError, "column"):
            self.convert(path, "json")
        with open(path, "w", encoding="utf-8") as f:
            f.write("a,b\n1,2,3\n")
        with self.assertRaisesRegex(ValueError, "column"):
            self.convert(path, "json")

    def test_header_only_table_exports_no_json_rows(self):
        path = os.path.join(self.tmp.name, "header.csv")
        with open(path, "w", encoding="utf-8") as f:
            f.write("a,b\n")
        with open(self.convert(path, "json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["rows"], [])

    def test_xlsx_rejects_oversized_cells_without_truncating_literals(self):
        path = os.path.join(self.tmp.name, "long.csv")
        literal = "=" + "x" * 32766
        with open(path, "w", encoding="utf-8") as f:
            f.write("id,text\n1," + literal + "x")
        with self.assertRaisesRegex(ValueError, "B2"):
            self.convert(path, "xlsx")
        with open(path, "w", encoding="utf-8") as f:
            f.write("id,text\n1," + literal)
        _, rows = adapter._load_tabular(self.convert(path, "xlsx"))
        self.assertEqual(rows[1][1], literal)

    def test_extract_markdown_and_office_conversions(self):
        out_dir = os.path.join(self.tmp.name, "out")
        os.makedirs(out_dir)

        r_md = adapter.invoke({
            "capability": "document.extract.markdown@1",
            "inputs": {"document": {"path": self.html, "format": "html"}},
            "settings": {},
            "output_dir": out_dir,
        })
        with open(r_md["outputs"]["document"]["path"], encoding="utf-8") as f:
            md_text = f.read()
        self.assertIn("Hello", md_text)

        r_csv = adapter.invoke({
            "capability": "document.convert.office-format@1",
            "inputs": {"document": {"path": self.xlsx, "format": "xlsx"}},
            "settings": {"to": "csv"},
            "output_dir": out_dir,
        })
        csv_path = r_csv["outputs"]["document"]["path"]
        with open(csv_path, encoding="utf-8") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], ["Name", "Cost"])
        self.assertEqual(rows[1][0], "Banner")

        r_xlsx = adapter.invoke({
            "capability": "document.convert.office-format@1",
            "inputs": {"document": {"path": csv_path, "format": "csv"}},
            "settings": {"to": "xlsx"},
            "output_dir": out_dir,
        })
        self.assertTrue(os.path.isfile(r_xlsx["outputs"]["document"]["path"]))

        r_json = adapter.invoke({
            "capability": "document.convert.office-format@1",
            "inputs": {"document": {"path": self.xlsx, "format": "xlsx"}},
            "settings": {"to": "json"},
            "output_dir": out_dir,
        })
        with open(r_json["outputs"]["document"]["path"], encoding="utf-8") as f:
            parsed = json.load(f)
        self.assertEqual(len(parsed["rows"]), 2)

    def test_skips_chart_sheets(self):
        path = os.path.join(self.tmp.name, "chart.xlsx")
        wb = openpyxl.load_workbook(self.xlsx)
        chart = openpyxl.chart.BarChart()
        chart.add_data(openpyxl.chart.Reference(wb["Items"], min_col=2, min_row=2, max_row=3))
        wb.create_chartsheet("Chart", 0).add_chart(chart)
        wb.save(path)
        self.assertIn("Banner", adapter._extract_markdown(path))
        with open(self.convert(path, "csv"), encoding="utf-8") as f:
            self.assertIn("Banner", f.read())
        with self.assertRaisesRegex(ValueError, "chart sheet"):
            self.convert(path, "csv", "Chart")

    def test_names_the_encoding_of_a_csv_that_is_not_utf8(self):
        path = os.path.join(self.tmp.name, "latin.csv")
        with open(path, "wb") as f:
            f.write("name\nJos\u00e9\n".encode("cp1252"))
        with self.assertRaisesRegex(ValueError, "not UTF-8"):
            self.convert(path, "json")

    def csv(self, data):
        path = os.path.join(self.tmp.name, "given.csv")
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
        return path

    def text(self, path, to):
        with open(self.convert(path, to), encoding="utf-8", newline="") as f:
            return f.read()

    def test_reads_a_csv_whatever_separates_its_columns(self):
        want = [["Name", "Price"], ["Caf\u00e9", "1,50"], ["Tea", "2,00"]]
        plain = "Name;Price\r\nCaf\u00e9;1,50\r\nTea;2,00\r\n"
        for name, data in (
            ("semicolons", plain),
            ("tabs", plain.replace(";", "\t")),
            ("commas", 'Name,Price\nCaf\u00e9,"1,50"\nTea,"2,00"\n'),
            ("named for Excel", "sep=;\r\n" + plain),
            ("Unicode Text from Excel", plain.replace(";", "\t").encode("utf-16")),
        ):
            with self.subTest(name):
                path = self.csv(data)
                self.assertEqual(adapter._load_tabular(path)[1], want)
                self.assertEqual(json.loads(self.text(path, "json"))["rows"][0], {"Name": "Caf\u00e9", "Price": "1,50"})
                self.assertIn("| Tea | 2,00 |", self.text(path, "md"))
                self.assertIn("| Tea | 2,00 |", adapter._extract_markdown(path))
                self.assertEqual(adapter._load_tabular(self.convert(path, "xlsx"))[1], want)

    def test_other_separators_inside_the_text_do_not_split_it(self):
        for data, want in (
            ("a,b\nx;y,1\nz,2\n", [["a", "b"], ["x;y", "1"], ["z", "2"]]),
            ("a;b,c\n1;2,3\n", [["a;b", "c"], ["1;2", "3"]]),
            ("note\nfirst; second\nthird\n", [["note"], ["first; second"], ["third"]]),
            ("a,b,c\n1,2\n", [["a", "b", "c"], ["1", "2"]]),
            ("only\n", [["only"]]),
            ("", []),
        ):
            with self.subTest(data):
                self.assertEqual(adapter._load_tabular(self.csv(data))[1], want)

    def test_empty_rows_and_missing_cells_in_json(self):
        rows = json.loads(self.text(self.csv("a,b,\n1,2,3\n\n4\n\n"), "json"))["rows"]
        self.assertEqual(rows, [{"a": "1", "b": "2", "col_2": "3"}, {"a": "4", "b": None, "col_2": None}])

        path = os.path.join(self.tmp.name, "gaps.xlsx")
        wb = openpyxl.Workbook()
        for row in (["a", "b"], [1, None], [None, None], [0, False]):
            wb.active.append(row)
        wb.active["A9"].font = openpyxl.styles.Font(bold=True)      # styled but empty, so the sheet reaches row 9
        wb.save(path)
        self.assertEqual(json.loads(self.text(path, "json"))["rows"], [{"a": 1, "b": None}, {"a": 0, "b": False}])

    def test_a_line_break_in_a_cell_does_not_break_its_row(self):
        path = self.csv('a,b\r\n"one\r\ntwo\rthree","x|y\tz"\r\n')
        self.assertEqual(self.text(path, "md"), "| a | b |\n| --- | --- |\n| one two three | x\\|y\tz |\n")
        self.assertEqual(self.text(path, "txt"), "a\tb\none two three\tx|y z\n")
        self.assertEqual(json.loads(self.text(path, "json"))["rows"][0]["a"], "one\r\ntwo\rthree")      # JSON can hold it

    def test_dates_have_a_time_only_where_the_sheet_shows_one(self):
        midnight, morning = datetime.datetime(2026, 1, 2), datetime.datetime(2026, 1, 2, 9, 30)
        cases = [("yyyy-mm-dd", midnight, "2026-01-02"), ("dd/mm/yyyy", midnight, "2026-01-02"), ("mmm-yy", midnight, "2026-01-02"),
                 ("[$-409]d\\-mmm\\-yy;@", midnight, "2026-01-02"), ("yyyy-mm-dd h:mm", midnight, "2026-01-02 00:00:00"),
                 ("yyyy-mm-dd h:mm", morning, "2026-01-02 09:30:00"), ("yyyy-mm-dd", morning, "2026-01-02 09:30:00"),
                 ("h:mm", datetime.time(9, 30), "09:30:00"), ("0.00", 2.5, "2.5"), ("General", "2026-01-02 00:00:00", "2026-01-02 00:00:00")]
        cases += [(shown, midnight, "2026-01-02") for shown in (
            "mmm", "mmmm", "YYYY-MM-DD", "DD/MM/YYYY", "[White]yyyy-mm-dd", "[$-es-ES]dd/mm/yyyy", '[$-F800]dddd\\,\\ mmmm\\ dd\\,\\ yyyy',
            'd" this day "mmm', 'yyyy"\u5e74"m"\u6708"d"\u65e5"', "m/d/yy;@")]
        cases += [(shown, midnight, "2026-01-02 00:00:00") for shown in (
            'yyyy "at;" hh:mm', "yyyy-MM-dd HH:mm", "DD.MM.YYYY HH:MM:SS", "m/d/yy h:mm", "yyyy-mm-dd AM/PM", "yyyy\\-mm\\-dd\\THH:MM",
            'yyyy"\u5e74"m"\u6708"d"\u65e5" H"\u65f6"')]
        book = openpyxl.Workbook()
        for row, (number_format, value, _) in enumerate(cases, 1):
            cell = book.active.cell(row, 2, value)      # the first column stays empty
            cell.number_format = number_format
        path = os.path.join(self.tmp.name, "dates.xlsx")
        book.save(path)
        with open(self.convert(path, "csv"), encoding="utf-8", newline="") as f:
            self.assertEqual([row[1] for row in csv.reader(f)], [text for _, _, text in cases])
        self.assertIn("|  | 2026-01-02 |", self.text(path, "md"))
        copied = openpyxl.load_workbook(self.convert(path, "xlsx")).active
        self.assertEqual([copied.cell(row, 2).value for row in range(1, len(cases) + 1)], [value for _, value, _ in cases])

    def test_reads_utf16_html_without_a_byte_order_mark(self):
        path = os.path.join(self.tmp.name, "wide.html")
        with open(path, "wb") as f:
            f.write("<html><body><h1>Hello</h1></body></html>".encode("utf-16-le"))
        with open(self.convert(path, "md"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "# Hello\n")


if __name__ == "__main__":
    unittest.main()
