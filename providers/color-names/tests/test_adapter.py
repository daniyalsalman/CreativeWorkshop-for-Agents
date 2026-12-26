"""Provider tests for color-names adapter."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")


class ColorNamesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        env = {**os.environ, "PYTHONUTF8": "1",
               "CW_SOURCE_DIR": os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "source")}
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True, text=True,
                             encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def lookup(self, color):
        inp = os.path.join(self.tmp, "c.json")
        with open(inp, "w", encoding="utf-8") as f:
            json.dump({"color": color}, f)
        res = self.call({"method": "invoke", "params": {
            "capability": "color.convert.name@1", "settings": {"top": 3},
            "inputs": {"color": {"path": inp, "format": "json"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["named"]
        with open(res["path"], encoding="utf-8") as f:
            return json.load(f)

    def test_nearest_name_lookup(self):
        data = self.lookup("#ff0000")
        self.assertEqual(len(data["matches"]), 3)
        self.assertLess(data["delta_e"], 1.0)
        self.assertTrue(len(data["name"]) > 0)

    def test_json_with_a_byte_order_mark_is_read(self):
        inp = os.path.join(self.tmp, "marked.json")
        with open(inp, "w", encoding="utf-8-sig") as f:
            json.dump({"color": "#ff0000"}, f)
        res = self.call({"method": "invoke", "params": {
            "capability": "color.convert.name@1", "settings": {},
            "inputs": {"color": {"path": inp, "format": "json"}}, "output_dir": self.tmp,
        }})[0]
        self.assertIn("result", res)

    def test_perceptual_match_outside_nearest_rgb_colors(self):
        self.assertEqual(self.lookup("#2988ba")["closest_hex"], "#0087bd")

    def test_hex_and_rgb_spellings_of_a_colour_are_read(self):
        for color in ("#ff6600", "ff6600", "#F60", "#f60f", "#ff660080", " rgb(255,102,0) ", "rgb(255 102 0)", "RGB(255, 102, 0)",
                      "rgba(255, 102, 0, 0.5)", "rgb(255 102 0 / 50%)", "rgb(100%, 40%, 0%)", "rgb(100% 40% 0%)",
                      "rgb(254.6, 101.5, .2)", "rgb(300, 102, -20)"):
            with self.subTest(color=color):
                self.assertEqual(self.lookup(color)["hex"], "#ff6600")

    def test_channels_are_rounded_and_limited(self):
        for color, code in (("rgb(50%, 50%, 50%)", "#808080"), ("rgb(90% 10% 0%)", "#e61a00"), ("rgb(120%, -5%, 0%)", "#ff0000"),
                            (f"rgb({'9' * 400}, 0, 0)", "#ff0000")):
            with self.subTest(color=color[:30]):
                self.assertEqual(self.lookup(color)["hex"], code)

    def test_unreadable_colours_are_an_error(self):
        path = os.path.join(self.tmp, "c.json")
        for color in ("", "#ff660", "rgb()", "rgb(255, 102)", "rgb(255, 102 0)", "rgb(255 102 0, 1)", "rgb(a, b, c)",
                      "rgb(1, 2, 3, 4, 5)", "rgb(255102 0)", "rgb(nan, 0, 0)", "hello", "rgb(" + "1" * 20000,
                      "rgb(" + " ".join(["1" * 200] * 3) + "x"):
            with open(path, "w", encoding="utf-8") as f:
                json.dump(color, f)
            reply = self.call({"method": "invoke", "params": {
                "capability": "color.convert.name@1", "settings": {}, "inputs": {"color": {"path": path}},
                "output_dir": self.tmp}})[0]
            with self.subTest(color=color):
                self.assertIn("unsupported colour format", reply["error"]["message"])


if __name__ == "__main__":
    unittest.main()
