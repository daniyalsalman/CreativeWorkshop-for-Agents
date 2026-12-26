"""Every frame must show what the animation shows at that moment, and nothing may vanish without a word."""
import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
import zipfile

from PIL import Image

ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
RED, CLEAR = (255, 0, 0, 255), (0, 0, 0, 0)


def _still(value):
    return {"a": 0, "k": value}


def _layer(kind, position=None, **more):
    place = {"o": _still(100), "r": _still(0), "p": position or _still([0, 0]), "a": _still([0, 0]),
             "s": _still([100, 100])}
    return {"ty": kind, "ks": place, "ip": 0, "op": 1000, "st": 0, **more}


def _square(position, opacity=100):
    """A red square of 20 by 20 with its middle at the position."""
    return _layer(4, position, shapes=[{"ty": "gr", "it": [
        {"ty": "rc", "p": _still([0, 0]), "s": _still([20, 20]), "r": _still(0)},
        {"ty": "fl", "c": _still([1, 0, 0]), "o": _still(opacity)},
        {"ty": "tr", "p": _still([0, 0]), "a": _still([0, 0]), "s": _still([100, 100]), "r": _still(0), "o": _still(100)},
    ]}])


def _lottie(*layers, **more):
    """Two seconds at 10 frames a second, 100 wide and 50 high."""
    return {"v": "5.7.0", "fr": 10, "ip": 0, "op": 20, "w": 100, "h": 50, "layers": list(layers), "assets": [], **more}


# Moves from x=10 to x=90 in two seconds, at a steady speed.
MOVING = {"a": 1, "k": [{"t": 0, "s": [10, 25], "i": {"x": 1, "y": 1}, "o": {"x": 0, "y": 0}}, {"t": 20, "s": [90, 25]}]}


def _picture():
    data = io.BytesIO()
    Image.new("RGB", (40, 40), (0, 0, 255)).save(data, "PNG")
    return data.getvalue()


def _with_picture(**asset):
    return _lottie(_layer(2, refId="pic"), assets=[{"id": "pic", "w": 40, "h": 40, **asset}])


def _glyph(char):
    """A letter drawn as a full block, as After Effects embeds the letters a text uses."""
    block = {"i": [[0, 0]] * 4, "o": [[0, 0]] * 4, "v": [[0, 0], [60, 0], [60, -70], [0, -70]], "c": True}
    return {"ch": char, "size": 20, "style": "Regular", "w": 65, "fFamily": "Brand",
            "data": {"shapes": [{"ty": "gr", "it": [{"ty": "sh", "ks": _still(block)}]}]}}


def _with_text(text, *glyphs):
    words = {"s": 20, "f": "Brand-Regular", "t": text, "j": 0, "tr": 0, "lh": 24, "ls": 0, "fc": [1, 0, 0]}
    layer = _layer(5, _still([10, 40]), t={"d": {"k": [{"s": words, "t": 0}]}, "p": {}, "m": {"g": 1, "a": _still([0, 0])}, "a": []})
    fonts = {"list": [{"fName": "Brand-Regular", "fFamily": "Brand", "fStyle": "Regular", "ascent": 70}]}
    return _lottie(layer, fonts=fonts, chars=[_glyph(char) for char in glyphs])


class FramesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = folder.name

    def ask(self, animation, **settings):
        """Render an animation, or the raw bytes of a file, and return the adapter's reply."""
        path = os.path.join(self.tmp, "in.json")
        with open(path, "wb") as f:
            f.write(animation if isinstance(animation, bytes) else json.dumps(animation).encode())
        settings = {"fps": 30.0, "width": 0, "background": "transparent", **settings}
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": "animation.render.frames@1", "settings": settings,
            "inputs": {"animation": {"path": path, "format": "json"}}, "output_dir": self.tmp}}
        done = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=json.dumps(request) + "\n",
                              capture_output=True, text=True, encoding="utf-8", check=True)
        return json.loads(done.stdout)

    def render(self, animation, **settings):
        reply = self.ask(animation, **settings)
        self.assertNotIn("error", reply, reply.get("error"))
        output = reply["result"]["outputs"]["frames"]
        with zipfile.ZipFile(output["path"]) as archive:
            names = archive.namelist()
            self.assertEqual(names, [f"frame_{n:05d}.png" for n in range(1, len(names) + 1)])
            images = [Image.open(io.BytesIO(archive.read(name))).convert("RGBA") for name in names]
        self.assertEqual(output["props"]["frames"], len(images))
        self.assertEqual({image.size for image in images}, {(output["props"]["width"], output["props"]["height"])})
        return images

    def refuse(self, animation, code, **settings):
        error = self.ask(animation, **settings)["error"]["data"]
        self.assertEqual(error["code"], code, error)
        return error["message"]

    def test_bad_requests_do_not_end_the_session_or_reuse_a_previous_id(self):
        requests = ['{"jsonrpc":"2.0","id":1,"method":"describe"}', "{", "[]", '{"jsonrpc":"2.0","id":2,"method":[]}',
                    '{"jsonrpc":"2.0","id":3,"method":"sing"}', '{"jsonrpc":"2.0","id":4,"method":"describe"}']
        done = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input="\n".join(requests) + "\n",
                              capture_output=True, text=True, encoding="utf-8")
        replies = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([reply["id"] for reply in replies], [1, None, None, 2, 3, 4])
        self.assertEqual([reply["error"]["code"] for reply in replies[1:5]], [-32700, -32600, -32600, -32601])
        self.assertEqual(replies[-1]["result"]["bindings"], ["animation.render.frames@1"])
        self.assertRegex(replies[-1]["result"]["upstream_version"], r"^\d+\.\d+")

    def test_an_icon_that_is_not_in_the_file_is_reported(self):
        self.refuse(_with_text("A\ue000", "A"), "animation.missing-font")
        self.render(_with_text("A\ue000", "A", "\ue000"))

    def test_invisible_characters_need_no_letter_shape(self):
        for char in ("\u200d", "\ufe0f", "\u00ad", "\r"):
            with self.subTest(char=ascii(char)):
                self.render(_with_text(f"A{char}A", "A"))

    def test_each_frame_shows_its_own_moment_at_any_frame_rate(self):
        for fps in (5, 10, 24):
            with self.subTest(fps=fps):
                frames = self.render(_lottie(_square(MOVING)), fps=fps)
                self.assertEqual(len(frames), 2 * fps)
                for number, frame in enumerate(frames):
                    left, _, right, _ = frame.getbbox()
                    self.assertAlmostEqual((left + right) / 2, 10 + 40 * number / fps, delta=1.01)

    def test_an_animation_that_starts_later_begins_with_its_first_frame(self):
        frames = self.render(_lottie(_square(MOVING), ip=10), fps=10)
        self.assertEqual(len(frames), 10)
        self.assertEqual(frames[0].getbbox(), (40, 15, 60, 35))

    def test_a_still_gives_one_frame(self):
        self.assertEqual(len(self.render(_lottie(_square(_still([50, 25])), op=1), fps=1)), 1)

    def test_the_size_can_change_without_blur(self):
        square = _lottie(_square(_still([50, 25])))
        self.assertEqual(self.render(square, fps=1)[0].size, (100, 50))
        large = self.render(square, fps=1, width=1000)[0]
        self.assertEqual(large.size, (1000, 500))
        self.assertEqual((large.getpixel((398, 250)), large.getpixel((402, 250))), (CLEAR, RED))

    def test_see_through_colors_stay_true(self):
        color = self.render(_lottie(_square(_still([50, 25]), opacity=50)), fps=1)[0].getpixel((50, 25))
        self.assertEqual(color[:3], (255, 0, 0))
        self.assertAlmostEqual(color[3], 128, delta=1)

    def test_a_background_fills_what_is_see_through(self):
        frame = self.render(_lottie(_square(_still([50, 25]))), fps=1, background="#00ff00")[0]
        self.assertEqual((frame.getpixel((5, 5)), frame.getpixel((50, 25))), ((0, 255, 0, 255), RED))
        self.assertIn("greenish", self.refuse(_lottie(), "settings.unknown-color", background="greenish"))

    def test_an_embedded_picture_is_drawn_even_without_its_flag(self):
        inside = "data:image/png;base64," + base64.b64encode(_picture()).decode()
        for flag in ({}, {"e": 0}, {"e": 1}):
            with self.subTest(flag):
                frame = self.render(_with_picture(u="", p=inside, **flag), fps=1)[0]
                self.assertEqual(frame.getpixel((20, 20)), (0, 0, 255, 255))

    def test_other_visible_layers_cannot_hide_a_missing_picture(self):
        for uri in ("data:image/png," + urllib.parse.quote_from_bytes(_picture()),
                    "data:application/octet-stream;base64," + base64.b64encode(_picture()).decode()):
            with self.subTest(uri=uri[:30]):
                scene = _with_picture(u="", p=uri)
                scene["layers"].append(_square(_still([75, 25])))
                frame = self.render(scene, fps=1)[0]
                self.assertEqual(frame.getpixel((20, 20)), (0, 0, 255, 255))
                self.assertEqual(frame.getpixel((75, 25)), RED)

    def test_a_picture_kept_elsewhere_is_named(self):
        self.assertIn("img_0.png", self.refuse(_with_picture(u="images/", p="img_0.png"), "animation.missing-pictures"))

    def test_an_unused_missing_picture_does_no_harm(self):
        square = _square(_still([50, 25]))
        for name, layers in (("no layer uses it", [square]), ("its layer is hidden", [_layer(2, refId="pic", hd=True), square])):
            with self.subTest(name):
                spare = {**_with_picture(u="images/", p="img_0.png"), "layers": layers}
                self.assertEqual(self.render(spare, fps=1)[0].getpixel((50, 25)), RED)

    def test_packed_files_of_both_versions_with_their_pictures(self):
        for animations, pictures in (("animations", "images"), ("a", "i")):
            with self.subTest(animations):
                data = io.BytesIO()
                with zipfile.ZipFile(data, "w") as archive:
                    archive.writestr("manifest.json", json.dumps({"animations": [{"id": "second"}, {"id": "first"}]}))
                    archive.writestr(f"{animations}/first.json", json.dumps(_lottie()))
                    archive.writestr(f"{animations}/second.json", json.dumps(_with_picture(u="/images/", p="img_0.png")))
                    archive.writestr(f"{pictures}/img_0.png", _picture())
                self.assertEqual(self.render(data.getvalue(), fps=1)[0].getpixel((20, 20)), (0, 0, 255, 255))

    def test_text_with_its_letters_embedded_is_drawn(self):
        for text in ("AB", "A B\rA\x03B", "é"):       # \r and \x03 start a new line
            with self.subTest(text):
                frame = self.render(_with_text(text, *set(text) - set(" \r\x03")), fps=1)[0]
                self.assertEqual(frame.getpixel((15, 35)), RED)

    def test_text_that_would_vanish_is_refused(self):
        for glyphs in ((), ("A",)):
            with self.subTest(glyphs):
                self.assertIn("Brand", self.refuse(_with_text("AB", *glyphs), "animation.missing-font"))

    def test_pictures_and_text_inside_a_nested_scene_are_checked_too(self):
        for nested, code in ((_with_picture(u="images/", p="img_0.png"), "animation.missing-pictures"),
                             (_with_text("AB"), "animation.missing-font")):
            with self.subTest(code):
                scene = {"id": "scene", "layers": nested["layers"]}
                outer = _layer(0, refId="scene", w=100, h=50)
                self.refuse({**nested, "layers": [outer], "assets": nested["assets"] + [scene]}, code)

    def test_files_that_are_not_animations(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("notes.txt", "hello")
        for name, data in (("text", b"hello"), ("other json", b'{"a": 1}'), ("a list", b"[1, 2]"), ("empty", b""),
                           ("other zip", archive.getvalue()), ("no length", json.dumps(_lottie(op=0)).encode())):
            with self.subTest(name):
                self.refuse(data, "animation.unreadable")

    def test_the_same_animation_gives_the_same_file(self):
        copies = []
        for _ in range(2):
            path = self.ask(_lottie(_square(MOVING)), fps=5)["result"]["outputs"]["frames"]["path"]
            with open(path, "rb") as f:
                copies.append(f.read())
        self.assertEqual(copies[0], copies[1])


    def test_failed_render_preserves_previous_archive(self):
        path = self.ask(_lottie(_square(MOVING)), fps=5)["result"]["outputs"]["frames"]["path"]
        with open(path, "rb") as f:
            previous = f.read()
        self.refuse(_lottie(), "animation.nothing-drawn")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), previous)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["frames.zip", "in.json"])

    def test_an_animation_that_draws_nothing_is_refused(self):
        for name, lottie in (("empty", _lottie()), ("outside the picture", _lottie(_square(_still([500, 500]))))):
            for background in ("transparent", "#ffffff"):
                with self.subTest(name, background=background):
                    self.refuse(lottie, "animation.nothing-drawn", background=background)
        late = _lottie({**_square(_still([50, 25])), "ip": 15})
        self.assertIsNone(self.render(late, fps=10)[0].getbbox())       # it may start empty

    def test_a_picture_that_cannot_be_drawn_is_named(self):
        bitmap = io.BytesIO()
        Image.new("RGB", (40, 40)).save(bitmap, "BMP")
        for name, data in (("cut short", _picture()[:60]), ("not a picture", b"nope"), ("a kind it cannot read", bitmap.getvalue())):
            with self.subTest(name):
                inside = "data:image/png;base64," + base64.b64encode(data).decode()
                self.assertIn("pic", self.refuse(_with_picture(u="", p=inside, e=1), "animation.unreadable-picture"))

    def test_a_layer_whose_scene_or_picture_is_gone_is_refused(self):
        for kind in (0, 2):
            with self.subTest(kind=kind):
                lottie = _lottie(_square(_still([50, 25])), _layer(kind, refId="gone", w=100, h=50))
                self.assertIn("gone", self.refuse(lottie, "animation.missing-parts"))

    def test_a_scene_that_no_layer_shows_does_no_harm(self):
        spare = {"id": "spare", "layers": _with_text("AB")["layers"]}
        hidden = _layer(0, refId="spare", w=100, h=50, hd=True)
        frame = self.render(_lottie(_square(_still([50, 25])), hidden, assets=[spare]), fps=1)[0]
        self.assertEqual(frame.getpixel((50, 25)), RED)

    def test_scenes_that_contain_each_other_are_refused(self):
        inner = {"id": "loop", "layers": [_layer(0, refId="loop", w=100, h=50)]}
        self.refuse(_lottie(_layer(0, refId="loop", w=100, h=50), assets=[inner]), "animation.unreadable")

    def test_letters_of_another_style_do_not_count(self):
        lottie = _with_text("AB", "A", "B")
        for glyph in lottie["chars"]:
            glyph["style"] = "Bold"
        self.refuse(lottie, "animation.missing-font")

    def test_video_inside_an_animation_is_refused(self):
        self.refuse(_lottie(_square(_still([50, 25])), _layer(9, refId="clip")), "animation.unsupported-video")

    def test_an_impossible_size_or_length_is_refused_before_drawing(self):
        square = _square(_still([50, 25]))
        for name, lottie, settings in (("tall", _lottie(square, w=10, h=50000), {"width": 4096}),
                                       ("large", _lottie(square, w=60000, h=60000), {}),
                                       ("days long", _lottie(square, op=1e7), {})):
            with self.subTest(name):
                self.refuse(lottie, "animation.too-large", **settings)

    def test_a_tiny_animation_is_still_one_pixel_wide(self):
        self.assertEqual(self.render(_lottie({**_square(_still([0, 25]))}, w=0.4), fps=1)[0].size, (1, 50))

    def test_the_animation_the_package_starts_with_is_drawn(self):
        for manifest in ({"activeAnimationId": "second"}, {"initial": {"animation": "second"}}):
            with self.subTest(manifest):
                data = io.BytesIO()
                with zipfile.ZipFile(data, "w") as archive:
                    archive.writestr("manifest.json", json.dumps({**manifest, "animations": [{"id": "first"}, {"id": "second"}]}))
                    archive.writestr("animations/first.json", json.dumps(_lottie(_square(_still([10, 10])))))
                    archive.writestr("animations/second.json", json.dumps(_lottie(_square(_still([50, 25])))))
                self.assertEqual(self.render(data.getvalue(), fps=1)[0].getbbox(), (40, 15, 60, 35))

    def test_damaged_animations_are_refused_as_damaged(self):
        square = _square(_still([50, 25]))
        no_layers = _lottie()
        del no_layers["layers"]
        for name, lottie in (("endless", _lottie(square, op=float("inf"))), ("no width", _lottie(square, w=float("nan"))),
                             ("no layers", no_layers), ("layer without a type", _lottie({"ks": {}})),
                             ("asset without a name", _lottie(_layer(2, refId="pic"), assets=[{"w": 1}])),
                             ("text without words", _lottie(_layer(5)))):
            with self.subTest(name):
                self.refuse(lottie, "animation.unreadable" if name != "asset without a name" else "animation.missing-parts")


    def test_a_damaged_picture_that_no_layer_shows_does_no_harm(self):
        spare = {"id": "spare", "w": 40, "h": 40, "u": "", "p": "data:image/png;base64,bm9wZQ==", "e": 1}
        frame = self.render(_lottie(_square(_still([50, 25])), assets=[spare]), fps=1)[0]
        self.assertEqual(frame.getpixel((50, 25)), RED)


if __name__ == "__main__":
    unittest.main()
