"""Provider tests: run inside the provider's own environment, against the protocol only.

    .cw/envs/vtracer/bin/python -I providers/vtracer/tests/test_adapter.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from PIL import ExifTags, Image, ImageOps

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADAPTER = os.path.join(HERE, "src", "adapter.py")
FIXTURE = os.path.join(HERE, "..", "..", "conformance", "fixtures", "image", "landscape.png")


class Adapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def invoke(self, capability, settings, output_dir, path=FIXTURE):
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": capability, "settings": settings,
            "inputs": {"image": {"path": os.path.abspath(path), "format": "png"}}, "output_dir": output_dir}}
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=json.dumps(request) + "\n",
                             capture_output=True, text=True, encoding="utf-8", env=env).stdout
        return json.loads(out)

    def test_traces_to_svg_with_the_same_size(self):
        settings = {"palette": "color", "curves": "smooth", "ignore_specks": 4, "color_detail": 6}
        out = self.invoke("image.vectorize.trace@1", settings, self.tmp)["result"]["outputs"]["vector"]
        with open(out["path"], encoding="utf-8") as f:
            svg = f.read()
        self.assertTrue(svg.lstrip().startswith("<?xml") or "<svg" in svg)
        self.assertEqual((out["props"]["width"], out["props"]["height"]), (480, 320))
        self.assertGreater(out["props"]["paths"], 0)

    def test_tagged_photos_are_traced_upright(self):
        settings = {"palette": "color", "curves": "polygon", "ignore_specks": 4, "color_detail": 6}
        tagged, upright = os.path.join(self.tmp, "tagged.png"), os.path.join(self.tmp, "plain.png")
        exif = Image.Exif()
        exif[ExifTags.Base.Orientation] = 6
        with Image.open(FIXTURE) as im:
            im.save(tagged, exif=exif)
        with Image.open(tagged) as im:
            ImageOps.exif_transpose(im).save(upright)
        traced = []
        for path in (tagged, upright):
            out = self.invoke("image.vectorize.trace@1", settings, tempfile.mkdtemp(dir=self.tmp), path)
            vector = out["result"]["outputs"]["vector"]
            self.assertEqual((vector["props"]["width"], vector["props"]["height"]), (320, 480))
            with open(vector["path"], encoding="utf-8") as f:
                traced.append(f.read())
        self.assertEqual(*traced)

    def test_unsupported_capability_is_an_error_not_a_crash(self):
        self.assertEqual(self.invoke("image.adjust.invert@1", {}, self.tmp)["error"]["data"]["code"], "provider.unsupported")


if __name__ == "__main__":
    unittest.main()
