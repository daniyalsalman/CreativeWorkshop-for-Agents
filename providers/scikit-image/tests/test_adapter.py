"""Provider tests for scikit-image adapter."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from PIL import ExifTags, Image, ImageChops, ImageCms, ImageDraw, ImageOps, ImageStat

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
IMG = os.path.join(ROOT, "conformance", "fixtures", "image", "landscape.png")


class ScikitImageTests(unittest.TestCase):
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

    def invoke(self, cap, settings=None, path=IMG):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        return self.call({"method": "invoke", "params": {
            "capability": cap, "settings": settings or {},
            "inputs": {"image": {"path": path, "format": "png"}}, "output_dir": out_dir,
        }})[0]

    def test_sharpness_denoise_edges_perspective(self):
        sh = self.invoke("image.analyze.sharpness@1")["result"]["outputs"]["report"]
        self.assertGreaterEqual(sh["props"]["sharpness_score"], 0.0)
        self.assertLessEqual(sh["props"]["sharpness_score"], 1.0)

        for method in ("tv", "bilateral", "wavelet", "nl-means"):
            with self.subTest(method=method):
                dn = self.invoke("image.filter.denoise@1", {"method": method, "strength": 0.1})
                self.assertGreater(dn["result"]["outputs"]["image"]["props"]["width"], 0)

        ed = self.invoke("image.filter.edge-detect@1", {"method": "sobel", "sigma": 1.5})["result"]["outputs"]["image"]
        self.assertGreater(ed["props"]["width"], 0)

        pw = self.invoke("image.geometry.perspective@1", {"corners": "", "width": 120, "height": 80})["result"]["outputs"]["image"]
        self.assertEqual((pw["props"]["width"], pw["props"]["height"]), (120, 80))

    def test_tagged_photos_are_read_upright(self):
        stored = Image.new("RGBA", (48, 32), (200, 40, 40, 255))
        ImageDraw.Draw(stored).rectangle((0, 0, 20, 9), fill=(20, 60, 220, 128))
        requests = []
        for orientation in range(1, 9):
            tagged, upright = (os.path.join(self.tmp, f"{name}{orientation}.png") for name in ("tagged", "upright"))
            exif = Image.Exif()
            exif[ExifTags.Base.Orientation] = orientation
            stored.save(tagged, exif=exif)
            with Image.open(tagged) as im:
                ImageOps.exif_transpose(im).save(upright)
            requests.append(("image.analyze.compare@1", {"reference": upright}))
        requests += [(f"image.{name}@1", {}) for name in ("filter.denoise", "filter.edge-detect", "geometry.perspective")]
        responses = self.call(*({"method": "invoke", "params": {
            "capability": cap, "settings": settings, "output_dir": tempfile.mkdtemp(dir=self.tmp),
            "inputs": {"image": {"path": os.path.join(self.tmp, f"tagged{min(i, 8)}.png"), "format": "png"}},
        }} for i, (cap, settings) in enumerate(requests, start=1)))
        for orientation, response in enumerate(responses[:8], start=1):
            with self.subTest(orientation=orientation):
                self.assertTrue(response["result"]["outputs"]["report"]["props"]["identical"])
        for (cap, _), response in zip(requests[8:], responses[8:]):
            with self.subTest(cap=cap):
                props = response["result"]["outputs"]["image"]["props"]
                self.assertEqual((props["width"], props["height"]), (32, 48))

    def test_filters_keep_the_colour_profile(self):
        rgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        cmyk = rgb[:16] + b"CMYK" + rgb[20:]
        for mode, icc, expected in (("RGB", rgb, rgb), ("RGBA", rgb, rgb), ("CMYK", cmyk, None), ("RGB", None, None)):
            path = os.path.join(self.tmp, "photo.tiff")
            Image.new(mode, (32, 32), (200, 40, 40, 128)[:len(mode)]).save(path, icc_profile=icc)
            for capability in ("image.filter.denoise@1", "image.geometry.perspective@1"):
                with self.subTest(mode=mode, tagged=bool(icc), capability=capability):
                    out = self.invoke(capability, path=path)["result"]["outputs"]["image"]["path"]
                    with Image.open(out) as im:
                        self.assertEqual(im.info.get("icc_profile"), expected)

    def test_cmyk_jpeg_is_not_read_as_transparent(self):
        path = os.path.join(self.tmp, "cmyk.jpg")
        Image.new("RGB", (32, 32), (200, 40, 40)).convert("CMYK").save(path)
        out = self.invoke("image.filter.denoise@1", path=path)["result"]["outputs"]["image"]["path"]
        with Image.open(out) as im:
            self.assertEqual(im.mode, "RGB")
            red, green, blue = im.getpixel((16, 16))
        self.assertGreater(red, 150)
        self.assertLess(max(green, blue), 90)

    def test_compare_sees_the_shape_of_transparent_logos(self):
        def logo(name, shape, hidden=0):
            image = Image.new("RGBA", (32, 32), (hidden, hidden, hidden, 0))
            getattr(ImageDraw.Draw(image), shape)((4, 4, 27, 27), fill=(0, 0, 0, 255))
            path = os.path.join(self.tmp, f"{name}.png")
            image.save(path)
            return path

        def identical(a, b):
            out = self.invoke("image.analyze.compare@1", {"reference": b}, a)
            return out["result"]["outputs"]["report"]["props"]["identical"]

        square = logo("square", "rectangle")
        self.assertFalse(identical(square, logo("circle", "ellipse")))
        self.assertTrue(identical(square, logo("hidden", "rectangle", hidden=255)))

        def palette(name, shape):
            image = Image.new("P", (32, 32))
            image.putpalette([0] * 6)
            getattr(ImageDraw.Draw(image), shape)((4, 4, 27, 27), fill=1)
            path = os.path.join(self.tmp, f"{name}.png")
            image.save(path, transparency=0)
            return path

        self.assertFalse(identical(palette("p-square", "rectangle"), palette("p-circle", "ellipse")))

    def test_compare_preserves_png_transparent_colors(self):
        plain = os.path.join(self.tmp, "plain.png")
        clear = os.path.join(self.tmp, "clear.png")
        cases = [("RGB", 8, (3, 5, 7), (3, 5, 7)), ("1", 1, 255, 1),
                 ("L", 2, 85, 1), ("L", 4, 17, 1), ("L", 8, 1, 1),
                 ("I;16", 16, 32768, 32768)]
        for mode, bits, color, key in cases:
            with self.subTest(mode=mode, bits=bits):
                image = Image.new(mode, (16, 16), color)
                image.save(plain, bits=bits)
                image.save(clear, bits=bits, transparency=key)
                out = self.invoke("image.analyze.compare@1", {"reference": clear}, plain)
                self.assertFalse(out["result"]["outputs"]["report"]["props"]["identical"])

    def pictures(self, *jobs):
        """The result of each (capability, settings, path), all from one run of the tool."""
        replies = self.call(*({"method": "invoke", "params": {
            "capability": cap, "settings": settings, "inputs": {"image": {"path": path}},
            "output_dir": tempfile.mkdtemp(dir=self.tmp)}} for cap, settings, path in jobs))
        return [Image.open(reply["result"]["outputs"]["image"]["path"]).copy() for reply in replies]

    def cutout(self, hidden, name="cutout.png"):
        """A yellow disc whose fully transparent surroundings store another colour."""
        image = Image.new("RGBA", (90, 90), (*hidden, 0))
        ImageDraw.Draw(image).ellipse((20, 20, 70, 70), fill=(255, 220, 0, 255))
        path = os.path.join(self.tmp, name)
        image.save(path)
        return path

    def test_hidden_colours_do_not_stain_the_edges(self):
        cases = [("image.geometry.perspective@1", {"corners": "4.3,3;83,6;87,86;2,81"})]
        cases += [("image.filter.denoise@1", {"method": m, "strength": 0.3}) for m in ("tv", "bilateral", "wavelet", "nl-means")]
        jobs = [(cap, settings, self.cutout(hidden, f"{hidden[2]}.png"))
                for cap, settings in cases for hidden in ((0, 0, 0), (0, 0, 255))]
        for job, result in zip(jobs, self.pictures(*jobs)):
            with self.subTest(job=job):
                pixels = result.convert("RGBA").tobytes()
                seen = [pixels[i:i + 4] for i in range(0, len(pixels), 4) if pixels[i + 3] > 20]
                self.assertGreater(len(seen), 1000)
                self.assertGreater(min(p[0] for p in seen), 235)
                self.assertLess(max(p[2] for p in seen), 20)

    def test_analysis_and_edges_ignore_hidden_colours(self):
        ghost = Image.new("RGBA", (90, 90), (255, 255, 255, 0))
        ImageDraw.Draw(ghost).rectangle((20, 20, 60, 60), fill=(0, 0, 0, 0))
        path = os.path.join(self.tmp, "ghost.png")
        ghost.save(path)
        for method in ("canny", "sobel"):
            with self.subTest(method=method):
                nothing, black, blue = self.pictures(*(("image.filter.edge-detect@1", {"method": method}, p) for p in (
                    path, self.cutout((0, 0, 0), "black.png"), self.cutout((0, 0, 255), "blue.png"))))
                self.assertIsNone(nothing.getbbox())
                self.assertEqual(black.tobytes(), blue.tobytes())
                left, top, right, bottom = black.getbbox()      # the outline of the disc itself
                self.assertTrue(17 <= left <= 21 and 17 <= top <= 21 and 69 <= right <= 73 and 69 <= bottom <= 73)
        scores = {self.invoke("image.analyze.sharpness@1", {}, self.cutout(hidden))["result"]["outputs"]["report"]
                  ["props"]["blur_score"] for hidden in ((0, 0, 0), (0, 0, 255), (255, 220, 0))}
        self.assertEqual(len(scores), 1)

    def test_transparent_gap_has_no_colour_edge(self):
        image = Image.new("RGBA", (100, 32))
        image.paste("black", (0, 0, 10, 32))
        image.paste("white", (90, 0, 100, 32))
        path = os.path.join(self.tmp, "gap.png")
        image.save(path)
        for method in ("sobel", "canny"):
            with self.subTest(method=method):
                edges, = self.pictures(("image.filter.edge-detect@1", {"method": method}, path))
                self.assertIsNone(edges.crop((20, 0, 80, 32)).getbbox())
                self.assertIsNotNone(edges.crop((5, 0, 15, 32)).getbbox())

    def test_animations_and_pages_are_read_by_their_first_picture(self):
        with Image.open(IMG) as im:
            first = im.convert("RGB").resize((72, 48))
        other = Image.new("RGB", first.size, (255, 0, 0))
        single = os.path.join(self.tmp, "single.png")
        first.save(single)
        want = self.invoke("image.analyze.sharpness@1", {}, single)["result"]["outputs"]["report"]["props"]
        for ext in ("png", "tiff", "webp", "gif"):
            with self.subTest(ext=ext):
                path = os.path.join(self.tmp, f"several.{ext}")
                options = {"lossless": True} if ext == "webp" else {}
                first.save(path, save_all=True, append_images=[other, other.rotate(90)], **options)
                got = self.invoke("image.analyze.sharpness@1", {}, path)["result"]["outputs"]["report"]["props"]
                self.assertAlmostEqual(got["blur_score"], want["blur_score"], delta=0.05)
                denoised = self.pictures(("image.filter.denoise@1", {"strength": 0.02}, path))[0].convert("RGB")
                self.assertEqual(denoised.size, first.size)
                self.assertLess(max(ImageStat.Stat(ImageChops.difference(denoised, first)).mean), 12)

    def test_flat_image_reports_finite_blur_score(self):
        path = os.path.join(self.tmp, "flat.png")
        Image.new("RGB", (32, 32)).save(path)
        report = self.invoke("image.analyze.sharpness@1", path=path)["result"]["outputs"]["report"]
        json.dumps(report["props"], allow_nan=False)
        self.assertEqual(report["props"]["assessment"], "blurry")

    def test_perspective_warps_alpha_with_image(self):
        path = os.path.join(self.tmp, "gray.png")
        Image.new("LA", (16, 16), (200, 128)).save(path)
        out = self.invoke("image.geometry.perspective@1", {"width": 10}, path)["result"]["outputs"]["image"]
        with Image.open(out["path"]) as image:
            self.assertEqual(image.getpixel((4, 4)), (200, 200, 200, 128))

    def test_compare_handles_one_and_two_pixel_images(self):
        path = os.path.join(self.tmp, "tiny.png")
        for size in ((1, 1), (2, 2), (20, 2)):
            with self.subTest(size=size):
                Image.new("RGB", size, "red").save(path)
                props = self.invoke("image.analyze.compare@1", path=path)["result"]["outputs"]["report"]["props"]
                self.assertEqual((props["ssim"], props["identical"]), (1.0, True))

    def test_pictures_of_different_sizes_are_not_identical(self):
        paths = [os.path.join(self.tmp, f"{name}.png") for name in ("small", "large", "copy")]
        for path, size in zip(paths, ((10, 10), (100, 40), (10, 10))):
            Image.new("RGB", size, "white").save(path)
        for reference, identical in ((paths[1], False), (paths[2], True)):
            report = self.invoke("image.analyze.compare@1", {"reference": reference}, paths[0])["result"]["outputs"]["report"]
            with open(report["path"], encoding="utf-8") as f:
                self.assertIs(json.load(f)["identical"], identical)
            self.assertEqual((report["props"]["identical"], report["props"]["ssim"]), (identical, 1.0))


if __name__ == "__main__":
    unittest.main()
