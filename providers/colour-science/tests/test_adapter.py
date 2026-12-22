"""Provider tests for colour-science LUT adapter."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from PIL import Image, ImageCms

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
IMG = os.path.join(ROOT, "conformance", "fixtures", "image", "landscape.png")
SPEC = os.path.join(ROOT, "conformance", "fixtures", "data", "sample.json")

def _swapped_profile():
    """An RGB profile whose red and green are swapped, so ignoring it is obvious."""
    icc = bytearray(ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())
    tags = {bytes(icc[132 + 12 * i:136 + 12 * i]): 132 + 12 * i for i in range(int.from_bytes(icc[128:132], "big"))}
    red, green = tags[b"rXYZ"], tags[b"gXYZ"]
    icc[red + 4:red + 12], icc[green + 4:green + 12] = icc[green + 4:green + 12], icc[red + 4:red + 12]
    return bytes(icc)


class ColourScienceTests(unittest.TestCase):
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

    def test_create_convert_and_apply_lut(self):
        lut = self.call({"method": "invoke", "params": {
            "capability": "color.lut.create@1", "settings": {"preset": "warm", "size": 9, "strength": 1.0},
            "inputs": {"spec": {"path": SPEC, "format": "json"}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }})[0]["result"]["outputs"]["lut"]
        self.assertEqual(lut["format"], "cube")
        self.assertEqual(lut["props"]["size"], 9)

        conv = self.call({"method": "invoke", "params": {
            "capability": "color.lut.convert@1", "settings": {"format": "spi3d", "size": 5},
            "inputs": {"lut": {"path": lut["path"], "format": "cube"}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }})[0]["result"]["outputs"]["lut"]
        self.assertEqual(conv["format"], "spi3d")
        self.assertEqual(conv["props"]["size"], 5)

        img = self.call({"method": "invoke", "params": {
            "capability": "image.adjust.apply-lut@1",
            "settings": {"lut_path": lut["path"], "preset": "warm", "strength": 0.8},
            "inputs": {"image": {"path": IMG, "format": "png"}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }})[0]["result"]["outputs"]["image"]
        self.assertEqual((img["props"]["width"], img["props"]["height"]), (480, 320))

    def test_apply_lut_scales_16_bit_grays(self):
        photo = os.path.join(self.tmp, "deep.png")
        Image.new("I;16", (8, 8), 20000).save(photo)  # 78 in 8-bit
        out = self.call({"method": "invoke", "params": {
            "capability": "image.adjust.apply-lut@1", "settings": {"preset": "identity"},
            "inputs": {"image": {"path": photo, "format": "png"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["image"]
        with Image.open(out["path"]) as result:
            self.assertEqual(result.getpixel((4, 4)), (78, 78, 78))

    def test_invalid_spec_cannot_silently_produce_a_lut(self):
        requests = []
        for i, sample in enumerate(("{", "[]", '{"preset":"wram"}', '{"size":66}', '{"strength":-1}')):
            spec = os.path.join(self.tmp, f"look-{i}.json")
            with open(spec, "w", encoding="utf-8") as f:
                f.write(sample)
            requests.append({"method": "invoke", "params": {
                "capability": "color.lut.create@1", "inputs": {"spec": {"path": spec, "format": "json"}},
                "output_dir": self.tmp,
            }})
        responses = self.call(*requests)
        self.assertEqual(len(responses), len(requests))
        for response in responses:
            self.assertIn("error", response)
        self.assertFalse(any(name.endswith(".cube") for name in os.listdir(self.tmp)))

    def test_apply_lut_keeps_exif_orientation(self):
        photo = os.path.join(self.tmp, "sideways.jpg")
        source = Image.new("RGB", (40, 20), (200, 100, 50))
        exif = source.getexif()
        exif[274] = 6  # rotate 90 degrees to display
        source.save(photo, exif=exif)
        out = self.call({"method": "invoke", "params": {
            "capability": "image.adjust.apply-lut@1", "settings": {"preset": "identity"},
            "inputs": {"image": {"path": photo, "format": "jpeg"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["image"]
        self.assertEqual((out["props"]["width"], out["props"]["height"]), (20, 40))

    def test_apply_lut_reads_colours_through_the_embedded_profile(self):
        for mode, color, expected in (("RGB", (200, 30, 40), (30, 200, 40, 255)), ("RGBA", (200, 30, 40, 90), (30, 200, 40, 90)),
                                      ("L", 90, (90, 90, 90, 255))):          # an RGB profile cannot describe gray pixels
            with self.subTest(mode=mode):
                photo = os.path.join(self.tmp, "wide.png")
                Image.new(mode, (8, 8), color).save(photo, icc_profile=_swapped_profile())
                out = self.call({"method": "invoke", "params": {
                    "capability": "image.adjust.apply-lut@1", "settings": {"preset": "warm", "strength": 0.0},
                    "inputs": {"image": {"path": photo}}, "output_dir": self.tmp,
                }})[0]["result"]["outputs"]["image"]
                with Image.open(out["path"]) as im:
                    for got, want in zip(im.convert("RGBA").getpixel((4, 4)), expected):
                        self.assertAlmostEqual(got, want, delta=2)

    def test_resampling_keeps_the_input_domain(self):
        source = os.path.join(self.tmp, "wide.cube")
        rows = "".join(f"{r} {g} {b}\n" for b in (0, 1) for g in (0, 1) for r in (0, 1))
        with open(source, "w", encoding="utf-8") as f:
            f.write("LUT_3D_SIZE 2\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 4 4 4\n" + rows)
        out = self.call({"method": "invoke", "params": {
            "capability": "color.lut.convert@1", "settings": {"format": "cube", "size": 3},
            "inputs": {"lut": {"path": source, "format": "cube"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["lut"]
        with open(out["path"], encoding="utf-8") as f:
            lines = [line.split() for line in f if line.strip()]
        domain_max = next(line for line in lines if line[0] == "DOMAIN_MAX")
        self.assertEqual([float(v) for v in domain_max[1:]], [4.0, 4.0, 4.0])
        middle = [line for line in lines if line[0][0].isdigit()][13]
        self.assertEqual([float(v) for v in middle], [0.5, 0.5, 0.5])

    def test_names_formats_that_can_hold_the_lut(self):
        for size_line, fmt in (("LUT_1D_SIZE 2\n0 0 0\n1 1 1\n", "spi3d"),
                               ("LUT_3D_SIZE 2\n" + "0 0 0\n" * 8, "spi1d")):
            path = os.path.join(self.tmp, "in.cube")
            with open(path, "w", encoding="utf-8") as f:
                f.write(size_line)
            response = self.call({"method": "invoke", "params": {
                "capability": "color.lut.convert@1", "settings": {"format": fmt},
                "inputs": {"lut": {"path": path, "format": "cube"}}, "output_dir": self.tmp,
            }})[0]
            self.assertIn("choose cube or csp", response["error"]["message"])


if __name__ == "__main__":
    unittest.main()
