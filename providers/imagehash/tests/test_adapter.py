"""Provider tests for ImageHash adapter."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from PIL import ExifTags, Image, ImageDraw, ImageOps

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
IMG = os.path.join(ROOT, "conformance", "fixtures", "image", "landscape.png")


class ImageHashTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True, text=True,
                             encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def test_perceptual_hashes(self):
        res = self.call({"method": "invoke", "params": {
            "capability": "image.analyze.perceptual-hash@1", "settings": {"hash_size": 8},
            "inputs": {"image": {"path": IMG, "format": "png"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["hashes"]
        for key in ("phash", "dhash", "ahash", "whash"):
            self.assertEqual(len(res["props"][key]), 16)

    def test_transparent_images_hash_their_visible_shape(self):
        hashes = []
        for name, box in (("left", (4, 4, 28, 28)), ("right", (36, 36, 60, 60))):
            path = os.path.join(self.tmp, f"{name}.png")
            im = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
            ImageDraw.Draw(im).ellipse(box, fill=(0, 0, 0, 255))
            im.save(path)
            res = self.call({"method": "invoke", "params": {
                "capability": "image.analyze.perceptual-hash@1", "settings": {},
                "inputs": {"image": {"path": path, "format": "png"}}, "output_dir": self.tmp,
            }})[0]["result"]["outputs"]["hashes"]["props"]
            hashes.append(res["phash"])
        self.assertNotEqual(hashes[0], hashes[1])

    def test_tagged_photo_hashes_like_its_upright_copy(self):
        tagged, upright = os.path.join(self.tmp, "tagged.png"), os.path.join(self.tmp, "upright.png")
        exif = Image.Exif()
        exif[ExifTags.Base.Orientation] = 6
        with Image.open(IMG) as im:
            im.save(tagged, exif=exif)
        with Image.open(tagged) as im:
            ImageOps.exif_transpose(im).save(upright)
        first, second = (res["result"]["outputs"]["hashes"]["props"] for res in self.call(*({
            "method": "invoke", "params": {
                "capability": "image.analyze.perceptual-hash@1", "settings": {},
                "inputs": {"image": {"path": path, "format": "png"}}, "output_dir": self.tmp,
            }} for path in (tagged, upright))))
        self.assertEqual(first, second)

    def test_16_bit_grayscale_hashes_like_its_8_bit_copy(self):
        def hashes(image, **save):
            path = os.path.join(self.tmp, "gray.png")
            image.save(path, **save)
            return self.call({"method": "invoke", "params": {
                "capability": "image.analyze.perceptual-hash@1", "settings": {},
                "inputs": {"image": {"path": path, "format": "png"}}, "output_dir": self.tmp,
            }})[0]["result"]["outputs"]["hashes"]["props"]

        gray = Image.linear_gradient("L").rotate(90)
        deep = gray.convert("I").point(lambda value: value * 257).convert("I;16")
        self.assertEqual(hashes(deep), hashes(gray))

        # one 16-bit value marked transparent, against the same hole in 8-bit
        keyed, holed = deep.copy(), gray.convert("LA")
        keyed.paste(Image.new("I;16", (128, 256), 1), (0, 0))
        holed.paste((0, 0), (0, 0, 128, 256))
        self.assertEqual(hashes(keyed, transparency=1), hashes(holed))

    def test_invalid_wavelet_grid_lists_supported_sizes(self):
        res = self.call({"method": "invoke", "params": {
            "capability": "image.analyze.perceptual-hash@1", "settings": {"hash_size": 12},
            "inputs": {"image": {"path": IMG, "format": "png"}}, "output_dir": self.tmp,
        }})[0]
        self.assertIn("4, 8, 16", res["error"]["message"])


if __name__ == "__main__":
    unittest.main()
