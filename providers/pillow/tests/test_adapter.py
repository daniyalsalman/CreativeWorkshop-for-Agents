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

    def test_colour_profile_survives_edits_and_conversions(self):
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        for mode in ("RGB", "RGBA"):
            path = os.path.join(self.dir, f"wide-{mode}.png")
            Image.new(mode, (40, 40), "red").save(path, icc_profile=profile)
            for capability, settings in (
                ("image.geometry.pad", {}),
                ("image.composite.border", {}),
                ("image.composite.grid", {}),
                ("image.adjust.brightness-contrast", {"brightness": 1.1}),
                ("image.format.convert", {"format": "jpeg", "quality": 90}),
                ("image.format.convert", {"format": "webp", "quality": 90}),
            ):
                with self.subTest(mode=mode, capability=capability, settings=settings):
                    out = self.invoke(f"{capability}@1", settings, path)["result"]["outputs"]["image"]
                    self.assertEqual(_open_copy(out["path"]).info.get("icc_profile"), profile)

    def test_grid_of_images_with_different_profiles_has_none(self):
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        path = os.path.join(self.dir, "wide.png")
        Image.new("RGB", (40, 40), "red").save(path, icc_profile=profile)
        other = self.png("plain.png", Image.new("RGB", (40, 40), "blue"))
        out = self.invoke("image.composite.grid@1", {"extra_images": other}, path)["result"]["outputs"]["image"]
        self.assertNotIn("icc_profile", _open_copy(out["path"]).info)

    def test_grid_accepts_commas_in_file_names(self):
        paths = [self.png(name, Image.new("RGB", (40, 20), colour))
                 for name, colour in (("a, b.png", (0, 0, 255)), ("c,d,e.png", (0, 255, 0)))]
        out = self.invoke("image.composite.grid@1", {"extra_images": ",".join(paths), "columns": 3, "rows": 1,
                                                     "gap": 0, "tile_width": 40})["result"]["outputs"]["image"]
        grid = _open_copy(out["path"]).convert("RGB")
        self.assertEqual([grid.getpixel((x, 10)) for x in (60, 100)], [(0, 0, 255), (0, 255, 0)])

    def test_webp_tiles_preserve_png_transparent_color(self):
        image = Image.new("RGB", (64, 48), "blue")
        image.paste("orange", (16, 12, 48, 36))
        image.save(self.rgba, transparency=(0, 0, 255))
        alpha = _open_copy(self.rgba).convert("RGBA").getchannel("A")
        settings = {"columns": 2, "rows": 1, "format": "webp"}
        archive = self.invoke("image.geometry.slice", settings)["result"]["outputs"]["archive"]
        with zipfile.ZipFile(archive["path"]) as zf:
            for col in (1, 2):
                tile = Image.open(io.BytesIO(zf.read(f"tile_r1_c{col}.webp")))
                expected = alpha.crop(((col - 1) * 32, 0, col * 32, 48))
                self.assertEqual(tile.convert("RGBA").getchannel("A").tobytes(), expected.tobytes())

    def test_png_slice_tiles_keep_transparency(self):
        path = self.png("clear.png", Image.new("RGBA", (8, 8), (255, 0, 0, 0)))
        result = self.invoke("image.geometry.slice", {"columns": 1, "rows": 1, "format": "png"}, path)["result"]["outputs"]["archive"]
        with zipfile.ZipFile(result["path"]) as zf:
            tile = Image.open(io.BytesIO(zf.read("tile_r1_c1.png")))
            self.assertEqual(tile.convert("RGBA").getpixel((4, 4))[3], 0)

    def test_apng_extraction_counts_only_playback_frames(self):
        poster, red, blue = [Image.new("RGB", (8, 8), color) for color in ("black", "red", "blue")]
        for separate in (True, False):
            frames = [poster, red, blue] if separate else [red, blue]
            frames[0].save(self.rgba, save_all=True, append_images=frames[1:],
                           default_image=separate, duration=[120, 300])
            for limit in (0, 1):
                with self.subTest(default_image=separate, max_frames=limit):
                    response = self.invoke("image.animated.extract-frames", {"max_frames": limit})
                    archive = response["result"]["outputs"]["archive"]
                    with zipfile.ZipFile(archive["path"]) as zf:
                        manifest = json.loads(zf.read("manifest.json"))
                        expected = [(red, 120), (blue, 300)][:limit or 2]
                        self.assertEqual(manifest["frame_count"], len(expected))
                        for i, (image, duration) in enumerate(expected):
                            entry = manifest["frames"][i]
                            self.assertEqual((entry["index"], entry["duration_ms"]), (i, duration))
                            self.assertEqual(entry["file"], f"frame_{i + 1:04d}.png")
                            actual = Image.open(io.BytesIO(zf.read(entry["file"])))
                            self.assertEqual(actual.convert("RGB").tobytes(), image.tobytes())

    def test_apng_poster_cannot_color_translucent_playback(self):
        red = Image.new("RGBA", (4, 4), (255, 0, 0, 128))
        green = Image.new("RGBA", (4, 4), (0, 255, 0, 128))
        for color in ("black", "blue"):
            poster = Image.new("RGBA", red.size, color)
            poster.save(self.rgba, save_all=True, default_image=True, append_images=[red, green],
                        duration=[120, 300], blend=[1, 1])
            for limit in (0, 1):
                with self.subTest(poster=color, max_frames=limit):
                    result = self.invoke("image.animated.extract-frames", {"max_frames": limit})
                    with zipfile.ZipFile(result["result"]["outputs"]["archive"]["path"]) as zf:
                        frames = json.loads(zf.read("manifest.json"))["frames"]
                        self.assertEqual([f["duration_ms"] for f in frames], [120] if limit else [120, 300])
                        expected = [red, Image.alpha_composite(red, green)]
                        for frame, wanted in zip(frames, expected):
                            image = _open_copy(io.BytesIO(zf.read(frame["file"])))
                            self.assertEqual(image.convert("RGBA").tobytes(), wanted.tobytes())

    def test_apng_disposal_uses_the_playback_canvas(self):
        poster, red, green = [Image.new("RGBA", (5, 5), color) for color in ("blue", "red", "green")]
        dot = Image.new("RGBA", red.size)
        dot.putpixel((2, 2), (255, 255, 255, 255))
        for disposal, background in ((1, (0, 0, 0, 0)), (2, (255, 0, 0, 255))):
            with self.subTest(disposal=disposal):
                poster.save(self.rgba, save_all=True, default_image=True, append_images=[red, green, dot],
                            duration=[100] * 3, blend=[0, 0, 1], disposal=[0, disposal, 0])
                result = self.invoke("image.animated.extract-frames", {})
                with zipfile.ZipFile(result["result"]["outputs"]["archive"]["path"]) as zf:
                    frame = _open_copy(io.BytesIO(zf.read("frame_0003.png"))).convert("RGBA")
                    self.assertEqual(frame.getpixel((0, 0)), background)
                    self.assertEqual(frame.getpixel((2, 2)), (255, 255, 255, 255))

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

    def test_webp_conversion_preserves_png_transparent_color(self):
        image = Image.new("RGB", (2, 1), (10, 20, 30))
        image.putpixel((1, 0), (40, 50, 60))
        image.save(self.rgba, transparency=(10, 20, 30))
        settings = {"format": "webp", "quality": 90}
        out = self.invoke("image.format.convert@1", settings)["result"]["outputs"]["image"]
        alpha = _open_copy(out["path"]).convert("RGBA").getchannel("A")
        self.assertEqual(alpha.tobytes(), bytes([0, 255]))

    def test_jpeg_flattens_transparency_onto_white(self):
        out = self.invoke("image.format.convert@1", {"format": "jpeg", "quality": 90})["result"]["outputs"]["image"]
        self.assertEqual(_open_copy(out["path"]).mode, "RGB")

    def test_overlay_margin_only_offsets_corner_positions(self):
        base = self.png("base.png", Image.new("RGB", (100, 100), "red"))
        logo = self.png("logo.png", Image.new("RGB", (100, 100), "blue"))
        for position, scale, box in (
            ("center", 1, (0, 0, 100, 100)),
            ("center", 0.9, (5, 5, 95, 95)),
            ("bottom-right", 0.5, (34, 34, 84, 84)),
        ):
            with self.subTest(position=position, scale=scale):
                settings = {"overlay_path": logo, "position": position, "scale": scale, "opacity": 1}
                out = self.invoke("image.composite.overlay@1", settings, base)["result"]["outputs"]["image"]
                self.assertEqual(_open_copy(out["path"]).getchannel("B").getbbox(), box)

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

    def test_rotate_preserves_16_bit_brightness(self):
        for value in (32768, 49152, 65535):
            path = self.png("gray.png", Image.new("I;16", (83, 59), value))
            for angle in (45, 90):
                with self.subTest(value=value, angle=angle):
                    settings = {"degrees": angle, "expand": True}
                    out = self.invoke("image.geometry.rotate", settings, path)["result"]["outputs"]["image"]
                    with Image.open(out["path"]) as result:
                        self.assertEqual(result.mode, "I;16")
                        self.assertEqual(result.getpixel((result.width // 2, result.height // 2)), value)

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

    def test_pad_rejects_invalid_aspect_ratios_cleanly(self):
        for aspect in ("1:0", "nan", "inf", "inf:1"):
            with self.subTest(aspect=aspect):
                response = self.invoke("image.geometry.pad@1", {"aspect": aspect})
                self.assertEqual(response["error"]["data"]["code"], "provider.failed")
                self.assertIn("invalid aspect ratio", response["error"]["message"])
                self.assertIn("use e.g. 1:1 or 16:9", response["error"]["message"])

    def test_blur_does_not_darken_transparent_edges(self):
        image = Image.new("RGBA", (60, 60), (0, 0, 0, 0))
        image.paste((255, 0, 0, 255), (20, 20, 40, 40))
        out = self.invoke("image.filter.blur@1", {"radius": 4}, self.png("logo.png", image))["result"]["outputs"]["image"]
        red, green, blue, alpha = _open_copy(out["path"]).getpixel((20, 30))
        self.assertGreater(red, 250)
        self.assertEqual((green, blue), (0, 0))
        self.assertTrue(100 < alpha < 160, alpha)

    def test_palette_ignores_transparent_pixels(self):
        image = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
        image.paste((220, 30, 30, 255), (0, 0, 10, 10))
        out = self.invoke("image.analyze.palette@1", path=self.png("logo.png", image))
        self.assertEqual(out["result"]["outputs"]["palette"]["props"]["colors"], ["#dc1e1e"])

    def test_mask_keeps_existing_transparency(self):
        image = Image.new("RGBA", (20, 20), (255, 0, 0, 0))
        image.paste((0, 255, 0, 255), (10, 0, 20, 20))
        path = self.png("cutout.png", image)
        for level, invert in ((255, False), (0, True)):
            with self.subTest(invert=invert):
                mask = self.png("mask.png", Image.new("L", (20, 20), level))
                out = self.invoke("image.composite.mask@1", {"mask_path": mask, "invert": invert}, path)
                alpha = _open_copy(out["result"]["outputs"]["image"]["path"]).getchannel("A")
                self.assertEqual((alpha.getpixel((2, 10)), alpha.getpixel((15, 10))), (0, 255))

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

    def test_webp_keeps_transparency_around_moving_opaque_frames(self):
        frames = []
        for i in range(3):
            image = Image.new("RGBA", (48, 16))
            image.paste("orange", (16 * i, 0, 16 * i + 16, 16))
            frames.append((f"{i}.png", image))
        out = self.from_frames("image.animated.assemble", self.frames_zip(frames), {"format": "webp"})
        with Image.open(out["image"]["path"]) as animation:
            self.assertEqual(animation.n_frames, len(frames))
            for i, (_, frame) in enumerate(frames):
                animation.seek(i)
                self.assertEqual(animation.convert("RGBA").getchannel("A").tobytes(), frame.getchannel("A").tobytes())

    def test_gif_from_transparent_frames_stays_transparent(self):
        frames = os.path.join(self.dir, "frames.zip")
        with zipfile.ZipFile(frames, "w") as zf:
            for n in range(3):
                image = Image.new("RGBA", (60, 60), (0, 0, 0, 0))
                image.paste((255, 0, 0, 255), (n * 20, 20, n * 20 + 15, 40))
                buf = io.BytesIO()
                image.save(buf, "PNG")
                zf.writestr(f"frame_{n}.png", buf.getvalue())
        out = self.call({"method": "invoke", "params": {
            "capability": "image.animated.assemble@1", "settings": {"format": "gif", "fps": 10},
            "inputs": {"frames": {"path": frames, "format": "zip"}}, "output_dir": self.dir}})[0]
        with Image.open(out["result"]["outputs"]["image"]["path"]) as gif:
            self.assertEqual(gif.n_frames, 3)
            for n in range(3):
                gif.seek(n)
                alpha = gif.convert("RGBA").getchannel("A")
                shown = [alpha.getpixel((x * 20 + 5, 30)) for x in range(3)]
                self.assertEqual(shown, [255 if x == n else 0 for x in range(3)], n)

    def test_gif_clears_opaque_frames_before_transparent_ones(self):
        frames = os.path.join(self.dir, "mixed.zip")
        with zipfile.ZipFile(frames, "w") as archive:
            for n, alpha in enumerate((255, 0, 255, 0)):
                image = Image.new("RGBA", (8, 8), (20, 50, 200, alpha))
                image.putpixel((n, 0), (0, 0, 0, 255))
                buf = io.BytesIO()
                image.save(buf, "PNG")
                archive.writestr(f"{n}.png", buf.getvalue())
        out = self.call({"method": "invoke", "params": {
            "capability": "image.animated.assemble@1", "settings": {"format": "gif"},
            "inputs": {"frames": {"path": frames, "format": "zip"}}, "output_dir": self.dir,
        }})[0]
        with Image.open(out["result"]["outputs"]["image"]["path"]) as gif:
            for n, alpha in enumerate((255, 0, 255, 0)):
                gif.seek(n)
                frame = gif.convert("RGBA")
                self.assertEqual(frame.getpixel((7, 7))[3], alpha)
                self.assertEqual(frame.getpixel((n, 0)), (0, 0, 0, 255))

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

    def test_geometry_edits_reject_multiple_frames_before_writing(self):
        frames = [Image.new("RGB", (8, 8), c) for c in ("red", "blue")]
        for ext in ("png", "tiff", "gif", "webp"):
            path = os.path.join(self.dir, f"multi.{ext}")
            frames[0].save(path, save_all=True, append_images=frames[1:], duration=100)
            for operation, settings in (("resize", {"width": 4}), ("auto-orient", {})):
                with self.subTest(ext=ext, operation=operation):
                    result = self.invoke("image.geometry." + operation, settings, path)
                    self.assertNotIn("result", result)
                    self.assertIn("single-frame", result["error"]["data"]["message"])
                    self.assertFalse(os.path.exists(os.path.join(self.dir, "image.png")))

    def test_format_conversion_rejects_multipage_tiff_before_writing(self):
        path = os.path.join(self.dir, "pages.tiff")
        pages = [Image.new("RGB", (8, 8), color) for color in ("red", "green", "blue")]
        pages[0].save(path, save_all=True, append_images=pages[1:])
        settings = {"format": "tiff", "quality": 90}
        response = self.invoke("image.format.convert@1", settings, path)
        self.assertNotIn("result", response)
        self.assertIn("single-frame", response["error"]["data"]["message"])
        self.assertCountEqual(os.listdir(self.dir), ["in.png", "pages.tiff"])

    def test_compress_web_budget_rejects_animation_before_writing(self):
        path = os.path.join(self.dir, "animation.webp")
        frames = [Image.new("RGB", (72, 48), color) for color in ("red", "green", "blue")]
        frames[0].save(path, save_all=True, append_images=frames[1:], duration=200, loop=0, lossless=True)
        with Image.open(path) as source:
            self.assertEqual(source.n_frames, 3)

        for strict in (True, False):
            with self.subTest(strict_lossless=strict):
                response = self.invoke("image.compress.web-budget@1", {"strict_lossless": strict}, path)
                self.assertNotIn("result", response)
                self.assertIn("single-frame", response["error"]["data"]["message"])
                self.assertFalse(os.path.exists(os.path.join(self.dir, "compressed.webp")))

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

    def test_automatic_tone_ignores_transparent_pixels(self):
        opaque = Image.new("RGB", (40, 40), (100, 100, 100))
        opaque.paste((150, 150, 150), (20, 0, 40, 40))
        logo = Image.new("RGBA", (80, 80), (0, 0, 0, 0))
        logo.paste(opaque, (20, 20))
        opaque, logo = self.png("opaque.png", opaque), self.png("logo.png", logo)
        for capability, settings in (
            ("image.adjust.auto-enhance@1", {"mode": "autocontrast"}),
            ("image.adjust.auto-enhance@1", {"mode": "equalize"}),
            ("image.adjust.threshold@1", {"auto": True}),
        ):
            with self.subTest(capability=capability, settings=settings):
                want = self.invoke(capability, settings, opaque)["result"]["outputs"]["image"]
                want = _open_copy(want["path"]).convert("RGB")
                got = self.invoke(capability, settings, logo)["result"]["outputs"]["image"]
                got = _open_copy(got["path"]).convert("RGB")
                for x in (10, 30):
                    self.assertEqual(got.getpixel((x + 20, 40)), want.getpixel((x, 20)))

    def test_automatic_tone_accepts_a_fully_transparent_image(self):
        path = self.png("empty.png", Image.new("RGBA", (8, 8), (0, 0, 0, 0)))
        for capability, settings in (("image.adjust.auto-enhance@1", {"mode": "autocontrast"}),
                                     ("image.adjust.auto-enhance@1", {"mode": "equalize"}),
                                     ("image.adjust.threshold@1", {"auto": True})):
            self.assertIn("result", self.invoke(capability, settings, path))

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

    def frames_zip(self, frames, extra=()):
        path = os.path.join(self.dir, "frames.zip")
        with zipfile.ZipFile(path, "w") as archive:
            for name, image in frames:
                buf = io.BytesIO()
                image.save(buf, "PNG")
                archive.writestr(name, buf.getvalue())
            for name, data in extra:
                archive.writestr(name, data)
        return path

    def from_frames(self, capability, frames, settings=None):
        return self.call({"method": "invoke", "params": {
            "capability": capability, "settings": settings or {},
            "inputs": {"frames": {"path": frames}}, "output_dir": self.dir}})[0]["result"]["outputs"]

    def test_zips_made_on_a_mac_hold_only_their_pictures(self):
        pictures = [(name, Image.new("RGB", (8, 8), (i * 80, 0, 0)))
                    for i, name in enumerate(("walk/0.png", "walk/1.png", "walk/._real.png"))]
        hidden = [(f"__MACOSX/walk/._{i}.png", b"\0\5\x16\7" + b"\0" * 60) for i in range(3)]
        hidden.append(("__MACOSX\\walk\\._3.png", b"\0\5\x16\7"))
        frames = self.frames_zip(pictures, hidden)
        self.assertEqual(self.from_frames("image.animated.assemble", frames)["image"]["props"]["frames"], 3)
        self.assertEqual(self.from_frames("animation.sprite.pack", frames)["sprite_sheet"]["props"]["frames"], 3)

    def test_animations_play_at_the_requested_speed(self):
        frames = self.frames_zip([(f"{i}.png", Image.new("RGB", (8, 8), (i * 4, 0, 255 - i * 4))) for i in range(60)])
        for fmt, fps, total in (("gif", 12, 5000), ("gif", 24, 2500), ("gif", 30, 2000), ("gif", 60, 1200),
                                ("webp", 24, 2500), ("webp", 60, 1000)):
            with self.subTest(format=fmt, fps=fps):
                image = self.from_frames("image.animated.assemble", frames, {"fps": fps, "format": fmt})["image"]
                self.assertEqual(image["props"]["fps"], min(fps, 50) if fmt == "gif" else fps)
                if fmt == "gif" and fps > 50:
                    self.assertEqual(image["props"]["requested_fps"], fps)
                    self.assertIn("WebP", image["props"]["warnings"][0])
                durations = []
                with Image.open(image["path"]) as animation:
                    for i in range(animation.n_frames):
                        animation.seek(i)
                        animation.load()
                        durations.append(animation.info["duration"])
                self.assertEqual(sum(durations), total)
                if fmt == "gif":  # WebP joins frames that look the same
                    self.assertEqual(len(durations), 60)
                self.assertGreaterEqual(min(durations), 20 if fmt == "gif" else 16)

    def test_sprites_in_different_folders_keep_different_names(self):
        tile = Image.new("RGB", (8, 8))
        for names, expected in ((["run/1.png", "walk/1.png"], ["run/1.png", "walk/1.png"]),
                                (["hero/1.png", "hero/2.png"], ["1.png", "2.png"])):
            frames = self.frames_zip([(name, tile) for name in names])
            sheet = self.from_frames("animation.sprite.pack", frames)["sprite_sheet"]
            self.assertEqual([entry["name"] for entry in sheet["props"]["atlas"]], expected)

    def test_white_balance_ignores_transparent_pixels(self):
        for method in ("gray-world", "white-patch"):
            pixels = set()
            for hidden in ((0, 0, 0, 0), (255, 0, 0, 0), (255, 255, 255, 0)):
                image = Image.new("RGBA", (40, 40), hidden)
                image.paste((200, 150, 100, 255), (10, 10, 30, 30))
                out = self.invoke("image.adjust.white-balance", {"method": method}, self.png("wb.png", image))
                pixels.add(_open_copy(out["result"]["outputs"]["image"]["path"]).getpixel((20, 20)))
            self.assertEqual(len(pixels), 1, method)
        empty = self.png("empty.png", Image.new("RGBA", (8, 8), (9, 9, 9, 0)))
        self.assertIn("result", self.invoke("image.adjust.white-balance", path=empty))

    def test_histogram_ignores_transparent_pixels(self):
        image = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
        image.paste((200, 150, 100, 255), (10, 10, 30, 30))
        histogram = self.invoke("image.analyze.histogram", path=self.png("cutout.png", image))["result"]["outputs"]["histogram"]
        with open(histogram["path"], encoding="utf-8") as f:
            red = json.load(f)["channels"]["red"]
        self.assertEqual((red["mean"], red["min"], red["max"], sum(red["histogram"])), (200, 200, 200, 400))

    def test_empty_cutout_has_no_colours_to_measure(self):
        clear = Image.new("RGBA", (8, 8), (253, 1, 2, 0))
        path = self.png("clear.png", clear)
        res = self.invoke("image.analyze.histogram", path=path)
        self.assertIn("fully transparent", res.get("error", {}).get("message", ""))
        for cap in ("image.adjust.white-balance", "image.filter.sharpen"):
            out = self.invoke(cap, path=path)["result"]["outputs"]["image"]
            self.assertEqual(_open_copy(out["path"]).tobytes(), clear.tobytes())

    def test_sharpen_does_not_outline_transparent_edges(self):
        for hidden in ((0, 0, 0, 0), (255, 255, 255, 0)):
            for alpha in (255, 128):
                image = Image.new("RGBA", (40, 40), hidden)
                image.paste((200, 150, 100, alpha), (10, 10, 30, 30))
                out = self.invoke("image.filter.sharpen", path=self.png("cutout.png", image))
                sharp = _open_copy(out["result"]["outputs"]["image"]["path"])
                for spot in ((10, 20), (10, 10), (20, 20)):
                    pixel = sharp.getpixel(spot)
                    self.assertEqual(pixel[3], alpha)
                    for got, want in zip(pixel, (200, 150, 100)):
                        self.assertAlmostEqual(got, want, delta=3 if alpha == 255 else 8)
                self.assertEqual(sharp.getpixel((0, 0))[3], 0)

    def test_odd_spaces_and_invisible_marks_are_not_drawn_as_boxes(self):
        path = os.path.join(self.dir, "words.txt")
        drawn = []
        for text in ("a b\nc", "\ufeffa\u00a0b\r\nc", "a\tb\nc", "a\u202fb\u2028c", "a\u200d b\u00ad\n\u200bc",
                     "a\ufe0f b\fc"):
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            reply = self.call({"method": "invoke", "params": {
                "capability": "design.typeset.text-image", "settings": {},
                "inputs": {"text": {"path": path}}, "output_dir": self.dir}})[0]
            replies = [reply, self.invoke("image.composite.text", {"text": text, "size": 12}),
                       self.invoke("image.composite.watermark", {"text": text, "size": 12})]
            drawn.append([_open_copy(r["result"]["outputs"]["image"]["path"]).tobytes() for r in replies[:1]]
                         + ["result" in r for r in replies])
        self.assertTrue(all(d == drawn[0] for d in drawn))

    def test_sharpen_does_not_mix_separate_colours(self):
        red, blue = (200, 60, 60, 255), (60, 60, 200, 255)
        for width in (3, 30):
            image = Image.new("RGBA", (200, 60), (0, 0, 0, 0))
            image.paste(red, (30, 10, 30 + width, 50))
            image.paste(blue, (120, 10, 120 + width, 50))
            sharp = _open_copy(self.invoke("image.filter.sharpen", path=self.png("bars.png", image))
                               ["result"]["outputs"]["image"]["path"])
            for x, want in ((30, red), (29 + width, red), (120, blue), (119 + width, blue)):
                for y in (10, 30, 49):
                    for got, expected in zip(sharp.getpixel((x, y)), want):
                        self.assertAlmostEqual(got, expected, delta=3, msg=f"width {width} at {x},{y}")

    def test_sharpen_keeps_flat_shapes_hidden_colours_and_gray(self):
        for size in (3, 20):
            image = Image.new("RGBA", (60, 60), (200, 150, 100, 0))
            image.paste((200, 150, 100, 255), (30, 30, 30 + size, 30 + size))
            for radius in (0.5, 2, 20):
                out = self.invoke("image.filter.sharpen", {"radius": radius, "threshold": 0},
                                  self.png("small.png", image))
                sharp = _open_copy(out["result"]["outputs"]["image"]["path"])
                self.assertEqual(sharp.getpixel((0, 0)), (200, 150, 100, 0))
                if size == 20 or radius < 20:  # a speck under a blur this wide leaves little colour to go by
                    for got, want in zip(sharp.getpixel((30, 30)), (200, 150, 100, 255)):
                        self.assertAlmostEqual(got, want, delta=6, msg=f"size {size}, radius {radius}")
        gray = Image.new("LA", (20, 20), (0, 0))
        gray.paste((180, 255), (5, 5, 15, 15))
        out = self.invoke("image.filter.sharpen", path=self.png("gray.png", gray))["result"]["outputs"]["image"]
        self.assertEqual((out["props"]["mode"], _open_copy(out["path"]).getpixel((5, 5))), ("LA", (180, 255)))

    def test_text_the_font_cannot_draw_is_an_error(self):
        path = os.path.join(self.dir, "words.txt")
        photo = self.png("photo.png", Image.new("RGB", (300, 200)))
        for text, missing in (("Hello, it\u2019s 50% off!\nBye", None), ("Hi \u062e\u0648\u0634", "\u062e\u0648\u0634"),
                              ("Caf\u00e9", "\u00e9"), ("\u6b22\u8fce", "\u6b22\u8fce")):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            typeset = self.call({"method": "invoke", "params": {
                "capability": "design.typeset.text-image", "settings": {},
                "inputs": {"text": {"path": path}}, "output_dir": self.dir}})[0]
            for reply in (typeset, self.invoke("image.composite.text", {"text": text}, photo),
                          self.invoke("image.composite.watermark", {"text": text}, photo)):
                if missing is None:
                    self.assertIn("result", reply)
                else:
                    self.assertIn(missing, reply["error"]["message"])

    def ink(self, capability, settings, size=(200, 100)):
        """The box that holds every dark pixel drawn on a white picture, and how many there are."""
        path = self.png("white.png", Image.new("RGB", size, "white"))
        reply = self.invoke(capability, settings, path)
        with Image.open(reply["result"]["outputs"]["image"]["path"]) as im:
            self.assertEqual(im.size, size)
            dark = im.convert("L").point(lambda v: 255 if v < 200 else 0)
        return dark.getbbox(), dark.histogram()[255]

    def test_long_text_is_wrapped_or_shrunk_instead_of_cut_off(self):
        text = "This caption is much wider than the picture it is written on"
        black = {"text": text, "color": "#000000"}
        for size in ((200, 100), (100, 300), (480, 60)):
            for capability, settings, places in (
                    ("image.composite.text", {"stroke_width": 0}, ("bottom", "center", "top-left", "bottom-right")),
                    ("image.composite.watermark", {"opacity": 1}, ("bottom-right", "top-left", "center"))):
                for place in places:
                    with self.subTest(size=size, capability=capability, place=place):
                        key = "position" if "text" in capability.split(".") else "placement"
                        box, _ = self.ink(capability, {**black, **settings, key: place}, size)
                        self.assertGreater(min(box[0], box[1], size[0] - box[2], size[1] - box[3]), 0, box)
                        self.assertGreater(box[2] - box[0], size[0] * 0.3)

    def test_long_text_keeps_its_size_when_wrapping_is_enough(self):
        settings = {"color": "#000000", "stroke_width": 0, "size": 24, "position": "center"}
        one, _ = self.ink("image.composite.text", {**settings, "text": "HHHH"}, (200, 200))
        two, _ = self.ink("image.composite.text", {**settings, "text": "HHHH HHHH HHHH"}, (200, 200))
        self.assertGreater(two[3] - two[1], 2 * (one[3] - one[1]))
        _, letter = self.ink("image.composite.text", {**settings, "text": "H"}, (200, 200))
        _, all_letters = self.ink("image.composite.text", {**settings, "text": "HHHH HHHH HHHH"}, (200, 200))
        self.assertAlmostEqual(all_letters / letter, 12, delta=1)

    def test_a_long_tiled_watermark_shows_every_word(self):
        settings = {"color": "#000000", "opacity": 1, "size": 40, "placement": "tiled"}
        for size in ((200, 100), (100, 300)):
            box, count = self.ink("image.composite.watermark", {**settings, "text": "Not for sale, sample picture only"}, size)
            self.assertIsNotNone(box, "nothing was drawn")
            self.assertGreater(count, 150)

    def test_text_that_can_never_fit_is_refused(self):
        for capability in ("image.composite.text", "image.composite.watermark"):
            reply = self.invoke(capability, {"text": "far too many words " * 20})
            self.assertIn("too long", reply["error"]["message"])

    def test_pixelate_averages_each_block(self):
        checker = Image.new("RGB", (40, 40))
        checker.putdata([(255, 255, 255) if (x // 2 + y // 2) % 2 else (0, 0, 0) for y in range(40) for x in range(40)])
        for mode in ("RGB", "P", "1", "L"):
            path = self.png("checker.png", checker.convert(mode))
            reply = self.invoke("image.filter.pixelate", {"block_size": 20}, path)
            with Image.open(reply["result"]["outputs"]["image"]["path"]) as im:
                for value in im.convert("RGB").getpixel((5, 5)):
                    self.assertAlmostEqual(value, 128, delta=3, msg=mode)
        cutout = Image.new("RGBA", (40, 40), (0, 255, 0, 0))
        cutout.paste((255, 0, 0, 255), (0, 0, 10, 40))
        reply = self.invoke("image.filter.pixelate", {"block_size": 20}, self.png("cutout.png", cutout))
        with Image.open(reply["result"]["outputs"]["image"]["path"]) as im:
            self.assertEqual(im.getpixel((5, 5))[:3], (255, 0, 0))
            self.assertAlmostEqual(im.getpixel((5, 5))[3], 128, delta=1)
            self.assertEqual(im.getpixel((35, 5))[3], 0)

    def test_animation_frames_of_another_shape_are_not_stretched(self):
        path = os.path.join(self.dir, "mixed.zip")
        with zipfile.ZipFile(path, "w") as zf:
            for name, size in (("1.png", (60, 60)), ("2.png", (120, 60)), ("3.png", (30, 30))):
                data = io.BytesIO()
                Image.new("RGB", size, "red").save(data, "PNG")
                zf.writestr(name, data.getvalue())
        for fmt in ("gif", "webp"):
            reply = self.call({"method": "invoke", "params": {
                "capability": "image.animated.assemble", "settings": {"format": fmt},
                "inputs": {"frames": {"path": path}}, "output_dir": self.dir}})[0]
            boxes = []
            with Image.open(reply["result"]["outputs"]["image"]["path"]) as im:
                for i in range(im.n_frames):
                    im.seek(i)
                    boxes.append(im.convert("RGBA").getchannel("A").point(lambda a: 255 if a > 127 else 0).getbbox())
            self.assertEqual(boxes, [(0, 0, 60, 60), (0, 15, 60, 45), (0, 0, 60, 60)], fmt)


if __name__ == "__main__":
    unittest.main()
