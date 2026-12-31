import math
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

import pyvips

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import adapter


class TilePyramidTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root / "odd.png"

    def export(self, size, overlap):
        result = adapter.invoke({"capability": adapter.CAPABILITY, "output_dir": str(self.root),
                                 "inputs": {"image": {"path": str(self.source)}},
                                 "settings": {"tile_size": size, "overlap": overlap}})
        return Path(result["outputs"]["archive"]["path"])

    def test_edges_and_reconstruction(self):
        width, height = 257, 131
        pixels = bytes((x + y * 17) % 256 for y in range(height) for x in range(width))
        pyvips.Image.new_from_memory(pixels, width, height, 1, "uchar").write_to_file(str(self.source))
        for size, overlap in ((64, 0), (128, 3)):
            with self.subTest(size=size, overlap=overlap), zipfile.ZipFile(self.export(size, overlap)) as archive:
                descriptor = ET.fromstring(archive.read("image.dzi"))
                self.assertEqual(descriptor.attrib, {"TileSize": str(size), "Overlap": str(overlap), "Format": "png"})
                self.assertEqual(descriptor[0].attrib, {"Width": str(width), "Height": str(height)})
                expected = {"image.dzi"}
                last = math.ceil(math.log2(max(width, height)))
                for level in range(last + 1):
                    scale = 2 ** (last - level)
                    w, h = math.ceil(width / scale), math.ceil(height / scale)
                    for y in range(0, h, size):
                        for x in range(0, w, size):
                            name = f"image_files/{level}/{x // size}_{y // size}.png"
                            expected.add(name)
                            tile = pyvips.Image.new_from_buffer(archive.read(name), "")
                            left, top = max(0, x - overlap), max(0, y - overlap)
                            right, bottom = min(w, x + size + overlap), min(h, y + size + overlap)
                            self.assertEqual((tile.width, tile.height), (right - left, bottom - top))
                            if level == last:
                                region = b"".join(pixels[row * width + left:row * width + right]
                                                  for row in range(top, bottom))
                                self.assertEqual(bytes(tile.write_to_memory()), region)
                self.assertCountEqual(archive.namelist(), expected)

    def test_single_pixel_and_repeatability(self):
        pyvips.Image.black(1, 1).write_to_file(str(self.source))
        first = self.export(256, 1).read_bytes()
        self.assertEqual(first, self.export(256, 1).read_bytes())
        with zipfile.ZipFile(self.root / "tiles.zip") as archive:
            self.assertCountEqual(archive.namelist(), ["image.dzi", "image_files/0/0_0.png"])

    def test_unreadable_picture_leaves_no_archive(self):
        self.source.write_bytes(b"broken")
        with self.assertRaises(pyvips.Error):
            self.export(256, 1)
        self.assertFalse((self.root / "tiles.zip").exists())


if __name__ == "__main__":
    unittest.main()
