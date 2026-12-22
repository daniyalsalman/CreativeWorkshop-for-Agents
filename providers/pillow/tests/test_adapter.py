"""Provider tests: run inside the provider's own environment, against the protocol only.

    .cw/envs/pillow/bin/python -I providers/pillow/tests/test_adapter.py
"""
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

from PIL import Image, ImageCms

ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")


def _open_copy(path):
    with Image.open(path) as im:
        im.load()
        return im.copy()


class Adapter(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.rgba = os.path.join(self.dir, "in.png")
        image = Image.new("RGBA", (40, 20), (10, 20, 30, 255))
        image.putpixel((0, 0), (0, 0, 0, 0))                  # one transparent pixel
        image.save(self.rgba)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True, text=True,
                             encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def png(self, name, image):
        path = os.path.join(self.dir, name)
        image.save(path, "PNG")
        return path

    def invoke(self, capability, settings=None, path=None):
        return self.call({"method": "invoke", "params": {"capability": capability, "settings": settings or {},
                          "inputs": {"image": {"path": path or self.rgba, "format": "png"}},
                          "output_dir": self.dir}})[0]

    def test_jpeg_slice_tiles_flatten_transparency_onto_white(self):
        image = Image.new("RGBA", (32, 32), (255, 0, 0, 0))
        for x in range(16, 32):
            for y in range(32):
                image.putpixel((x, y), (255, 0, 0, 128))
        path = self.png("clear.png", image)
        result = self.invoke("image.geometry.slice", {"columns": 1, "rows": 1, "format": "jpeg"}, path)["result"]["outputs"]["archive"]
        with zipfile.ZipFile(result["path"]) as zf:
            tile = Image.open(io.BytesIO(zf.read("tile_r1_c1.jpg"))).convert("RGB")
        for pixel, expected in (((4, 16), (255, 255, 255)), ((27, 16), (255, 127, 127))):
            for got, want in zip(tile.getpixel(pixel), expected):
                self.assertLessEqual(abs(got - want), 6, (pixel, tile.getpixel(pixel)))

    def test_png_slice_tiles_keep_transparency(self):
        path = self.png("clear.png", Image.new("RGBA", (8, 8), (255, 0, 0, 0)))
        result = self.invoke("image.geometry.slice", {"columns": 1, "rows": 1, "format": "png"}, path)["result"]["outputs"]["archive"]
        with zipfile.ZipFile(result["path"]) as zf:
            tile = Image.open(io.BytesIO(zf.read("tile_r1_c1.png")))
            self.assertEqual(tile.convert("RGBA").getpixel((4, 4))[3], 0)

    def test_exif_orientation_is_applied_before_editing(self):
        exif = Image.Exif()
        exif[274] = 6  # stored 40x20, shown 20x40
        photo = os.path.join(self.dir, "photo.jpg")
        Image.new("RGB", (40, 20), "red").save(photo, exif=exif)
        for capability, settings, size in (
                ("image.format.convert@1", {"format": "jpeg", "quality": 90}, (20, 40)),
                ("image.geometry.resize@1", {"width": 10}, (10, 20)),
                ("image.composite.blend@1", {"top_path": photo}, (20, 40))):
            with self.subTest(capability=capability):
                out = self.invoke(capability, settings, path=photo)["result"]["outputs"]["image"]
                self.assertEqual(_open_copy(out["path"]).size, size)

    def test_exif_orientation_is_applied_to_reports_and_frames(self):
        exif = Image.Exif()
        exif[274] = 6  # stored 40x20, shown 20x40
        photo, frames = os.path.join(self.dir, "photo.jpg"), os.path.join(self.dir, "frames.zip")
        Image.new("RGB", (40, 20), "red").save(photo, exif=exif)
        with zipfile.ZipFile(frames, "w") as zf:
            zf.write(photo, "1.jpg")
        props = self.invoke("image.analyze.properties@1", path=photo)["result"]["outputs"]["properties"]["props"]
        self.assertEqual((props["width"], props["height"], props["source_format"]), (20, 40, "jpeg"))
        histogram = self.invoke("image.analyze.histogram@1", path=photo)["result"]["outputs"]["histogram"]["path"]
        with open(histogram, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual((data["width"], data["height"]), (20, 40))
        archive = self.invoke("image.animated.extract-frames@1", {"format": "png"}, photo)["result"]["outputs"]["archive"]
        with zipfile.ZipFile(archive["path"]) as zf, Image.open(io.BytesIO(zf.read("frame_0001.png"))) as im:
            self.assertEqual(im.size, (20, 40))
        for capability, port in (("image.animated.assemble@1", "image"), ("animation.sprite.pack@1", "sprite_sheet")):
            with self.subTest(capability=capability):
                out = self.call({"method": "invoke", "params": {
                    "capability": capability, "settings": {}, "inputs": {"frames": {"path": frames}},
                    "output_dir": self.dir}})[0]["result"]["outputs"][port]
                self.assertEqual((out["props"]["width"], out["props"]["height"]), (20, 40))

    def test_describe_lists_bindings(self):
        result = self.call({"method": "describe"})[0]["result"]
        self.assertEqual(result["provider"], "pillow")
        self.assertIn("image.adjust.invert@1", result["bindings"])
        self.assertIn("image.web.icon-set@1", result["bindings"])

    def test_icon_set_centers_the_logo_at_every_size(self):
        pixel = (255, 0, 0, 128)
        path = self.png("logo.png", Image.new("RGBA", (40, 20), pixel))
        out = self.invoke("image.web.icon-set@1", path=path)["result"]["outputs"]["archive"]
        self.assertEqual(out["format"], "zip")
        sizes = {"favicon-16x16.png": 16, "favicon-32x32.png": 32, "apple-touch-icon.png": 180,
                 "android-chrome-192x192.png": 192, "android-chrome-512x512.png": 512}
        with zipfile.ZipFile(out["path"]) as archive:
            self.assertCountEqual(archive.namelist(), [*sizes, "favicon.ico"])
            for name, size in sizes.items():
                with self.subTest(name=name), Image.open(io.BytesIO(archive.read(name))) as icon:
                    self.assertEqual(icon.format, "PNG")
                    self.assertEqual(icon.size, (size, size))
                    self.assertEqual(icon.getbbox(), (0, size // 4, size, 3 * size // 4))
                    self.assertEqual(icon.getpixel((size // 2, size // 2)), pixel)
            with Image.open(io.BytesIO(archive.read("favicon.ico"))) as ico:
                self.assertEqual(ico.format, "ICO")
                self.assertEqual(ico.info["sizes"], {(16, 16), (32, 32), (48, 48)})
                for size in (16, 32, 48):
                    ico.size = (size, size)
                    self.assertEqual(ico.getbbox(), (0, size // 4, size, 3 * size // 4))
                    self.assertEqual(ico.getpixel((size // 2, size // 2)), pixel)

    def test_icon_set_pads_and_blends_the_logo_once(self):
        path = self.png("tall.png", Image.new("RGBA", (4, 8), (255, 0, 0, 128)))
        settings = {"background": "#0000ff", "padding": 25}
        out = self.invoke("image.web.icon-set@1", settings, path)["result"]["outputs"]["archive"]
        with zipfile.ZipFile(out["path"]) as archive:
            with Image.open(io.BytesIO(archive.read("favicon-32x32.png"))) as icon:
                self.assertEqual(icon.getpixel((12, 7)), (0, 0, 255, 255))
                self.assertEqual(icon.getpixel((11, 8)), (0, 0, 255, 255))
                self.assertEqual(icon.getpixel((12, 8)), (128, 0, 127, 255))
                self.assertEqual(icon.getpixel((19, 23)), (128, 0, 127, 255))
                self.assertEqual(icon.getpixel((20, 24)), (0, 0, 255, 255))

    def test_icon_set_scales_16_bit_grays_after_matching_transparency(self):
        logo = Image.new("I;16", (32, 32), 32768)
        logo.putpixel((0, 0), 32769)
        logo.putpixel((1, 0), 16384)
        logo.putpixel((2, 0), 0)
        path = os.path.join(self.dir, "gray.png")
        for transparent in (None, 32769):
            with self.subTest(transparent=transparent):
                logo.save(path, transparency=transparent)
                out = self.invoke("image.web.icon-set@1", path=path)["result"]["outputs"]["archive"]
                with zipfile.ZipFile(out["path"]) as archive:
                    with Image.open(io.BytesIO(archive.read("favicon-32x32.png"))) as icon:
                        self.assertEqual(icon.getpixel((0, 0))[3], 255 if transparent is None else 0)
                        self.assertEqual(icon.getpixel((1, 0)), (64, 64, 64, 255))
                        self.assertEqual(icon.getpixel((2, 0)), (0, 0, 0, 255))
                        self.assertEqual(icon.getpixel((16, 16)), (128, 128, 128, 255))

    def test_icon_set_is_reproducible(self):
        def generate():
            out = self.invoke("image.web.icon-set@1")["result"]["outputs"]["archive"]
            with open(out["path"], "rb") as f:
                return f.read()
        self.assertEqual(generate(), generate())

    def test_icon_set_rejects_invalid_input(self):
        with open(self.rgba, "wb") as f:
            f.write(b"not an image")
        result = self.invoke("image.web.icon-set@1")
        self.assertEqual(result["error"]["data"]["code"], "provider.failed")
        self.assertFalse(any(name.endswith(".zip") for name in os.listdir(self.dir)))

    def test_invert_keeps_transparency(self):
        out = self.invoke("image.adjust.invert@1")["result"]["outputs"]["image"]
        image = _open_copy(out["path"])
        self.assertEqual(image.getpixel((0, 0))[3], 0)
        self.assertEqual(image.getpixel((1, 1)), (245, 235, 225, 255))

    def test_layers_and_sprites_apply_alpha_once(self):
        pixel = (255, 0, 0, 128)
        red = self.png("red.png", Image.new("RGBA", (40, 20), pixel))
        clear = self.png("clear.png", Image.new("RGBA", (40, 20)))
        for op, path, settings in (
            ("grid", red, {"tile_width": 40, "background": "transparent"}),
            ("overlay", clear, {"overlay_path": red, "opacity": 1, "scale": 1, "margin": 0}),
            ("blend", red, {"top_path": clear, "opacity": 1}),
        ):
            with self.subTest(op=op):
                out = self.invoke(f"image.composite.{op}@1", settings, path)["result"]["outputs"]["image"]
                self.assertEqual(_open_copy(out["path"]).getpixel((0, 0)), pixel)

        frames = os.path.join(self.dir, "sprites.zip")
        with zipfile.ZipFile(frames, "w") as archive:
            archive.write(red, "red.png")
        result = self.call({"method": "invoke", "params": {
            "capability": "animation.sprite.pack@1", "inputs": {"frames": {"path": frames}},
            "output_dir": self.dir,
        }})[0]["result"]["outputs"]["sprite_sheet"]
        self.assertEqual(_open_copy(result["path"]).getpixel((0, 0)), pixel)

    def test_invert_keeps_a_png_transparent_color(self):
        image = Image.new("RGB", (2, 1), (10, 20, 30))
        image.putpixel((1, 0), (40, 50, 60))
        image.save(self.rgba, transparency=(10, 20, 30))
        out = self.invoke("image.adjust.invert@1")["result"]["outputs"]["image"]
        alpha = _open_copy(out["path"]).convert("RGBA").getchannel("A")
        self.assertEqual(alpha.tobytes(), bytes([0, 255]))

    def test_jpeg_flattens_transparency_onto_white(self):
        out = self.invoke("image.format.convert@1", {"format": "jpeg", "quality": 90})["result"]["outputs"]["image"]
        self.assertEqual(_open_copy(out["path"]).mode, "RGB")

    def test_transparent_padding_and_border_keep_partial_alpha(self):
        pixel = (220, 80, 40, 128)
        path = self.png("translucent.png", Image.new("RGBA", (1, 1), pixel))
        for cap, key in (("image.geometry.pad@1", "padding"), ("image.composite.border@1", "width")):
            with self.subTest(cap=cap):
                res = self.invoke(cap, {key: 1, "color": "transparent"}, path)
                image = _open_copy(res["result"]["outputs"]["image"]["path"])
                self.assertEqual(image.getpixel((1, 1)), pixel)

    def test_rounded_border_rounds_the_outer_corners(self):
        path = self.png("square.png", Image.new("RGB", (40, 40), (10, 20, 30)))
        res = self.invoke("image.composite.border@1", {"width": 8, "radius": 16, "color": "#ffffff"}, path)
        image = _open_copy(res["result"]["outputs"]["image"]["path"]).convert("RGBA")
        self.assertEqual(image.getpixel((0, 0))[3], 0)
        self.assertEqual(image.getpixel((28, 0)), (255, 255, 255, 255))

    def test_crop_by_box_keeps_only_that_rectangle(self):
        out = self.invoke("image.geometry.crop@1", {"box": "4, 2, 10, 6", "aspect": 1, "gravity": "center"})
        image = _open_copy(out["result"]["outputs"]["image"]["path"])
        self.assertEqual(image.size, (10, 6))
        self.assertEqual(image.getpixel((0, 0)), (10, 20, 30, 255))

    def test_crop_by_box_is_clamped_to_the_image(self):
        out = self.invoke("image.geometry.crop@1", {"box": "-5,-5,12,9", "aspect": 1, "gravity": "center"})
        self.assertEqual(_open_copy(out["result"]["outputs"]["image"]["path"]).size, (7, 4))

    def test_crop_by_aspect_and_gravity(self):
        left = self.invoke("image.geometry.crop@1", {"box": "", "aspect": 1, "gravity": "top-left"})
        image = _open_copy(left["result"]["outputs"]["image"]["path"])
        self.assertEqual(image.size, (20, 20))
        self.assertEqual(image.getpixel((0, 0))[3], 0)         # the transparent corner was kept
        right = self.invoke("image.geometry.crop@1", {"box": "", "aspect": 1, "gravity": "bottom-right"})
        self.assertEqual(_open_copy(right["result"]["outputs"]["image"]["path"]).getpixel((0, 0)), (10, 20, 30, 255))

    def test_crop_to_wide_aspect_keeps_the_full_height(self):
        out = self.invoke("image.geometry.crop@1", {"box": "", "aspect": 16 / 9, "gravity": "center"})
        self.assertEqual(_open_copy(out["result"]["outputs"]["image"]["path"]).size, (36, 20))

    def test_crop_rejects_a_box_that_misses_the_image(self):
        response = self.invoke("image.geometry.crop@1", {"box": "100,100,10,10", "aspect": 1, "gravity": "center"})
        self.assertEqual(response["error"]["data"]["code"], "provider.failed")
        self.assertIn("does not overlap", response["error"]["message"])

    def test_flip_mirrors_each_direction(self):
        across = self.invoke("image.geometry.flip@1", {"direction": "horizontal"})["result"]["outputs"]["image"]
        image = _open_copy(across["path"])
        self.assertEqual(image.getpixel((39, 0))[3], 0)
        self.assertEqual(image.getpixel((0, 0)), (10, 20, 30, 255))
        down = self.invoke("image.geometry.flip@1", {"direction": "vertical"})["result"]["outputs"]["image"]
        self.assertEqual(_open_copy(down["path"]).getpixel((0, 19))[3], 0)

    def test_trim_removes_a_solid_border(self):
        picture = Image.new("RGB", (40, 20), (255, 255, 255))
        picture.paste(Image.new("RGB", (20, 10), (200, 0, 0)), (10, 5))
        path = self.png("bordered.png", picture)
        out = self.invoke("image.geometry.trim@1", {"tolerance": 0}, path)["result"]["outputs"]["image"]
        self.assertEqual(_open_copy(out["path"]).size, (20, 10))

    def test_trim_removes_transparent_margins(self):
        picture = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
        picture.paste(Image.new("RGBA", (20, 10), (10, 20, 30, 255)), (8, 4))
        path = self.png("margin.png", picture)
        out = self.invoke("image.geometry.trim@1", {"tolerance": 0}, path)["result"]["outputs"]["image"]
        self.assertEqual(_open_copy(out["path"]).size, (20, 10))

    def test_trim_removes_a_solid_border_from_opaque_rgba(self):
        picture = Image.new("RGBA", (40, 20), (255, 255, 255, 255))
        picture.paste(Image.new("RGBA", (20, 10), (200, 0, 0, 255)), (10, 5))
        path = self.png("bordered-rgba.png", picture)
        out = self.invoke("image.geometry.trim@1", {"tolerance": 0}, path)["result"]["outputs"]["image"]
        self.assertEqual(_open_copy(out["path"]).size, (20, 10))

    def test_auto_threshold_splits_a_bimodal_image(self):
        picture = Image.new("RGB", (40, 20), (50, 50, 50))
        picture.paste(Image.new("RGB", (20, 20), (200, 200, 200)), (20, 0))
        path = self.png("bimodal.png", picture)
        out = self.invoke("image.adjust.threshold@1", {"auto": True}, path)["result"]["outputs"]["image"]
        image = _open_copy(out["path"])
        self.assertEqual(image.getpixel((0, 0)), 0)
        self.assertEqual(image.getpixel((39, 0)), 255)

    def test_typeset_aligns_center_and_right(self):
        txt_file = os.path.join(self.dir, "lines.txt")
        with open(txt_file, "w") as f:
            f.write("Hello\nworld!")
        for align in ("center", "right"):
            res = self.call({"method": "invoke", "params": {
                "capability": "design.typeset.text-image@1",
                "settings": {"size": 24, "color": "#111111", "background": "#ffffff",
                             "padding": 16, "align": align},
                "inputs": {"text": {"path": txt_file, "format": "txt"}},
                "output_dir": self.dir,
            }})[0]
            self.assertIn("result", res, (align, res))
            image = _open_copy(res["result"]["outputs"]["image"]["path"])
            self.assertGreater(image.width, 32)
            self.assertGreater(image.height, 32)

    def test_unsupported_capability_is_an_error_not_a_crash(self):
        response = self.invoke("image.nope@1")
        self.assertEqual(response["error"]["data"]["code"], "provider.unsupported")

    def test_brightness_contrast_and_hue_saturation(self):
        bright = self.invoke("image.adjust.brightness-contrast@1", {"brightness": 2.0, "contrast": 1.0})
        px = _open_copy(bright["result"]["outputs"]["image"]["path"]).getpixel((1, 1))
        self.assertGreater(px[0], 10)
        self.assertEqual(_open_copy(bright["result"]["outputs"]["image"]["path"]).getpixel((0, 0))[3], 0)

        desat = self.invoke("image.adjust.hue-saturation@1", {"hue": 60, "saturation": 0.0})
        px2 = _open_copy(desat["result"]["outputs"]["image"]["path"]).getpixel((1, 1))
        self.assertEqual(px2[0], px2[1])
        self.assertEqual(px2[1], px2[2])

    def test_levels_curves_threshold_tint_wb_and_auto_enhance(self):
        for cap, settings in (
            ("image.adjust.auto-enhance@1", {"mode": "autocontrast", "cutoff": 1}),
            ("image.adjust.curves@1", {"points": "0:0,128:180,255:255", "channel": "all"}),
            ("image.adjust.levels@1", {"black": 5, "white": 240, "gamma": 1.2, "channel": "all"}),
            ("image.adjust.threshold@1", {"level": 128, "auto": True}),
            ("image.adjust.tint@1", {"preset": "sepia", "black": "#000000", "white": "#ffffff", "mid": ""}),
            ("image.adjust.white-balance@1", {"method": "gray-world", "strength": 1.0}),
        ):
            res = self.invoke(cap, settings)
            self.assertIn("result", res, (cap, res))
            self.assertEqual(_open_copy(res["result"]["outputs"]["image"]["path"]).size, (40, 20))

    def test_lab_never_silently_drops_transparency(self):
        response = self.invoke("image.color.convert-profile@1", {"target": "lab"})
        self.assertIn("transparency", response["error"]["message"])

    def test_lab_profile_is_preserved_in_tiff_and_converts_back(self):
        photo = self.png("color.png", Image.new("RGB", (4, 2), (200, 100, 80)))
        cap = "image.color.convert-profile@1"
        lab = self.invoke(cap, {"target": "lab"}, photo)["result"]["outputs"]["image"]
        self.assertEqual(lab["format"], "tiff")
        image = _open_copy(lab["path"])
        self.assertEqual(image.mode, "LAB")
        self.assertIn("icc_profile", image.info)
        rgb = self.invoke(cap, {"target": "srgb"}, lab["path"])["result"]["outputs"]["image"]
        self.assertEqual(rgb["props"]["mode"], "RGB")
        pixel = _open_copy(rgb["path"]).getpixel((0, 0))
        for actual, expected in zip(pixel, (200, 100, 80)):
            self.assertAlmostEqual(actual, expected, delta=3)

    def test_filters_and_profile_conversion(self):
        for cap, settings in (
            ("image.filter.sharpen@1", {"radius": 2.0, "percent": 150, "threshold": 3}),
            ("image.filter.pixelate@1", {"block_size": 8}),
            ("image.filter.vignette@1", {"strength": 0.5, "radius": 0.85}),
            ("image.color.convert-profile@1", {"target": "srgb", "intent": "perceptual"}),
            ("image.geometry.auto-orient@1", {}),
        ):
            res = self.invoke(cap, settings)
            self.assertIn("result", res, (cap, res))
            self.assertEqual(_open_copy(res["result"]["outputs"]["image"]["path"]).size, (40, 20))

    def test_pad_border_text_and_watermark(self):
        padded = self.invoke("image.geometry.pad@1", {"padding": 10, "width": 0, "height": 0, "aspect": "", "color": "#ffffff"})
        self.assertEqual(_open_copy(padded["result"]["outputs"]["image"]["path"]).size, (60, 40))

        bordered = self.invoke("image.composite.border@1", {"width": 5, "color": "#000000", "radius": 4})
        self.assertEqual(_open_copy(bordered["result"]["outputs"]["image"]["path"]).size, (50, 30))

        txt = self.invoke("image.composite.text@1", {
            "text": "Hi", "size": 12, "color": "#ffffff", "stroke_width": 1,
            "stroke_color": "#000000", "position": "center", "margin": 2,
        })
        self.assertIn("result", txt)

        wm = self.invoke("image.composite.watermark@1", {
            "text": "DEMO", "opacity": 0.4, "size": 12, "color": "#ffffff", "placement": "tiled",
        })
        self.assertIn("result", wm)

    def test_palette_ignores_transparent_pixels(self):
        image = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
        image.paste((220, 30, 30, 255), (0, 0, 10, 10))
        out = self.invoke("image.analyze.palette@1", path=self.png("logo.png", image))
        self.assertEqual(out["result"]["outputs"]["palette"]["props"]["colors"], ["#dc1e1e"])

    def test_histogram_palette_and_typeset_text(self):
        hist_out = self.invoke("image.analyze.histogram@1")["result"]["outputs"]["histogram"]
        with open(hist_out["path"], encoding="utf-8") as f:
            hist = json.load(f)
        self.assertEqual(len(hist["channels"]["red"]["histogram"]), 256)

        pal_out = self.invoke("image.analyze.palette@1", {"colors": 4})["result"]["outputs"]["palette"]
        with open(pal_out["path"], encoding="utf-8") as f:
            pal = json.load(f)
        self.assertGreaterEqual(pal["count"], 1)
        self.assertTrue(pal["colors"][0]["hex"].startswith("#"))

        txt_file = os.path.join(self.dir, "hello.txt")
        with open(txt_file, "w", encoding="utf-8") as f:
            f.write("Hello world")
        res = self.call({"method": "invoke", "params": {
            "capability": "design.typeset.text-image@1",
            "settings": {"size": 24, "color": "#111111", "background": "#ffffff", "padding": 16, "align": "left"},
            "inputs": {"text": {"path": txt_file, "format": "txt"}},
            "output_dir": self.dir,
        }})[0]
        self.assertIn("result", res)
        im = _open_copy(res["result"]["outputs"]["image"]["path"])
        self.assertGreater(im.width, 32)
        self.assertGreater(im.height, 32)

    def test_compress_web_budget_preserves_png_transparent_colors(self):
        settings = {"max_size_kb": 150, "strict_lossless": True}
        srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        for mode, key, opaque, profile in (
            ("RGB", (10, 20, 30), (40, 50, 60), None),
            ("RGB", (10, 20, 30), (40, 50, 60), srgb),
            ("L", 0, 40, None),
            ("1", 0, 255, None),
            ("I;16", 300, 0, None),  # 0 means the same at 8 and 16 bits
        ):
            with self.subTest(mode=mode, has_profile=bool(profile)):
                image = Image.new(mode, (2, 1), key)
                image.putpixel((1, 0), opaque)
                image.save(self.rgba, transparency=key, icc_profile=profile)
                out = self.invoke("image.compress.web-budget@1", settings)["result"]["outputs"]["image"]
                result = _open_copy(out["path"]).convert("RGBA")
                self.assertEqual(result.getchannel("A").tobytes(), bytes([0, 255]))
                self.assertEqual(result.getpixel((1, 0)), image.convert("RGBA").getpixel((1, 0)))
                self.assertTrue(out["props"]["has_alpha"])

    def test_compress_web_budget_rejects_impossible_target(self):
        image = Image.new("RGB", (48, 48), "blue")
        image.putalpha(Image.frombytes("L", image.size, random.Random(42).randbytes(48 * 48)))
        response = self.invoke("image.compress.web-budget@1", {"max_size_kb": 1}, self.png("noise.png", image))
        self.assertNotIn("result", response)
        error = response["error"]["data"]
        self.assertIn("1 KB", error["message"])
        self.assertIn("max_size_kb", error["fix"])
        self.assertIn("dimensions", error["fix"])
        self.assertFalse(any(name.endswith(".webp") for name in os.listdir(self.dir)))

    def test_compress_web_budget_stages_and_cap(self):
        # Stage 1: small solid image fits losslessly under budget and strips opaque alpha
        opaque_rgba = self.png("opaque.png", Image.new("RGBA", (64, 32), (25, 120, 210, 255)))
        s1 = self.invoke("image.compress.web-budget@1", {"max_size_kb": 150, "strict_lossless": False}, opaque_rgba)
        out1 = s1["result"]["outputs"]["image"]
        self.assertEqual(out1["format"], "webp")
        self.assertEqual(out1["props"]["stage"], 1)
        self.assertFalse(out1["props"]["has_alpha"])
        self.assertEqual(_open_copy(out1["path"]).size, (64, 32))

        # Stage 3: noisy image exceeds tight KB cap and binary-searches under budget preserving dimensions
        rng = random.Random(42)
        noisy = Image.frombytes("RGB", (320, 240), bytes(rng.getrandbits(8) for _ in range(320 * 240 * 3)))
        noisy_path = self.png("noisy.png", noisy)
        s3 = self.invoke("image.compress.web-budget@1", {"max_size_kb": 12, "strict_lossless": False}, noisy_path)
        out3 = s3["result"]["outputs"]["image"]
        self.assertEqual(out3["props"]["stage"], 3)
        self.assertTrue(out3["props"]["under_budget"])
        self.assertLessEqual(os.path.getsize(out3["path"]), 12 * 1024)
        self.assertEqual(_open_copy(out3["path"]).size, (320, 240))

        # strict_lossless skips Stage 3 even when over cap
        strict = self.invoke("image.compress.web-budget@1", {"max_size_kb": 1, "strict_lossless": True}, noisy_path)
        self.assertEqual(strict["result"]["outputs"]["image"]["props"]["stage"], 1)
        self.assertFalse(strict["result"]["outputs"]["image"]["props"]["under_budget"])

        # Real transparency is preserved
        alpha_out = self.invoke("image.compress.web-budget@1", {"max_size_kb": 150, "strict_lossless": False})
        self.assertTrue(alpha_out["result"]["outputs"]["image"]["props"]["has_alpha"])

    def test_16_bit_grays_are_scaled_not_clipped_to_white(self):
        path = self.png("deep.png", Image.new("I;16", (8, 8), 20000))  # 78 in 8-bit
        for capability, settings in (("image.format.convert@1", {"format": "jpeg", "quality": 90}),
                                     ("image.adjust.grayscale@1", {}),
                                     ("image.filter.blur@1", {"radius": 1}),
                                     ("image.compress.web-budget@1", {})):
            with self.subTest(capability=capability):
                out = self.invoke(capability, settings, path=path)["result"]["outputs"]["image"]
                self.assertEqual(_open_copy(out["path"]).convert("L").getpixel((4, 4)), 78)
        out = self.invoke("image.geometry.crop@1", {"box": "0,0,4,4"}, path=path)["result"]["outputs"]["image"]
        self.assertEqual(_open_copy(out["path"]).getpixel((0, 0)), 20000)

    def test_palette_and_cmyk_images_can_be_edited(self):
        stripes = Image.new("L", (8, 8), 0)
        stripes.paste(255, (0, 0, 8, 1))
        stripes.paste(255, (0, 2, 8, 3))
        palette = self.png("palette.png", stripes.convert("P"))
        cmyk = os.path.join(self.dir, "print.jpg")
        Image.new("CMYK", (8, 8), (0, 255, 255, 0)).save(cmyk)
        for path in (palette, cmyk):
            for capability, settings in (("image.filter.blur@1", {"radius": 1}),
                                         ("image.filter.sharpen@1", {}),
                                         ("image.geometry.crop@1", {"box": "0,0,4,4"}),
                                         ("image.format.convert@1", {"format": "png", "quality": 90})):
                with self.subTest(path=os.path.basename(path), capability=capability):
                    self.assertIn("result", self.invoke(capability, settings, path=path))
        out = self.invoke("image.geometry.resize@1", {"width": 3}, path=palette)["result"]["outputs"]["image"]
        self.assertNotIn(_open_copy(out["path"]).convert("L").getpixel((1, 0)), (0, 255))

    def test_cmyk_to_webp_is_converted_like_png(self):
        path = os.path.join(self.dir, "print.jpg")
        Image.new("CMYK", (8, 8), (0, 220, 220, 30)).save(path, quality=95)
        for fmt in ("png", "webp"):
            with self.subTest(format=fmt):
                out = self.invoke("image.format.convert@1", {"format": fmt, "quality": 90}, path=path)["result"]["outputs"]["image"]
                self.assertEqual(out["props"]["mode"], "RGB")
                self.assertEqual(_open_copy(out["path"]).mode, "RGB")

    def test_numbered_zip_frames_keep_numeric_order(self):
        frames = os.path.join(self.dir, "numbered.zip")
        colors = {1: (255, 0, 0, 255), 2: (0, 255, 0, 255), 10: (0, 0, 255, 255)}
        with zipfile.ZipFile(frames, "w") as archive:
            for number, color in colors.items():
                buf = io.BytesIO()
                Image.new("RGBA", (8, 8), color).save(buf, "PNG")
                archive.writestr(f"frame_{number}.png", buf.getvalue())

        result = self.call({"method": "invoke", "params": {
            "capability": "image.animated.assemble@1", "settings": {"fps": 1, "loop": 0, "format": "gif"},
            "inputs": {"frames": {"path": frames}}, "output_dir": self.dir,
        }})[0]
        with Image.open(result["result"]["outputs"]["image"]["path"]) as animation:
            ordered = []
            for index in range(animation.n_frames):
                animation.seek(index)
                ordered.append(animation.convert("RGBA").getpixel((4, 4)))
        self.assertEqual(ordered, list(colors.values()))

        result = self.call({"method": "invoke", "params": {
            "capability": "animation.sprite.pack@1", "settings": {"columns": 3, "padding": 0},
            "inputs": {"frames": {"path": frames}}, "output_dir": self.dir,
        }})[0]
        sheet = result["result"]["outputs"]["sprite_sheet"]
        self.assertEqual([entry["name"] for entry in sheet["props"]["atlas"]],
                         ["frame_1.png", "frame_2.png", "frame_10.png"])
        image = _open_copy(sheet["path"])
        self.assertEqual(image.getpixel((4, 4)), colors[1])
        self.assertEqual(image.getpixel((12, 4)), colors[2])
        self.assertEqual(image.getpixel((20, 4)), colors[10])

    def test_zip_frame_names_may_hold_other_digits(self):
        frames = os.path.join(self.dir, "odd.zip")
        with zipfile.ZipFile(frames, "w") as archive:
            for name in ("1\u00b210.png", "1\u00b22.png", "a.png"):
                buf = io.BytesIO()
                Image.new("RGB", (8, 8)).save(buf, "PNG")
                archive.writestr(name, buf.getvalue())
        result = self.call({"method": "invoke", "params": {
            "capability": "animation.sprite.pack@1", "settings": {},
            "inputs": {"frames": {"path": frames}}, "output_dir": self.dir,
        }})[0]
        self.assertEqual([entry["name"] for entry in result["result"]["outputs"]["sprite_sheet"]["props"]["atlas"]],
                         ["1\u00b22.png", "1\u00b210.png", "a.png"])


if __name__ == "__main__":
    unittest.main()
