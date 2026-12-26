"""Seamless patterns, run through the engine together with the utilities that already existed.

    .venv/bin/python -m unittest tests.test_pattern -v

Pictures are compared pixel by pixel: a file that is valid but blank, or has a visible join, fails.
"""
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "assembly"))
from compose import compose  # noqa: E402

FIXTURES = os.path.join(ROOT, "conformance", "fixtures")
STYLES = ("dots", "blobs", "stripes", "waves", "triangles", "hexagons")


def pixels(path):
    """(width, height, rows of RGBA tuples) from an 8-bit PNG, using only the standard library."""
    with open(path, "rb") as f:
        data = f.read()
    at, packed, header = 8, b"", None
    while at < len(data):
        length, kind = struct.unpack(">I4s", data[at:at + 8])
        chunk = data[at + 8:at + 8 + length]
        header = struct.unpack(">IIBBBBB", chunk) if kind == b"IHDR" else header
        packed += chunk if kind == b"IDAT" else b""
        at += length + 12
    width, height, depth, color = header[:4]
    assert depth == 8 and color in (2, 6), header
    step = 3 if color == 2 else 4
    raw, above, rows = zlib.decompress(packed), bytearray(width * step), []
    for y in range(height):
        start = y * (width * step + 1)
        kind, row = raw[start], bytearray(raw[start + 1:start + 1 + width * step])
        for i in range(len(row)):
            a, b, c = row[i - step] if i >= step else 0, above[i], above[i - step] if i >= step else 0
            p = a + b - c
            paeth = a if abs(p - a) <= abs(p - b) and abs(p - a) <= abs(p - c) else b if abs(p - b) <= abs(p - c) else c
            row[i] = (row[i] + (0, a, b, (a + b) // 2, paeth)[kind]) & 255
        above = row
        rows.append([tuple(row[i:i + step]) + (() if step == 4 else (255,)) for i in range(0, len(row), step)])
    return width, height, rows


def share_different(first, second):
    """The share of pixels that visibly differ."""
    pairs = [(a, b) for one, two in zip(first, second) for a, b in zip(one, two)]
    return sum(max(abs(x - y) for x, y in zip(a, b)) > 24 for a, b in pairs) / len(pairs)


class Patterns(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        system = compose(os.path.join(ROOT, "assembly", "default.yaml"))
        cls.registry, cls.pipeline = system["registry"], system["pipeline"]

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.palette = self.write("brand.palette", {"colors": ["#14213d", "#fca311", "#e5e5e5", "#3a6ea5"]})

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, name, payload):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        return path

    def run_block(self, block, source, **settings):
        return self.pipeline.run(block, [source], settings)[0]["output"]["path"]

    def render(self, vector):
        return pixels(self.run_block("vector.render.raster", vector))

    def pattern(self, **settings):
        return self.run_block("color.generate.pattern", self.palette, **{"size": 128, "cells": 4, **settings})

    def test_the_tile_is_what_an_endless_pattern_shows(self):
        # a single tile repeated as a background must match the middle of a picture drawn three tiles wide
        for style in STYLES:
            with self.subTest(style):
                across, down, tile = self.render(self.pattern(style=style))
                width, height, big = self.render(self.pattern(style=style, repeat=3))
                self.assertEqual((width, height), (3 * across, 3 * down))
                middle = [row[across:2 * across] for row in big[down:2 * down]]
                self.assertLess(share_different(tile, middle), 0.005)
                self.assertGreater(len({p for row in tile for p in row}), 2, "the tile is blank")

    def test_existing_svg_tools_keep_the_picture(self):
        for style in STYLES:
            for tool in ("vector.svg.optimize", "vector.svg.normalize"):
                with self.subTest(style=style, tool=tool):
                    source = self.pattern(style=style)
                    after = self.render(self.run_block(tool, source))[2]
                    self.assertLess(share_different(self.render(source)[2], after), 0.01)

    def test_cropping_to_content_leaves_the_tile_the_same_size(self):
        for style in STYLES:
            with self.subTest(style):
                source = self.pattern(style=style)
                cropped = self.render(self.run_block("vector.svg.crop-to-content", source))
                self.assertEqual(cropped[:2], self.render(source)[:2])

    def test_it_becomes_a_pdf(self):
        pdf = self.run_block("vector.convert.pdf", self.pattern(style="dots"))
        page = pixels(self.run_block("document.render.pages", pdf))[2]
        self.assertGreater(len({p for row in page for p in row}), 2)

    def test_a_palette_from_an_existing_utility_goes_straight_in(self):
        colour = self.write("colour.json", {"color": "#ff6600"})
        harmony = self.run_block("color.palette.harmony", colour, harmony="triad")
        made = self.run_block("color.generate.pattern", harmony, style="dots", shade=0)
        with open(harmony, encoding="utf-8") as f:
            wanted = {c["hex"] for c in json.load(f)["colors"]}
        with open(made, encoding="utf-8") as f:
            text = f.read()
        self.assertTrue(all(colour in text for colour in wanted), wanted)

    def test_the_picture_recipe_takes_its_colours_from_the_picture(self):
        image = os.path.join(FIXTURES, "image", "landscape.png")
        found = self.run_block("image.analyze.palette", image, colors=5)
        with open(found, encoding="utf-8") as f:
            wanted = [tuple(c["rgb"]) for c in json.load(f)["colors"]]
        rows = self.render(self.run_block("image.generate.pattern-from-image", image))[2]
        sample = [p for row in rows[::8] for p in row[::8]]
        near = sum(any(max(abs(a - b) for a, b in zip(p, w)) <= 48 for w in wanted) for p in sample)
        self.assertGreater(near / len(sample), 0.95)

    def test_the_wallpaper_recipe_makes_a_large_picture(self):
        width, height, rows = pixels(self.run_block("color.generate.wallpaper", self.palette))
        self.assertEqual((width, height), (2048, 2048))
        self.assertGreater(len({p for row in rows[::16] for p in row[::16]}), 3)


if __name__ == "__main__":
    unittest.main()
