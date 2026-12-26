"""Provider tests for segno QR code adapter."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")


class SegnoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.txt = os.path.join(self.tmp, "url.txt")
        with open(self.txt, "w", encoding="utf-8") as f:
            f.write("https://imagine-art.github.io/CreativeWorkshop-for-Agents/\n")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True,
                             text=True, encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def test_generates_svg_qr(self):
        vec = self.call({"method": "invoke", "params": {
            "capability": "design.code.qr@1",
            "settings": {"error_correction": "M", "scale": 6, "border": 2, "dark": "#111111", "light": "#ffffff"},
            "inputs": {"text": {"path": self.txt, "format": "txt"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["vector"]
        with open(vec["path"], encoding="utf-8") as f:
            self.assertIn("<svg", f.read())
        self.assertGreater(vec["props"]["width"], 50)

    def test_short_text_is_not_a_micro_qr(self):
        with open(self.txt, "w", encoding="utf-8") as f:
            f.write("12345")
        vec = self.call({"method": "invoke", "params": {
            "capability": "design.code.qr@1", "settings": {},
            "inputs": {"text": {"path": self.txt, "format": "txt"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["vector"]
        self.assertEqual(vec["props"]["version"], "1")

    def test_byte_order_mark_is_not_encoded(self):
        def svg(encoding):
            with open(self.txt, "w", encoding=encoding) as f:
                f.write("https://example.com\n")
            path = self.call({"method": "invoke", "params": {
                "capability": "design.code.qr@1", "settings": {},
                "inputs": {"text": {"path": self.txt, "format": "txt"}}, "output_dir": self.tmp,
            }})[0]["result"]["outputs"]["vector"]["path"]
            with open(path, encoding="utf-8") as f:
                return f.read()

        self.assertEqual(svg("utf-8-sig"), svg("utf-8"))

    def test_transparent_background(self):
        def svg(light):
            path = self.call({"method": "invoke", "params": {
                "capability": "design.code.qr@1", "settings": {"light": light, "dark": "#224488"},
                "inputs": {"text": {"path": self.txt}}, "output_dir": self.tmp}})[0]["result"]["outputs"]["vector"]["path"]
            with open(path, encoding="utf-8") as f:
                return f.read()

        solid, clear = svg("#ffffff"), svg("transparent")
        self.assertIn("#fff", solid)
        self.assertNotIn("#fff", clear)
        self.assertEqual((solid.count("<path"), clear.count("<path")), (2, 1))
        self.assertIn("#248", clear)
        self.assertEqual(svg("none"), clear)


if __name__ == "__main__":
    unittest.main()
