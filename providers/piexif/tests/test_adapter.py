import base64
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import wave
import zlib
from pathlib import Path

import av
import fitz
import piexif
from mutagen.apev2 import APEv2
from mutagen.flac import FLAC, Picture
from mutagen.wave import RiffFile
from PIL import ExifTags, Image, ImageCms, PngImagePlugin

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import adapter  # noqa: E402


class TestPiexifAdapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.jpg = os.path.join(self.tmp.name, "photo.jpg")
        Image.new("RGB", (64, 48), (120, 80, 40)).save(self.jpg, format="JPEG")

    def tearDown(self):
        self.tmp.cleanup()

    def test_mp4_properties_follow_the_tracks(self):
        clip = Path(__file__).resolve().parents[3] / "conformance" / "fixtures" / "video" / "clip.mp4"
        meta = adapter._read_metadata(str(clip))
        self.assertEqual(meta["kind"], "video")
        self.assertEqual((meta["width"], meta["height"]), (160, 120))
        self.assertEqual(meta["sample_rate"], 16000)
        self.assertAlmostEqual(meta["duration_sec"], 2.0, places=1)

        # Remux each track alone to keep the same extension without re-encoding.
        for kind in ("audio", "video"):
            with self.subTest(kind=kind):
                path = os.path.join(self.tmp.name, kind + ".mp4")
                with av.open(str(clip)) as src, av.open(path, "w") as dst:
                    stream = next(s for s in src.streams if s.type == kind)
                    output = dst.add_stream_from_template(stream)
                    for packet in src.demux(stream):
                        if packet.dts is not None:
                            packet.stream = output
                            dst.mux(packet)
                meta = adapter._read_metadata(path)
                self.assertEqual(meta["kind"], kind)
                self.assertEqual("width" in meta, kind == "video")
                self.assertEqual("sample_rate" in meta, kind == "audio")

    def test_flv_with_mp3_audio_reports_the_codec(self):
        # FLV discovers its streams during probing. The decoder may be named mp3float.
        path = os.path.join(self.tmp.name, "audio.flv")
        with av.open(path, "w") as dst:
            stream = dst.add_stream("mp3", rate=44100)
            frame = av.AudioFrame(format="s16", layout="mono", samples=4608)
            frame.sample_rate = 44100
            for plane in frame.planes:
                plane.update(bytes(plane.buffer_size))
            dst.mux(stream.encode(frame))
            dst.mux(stream.encode(None))
        meta = adapter._read_metadata(path)
        self.assertEqual((meta["kind"], meta["audio_codec"], meta["sample_rate"]), ("audio", "mp3", 44100))

    def test_title_edits_preserve_jpeg_and_webp_pixels_and_profile(self):
        image = Image.frombytes("RGB", (16, 16), bytes(range(256)) * 3)
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        exif = Image.Exif()
        exif[ExifTags.Base.DocumentName] = "Original"
        for ext in ("jpg", "webp"):
            with self.subTest(ext=ext):
                src = os.path.join(self.tmp.name, f"source.{ext}")
                image.save(src, quality=95, exif=exif, icc_profile=profile, dpi=(300, 240))
                tagged, _, _ = adapter._write_metadata(src, self.tmp.name, {"title": "Revised"})
                with Image.open(src) as original, Image.open(tagged) as result:
                    self.assertEqual(result.getexif()[ExifTags.Base.DocumentName], "Revised")
                    self.assertEqual(result.tobytes(), original.tobytes())
                    self.assertEqual(result.info.get("icc_profile"), profile)
                    if ext == "jpg":
                        self.assertEqual(result.info["dpi"], (300, 240))

    def test_strip_keeps_jpeg_quality_and_lossless_webp_pixels(self):
        image = Image.effect_noise((64, 64), 60).convert("RGB")
        jpg = os.path.join(self.tmp.name, "fine.jpg")
        webp = os.path.join(self.tmp.name, "exact.webp")
        image.save(jpg, quality=97, subsampling=0)
        image.save(webp, lossless=True)
        for src in (jpg, webp):
            with self.subTest(src=src):
                stripped, _, _ = adapter._strip_metadata(src, self.tmp.name, True, True)
                with Image.open(src) as original, Image.open(stripped) as result:
                    if src == jpg:
                        self.assertEqual(result.quantization, original.quantization)
                    else:
                        self.assertEqual(result.tobytes(), original.tobytes())

    def test_cmyk_jpeg_replaces_existing_exif(self):
        src = os.path.join(self.tmp.name, "print.jpeg")
        exif = Image.Exif()
        exif[ExifTags.Base.DocumentName] = "Original"
        Image.new("CMYK", (16, 16)).save(src, exif=exif)
        tagged, _, props = adapter._write_metadata(src, self.tmp.name, {"title": "Revised"})
        with Image.open(tagged) as result:
            self.assertEqual(result.mode, "CMYK")
            self.assertEqual(props["mode"], result.mode)
            self.assertEqual(sum(data.startswith(b"Exif\0\0") for _, data in result.applist), 1)
            self.assertEqual(result.getexif()[ExifTags.Base.DocumentName], "Revised")

    def test_write_keeps_unusual_exif(self):
        # Make, Orientation, an old Artist, then SceneType stored as BYTE (real cameras do this) and a private tag
        for order, magic in (("<", b"II*\0"), (">", b"MM\0*")):
            def entry(tag, kind, count, value):
                return struct.pack(order + "HHI", tag, kind, count) + value.ljust(4, b"\0")

            def long(value):
                return struct.pack(order + "I", value)

            main = [entry(0x10F, 129, 4, b"\xc3\xa9a\0"), entry(0x112, 3, 1, struct.pack(order + "H", 6)),
                    entry(0x13B, 2, 10, long(62)), entry(0x8769, 4, 1, long(72))]
            photo = [entry(0x9999, 2, 3, b"{}\0"), entry(0xA301, 1, 1, b"\1")]
            exif = (b"Exif\0\0" + magic + long(8) + struct.pack(order + "H", 4) + b"".join(main) + bytes(4)
                    + b"Old Name.\0" + struct.pack(order + "H", 2) + b"".join(photo) + bytes(4))
            for ext in ("jpg", "webp"):
                with self.subTest(order=order, ext=ext):
                    src = os.path.join(self.tmp.name, f"phone.{ext}")
                    Image.new("RGB", (8, 4), "red").save(src, exif=exif)
                    out, _, _ = adapter._write_metadata(src, self.tmp.name, {"author": "Dana Lee", "title": "A"})
                    with Image.open(src) as before, Image.open(out) as after:
                        self.assertEqual(before.getexif().get_ifd(0x8769)[0xA301], after.getexif().get_ifd(0x8769)[0xA301])
                        self.assertEqual(after.getexif().get_ifd(0x8769)[0x9999], "{}")
                        self.assertEqual({**before.getexif(), 0x13B: "Dana Lee", 0x10D: "A", 0x8769: 72},
                                         {**after.getexif(), 0x8769: 72})
                    with open(out, "rb") as f:
                        self.assertNotIn(b"Old Name", f.read())

    def test_short_replaced_text_does_not_remain_in_the_old_directory(self):
        for order, magic in (("<", b"II*\0"), (">", b"MM\0*")):
            data = magic + struct.pack(order + "IHHHI4sI", 8, 1, 0x13B, 2, 4, b"Mae\0", 0)
            tagged = adapter._exif_with_tags(data, {0x13B: "Dana"})
            self.assertNotIn(b"Mae", tagged)
            self.assertEqual(piexif.load(tagged)["0th"][0x13B], b"Dana")

    def test_write_does_not_erase_text_also_used_by_another_tag(self):
        # Two fields legitimately refer to the same text.
        data = (b"II*\0" + struct.pack("<IH", 8, 2) + struct.pack("<HHII", 0x10D, 2, 6, 38)
                + struct.pack("<HHII", 0x13B, 2, 6, 38) + bytes(4) + b"Alice\0")
        tags = piexif.load(adapter._exif_with_tags(data, {0x13B: "Dana"}))["0th"]
        self.assertEqual((tags[0x10D], tags[0x13B]), (b"Alice", b"Dana"))

    def test_write_refuses_unreadable_exif_instead_of_discarding_it(self):
        for data in (b"Exif\0\0II*\0\x08", b"II*\0" + struct.pack("<IH", 8, 1) +
                     struct.pack("<HHII", 0x13B, 2, 8, 2) + bytes(4)):
            with self.assertRaisesRegex(ValueError, "EXIF"):
                adapter._exif_with_tags(data, {0x13B: "Dana"})

    def test_edit_never_blanks_a_tiff_strip(self):
        src = os.path.join(self.tmp.name, "strip.tif")
        image = Image.new("L", (8, 2), 70)
        image.save(src, tiffinfo={0x13B: "Old Name"})
        with Image.open(src) as im:
            strip = im.tag_v2[273][0]
        with open(src, "rb") as f:
            data = bytearray(f.read())
        artist = data.index(struct.pack("<HHI", 0x13B, 2, 9))
        struct.pack_into("<I", data, artist + 8, strip)
        with open(src, "wb") as f:
            f.write(data)
        out, _, _ = adapter._write_metadata(src, self.tmp.name, {"author": "Lee"})
        with Image.open(out) as result:
            self.assertEqual(result.tobytes(), image.tobytes())
            self.assertEqual(result.tag_v2[0x13B], "Lee")

    def test_tiff_write_keeps_camera_details_and_pixels(self):
        src = os.path.join(self.tmp.name, "scan.tif")
        exif = Image.Exif()
        exif[0x112] = 6
        exif.get_ifd(0x8769)[0x9003] = "2024:01:02 03:04:05"
        exif.load(exif.tobytes())  # Pillow writes this part to a TIFF only when it was read from a file
        Image.effect_noise((32, 16), 90).convert("RGB").save(src, exif=exif, dpi=(300, 300))
        out, _, props = adapter._write_metadata(src, self.tmp.name, {"author": "Dana", "title": "Scan"})
        with Image.open(src) as before, Image.open(out) as after:
            self.assertEqual({**before.tag_v2, 0x13B: "Dana", 0x10D: "Scan"}, dict(after.tag_v2))
            self.assertEqual(dict(after.getexif().get_ifd(0x8769)), {0x9003: "2024:01:02 03:04:05"})
            self.assertEqual(before.tobytes(), after.tobytes())
            self.assertEqual((props["width"], props["height"]), (16, 32))

    def test_full_jpeg_metadata_is_reported(self):
        exif = piexif.dump({"Exif": {piexif.ExifIFD.MakerNote: bytes(65400)}})
        Image.new("RGB", (8, 8)).save(self.jpg, exif=exif)
        with self.assertRaisesRegex(ValueError, "fills the space a JPEG allows"):
            adapter._write_metadata(self.jpg, self.tmp.name, {"author": "Dana " * 60})

    def test_read_reports_tiff_title_and_author(self):
        src = os.path.join(self.tmp.name, "scan.tiff")
        Image.new("RGB", (8, 8)).save(src)
        tagged, _, _ = adapter._write_metadata(src, self.tmp.name, {"title": "Scan", "author": "Alice"})
        tags = adapter._read_metadata(tagged)["tags"]["exif"]
        self.assertEqual((tags["0th.DocumentName"], tags["0th.Artist"]), ("Scan", "Alice"))
        self.assertNotIn("0th.StripOffsets", tags)

    def test_png_edits_keep_palette_transparency_and_unrelated_text(self):
        src = os.path.join(self.tmp.name, "indexed.png")
        im = Image.new("P", (2, 1))
        im.putpalette([255, 0, 0, 0, 255, 0])
        im.putpixel((1, 0), 1)
        tags = PngImagePlugin.PngInfo()
        tags.add_text("Author", "Alice")
        im.save(src, transparency=1, pnginfo=tags)
        tagged, _, _ = adapter._write_metadata(src, self.tmp.name, {"title": "Test"})
        with Image.open(tagged) as result:
            self.assertEqual(result.text, {"Author": "Alice", "Title": "Test"})
        for orient in (True, False):
            stripped, _, _ = adapter._strip_metadata(tagged, self.tmp.name, True, orient)
            with Image.open(stripped) as result, Image.open(src) as original:
                self.assertEqual(result.text, {})
                self.assertEqual(result.convert("RGBA").tobytes(), original.convert("RGBA").tobytes())

    def test_png_edits_keep_exif_and_resolution(self):
        src = os.path.join(self.tmp.name, "rotated.png")
        exif = Image.Exif()
        exif[0x112] = 6
        exif.get_ifd(0x8769)[0x9003] = "2024:01:02 03:04:05"
        Image.new("RGB", (8, 4), "red").save(src, exif=exif, dpi=(300, 300))
        out, _, _ = adapter._write_metadata(src, self.tmp.name, {"author": "Dana"})
        with Image.open(src) as before, Image.open(out) as after:
            before.load(), after.load()
            self.assertEqual(after.info["exif"], before.info["exif"])
            self.assertEqual(after.info["dpi"], before.info["dpi"])
            self.assertEqual(after.text["Author"], "Dana")

    def test_metadata_edits_cannot_silently_drop_frames_or_pass_through(self):
        path = os.path.join(self.tmp.name, "animated.png")
        Image.new("RGB", (2, 2)).save(path, save_all=True, append_images=[Image.new("RGB", (2, 2), "red")])
        for src in (path, os.path.join(self.tmp.name, "unknown.bin")):
            if src != path:
                with open(src, "wb") as f:
                    f.write(b"private")
            with self.assertRaises(ValueError):
                adapter._strip_metadata(src, self.tmp.name, True, True)
            with self.assertRaises(ValueError):
                adapter._write_metadata(src, self.tmp.name, {"author": "Alice"})

    def test_wave_tags_round_trip(self):
        src = os.path.join(self.tmp.name, "clip.wav")
        with wave.open(src, "wb") as f:
            f.setparams((1, 2, 8000, 0, "NONE", ""))
            f.writeframes(bytes(range(256)))
        with open(src, "r+b") as f:
            riff = RiffFile(f)
            riff.insert_chunk("LIST", b"adtl")
            f.seek(0)
            original = f.read()
            riff.insert_chunk("LIST", b"INFO").insert_chunk("IART", b"Alice\0")
            riff.insert_chunk("LIST", b"INFO").insert_chunk("INAM", b"Private\0")
        tagged, _, _ = adapter._write_metadata(src, self.tmp.name, {"title": "Music", "description": "Test"})
        self.assertCountEqual(adapter._read_metadata(tagged)["tags"].values(), ["Music", "Test"])
        stripped, _, _ = adapter._strip_metadata(tagged, self.tmp.name, True, True)
        self.assertEqual(adapter._read_metadata(stripped)["tags"], {})
        with open(stripped, "rb") as f:
            self.assertEqual(f.read(), original)

    def test_strip_keeps_the_print_size_and_tiff_compression(self):
        for ext, options in (("jpg", {}), ("png", {}), ("bmp", {}), ("tif", {"compression": "tiff_lzw"})):
            for orientation in (1, 6):
                if ext == "bmp" and orientation != 1:
                    continue
                exif = Image.Exif()
                exif[274], exif[315] = orientation, "Private Person"
                src = os.path.join(self.tmp.name, f"print.{ext}")
                extra = {} if ext == "bmp" else {"exif": exif}
                Image.new("RGB", (60, 40), "red").save(src, dpi=(300, 150), **extra, **options)
                out = adapter.invoke({"capability": "media.metadata.strip@1", "inputs": {"file": {"path": src}},
                                      "output_dir": self.tmp.name})["outputs"]["file"]["path"]
                with self.subTest(ext=ext, orientation=orientation), Image.open(out) as im:
                    x, y = im.info["dpi"]
                    want = (300, 150) if orientation == 1 else (150, 300)
                    self.assertEqual((round(x), round(y)), want)
                    self.assertEqual(im.size, (60, 40) if orientation == 1 else (40, 60))
                    self.assertNotIn(315, im.getexif())
                    if ext == "tif":
                        self.assertEqual(im.info["compression"], "tiff_lzw")

    def test_strip_removes_flac_artwork(self):
        path = os.path.join(self.tmp.name, "song.flac")
        # a FLAC header alone: 44.1 kHz, stereo, 16-bit, no samples
        info = (4096).to_bytes(2, "big") * 2 + bytes(6) + (44100 << 44 | 1 << 41 | 15 << 36).to_bytes(8, "big") + bytes(16)
        with open(path, "wb") as f:
            f.write(b"fLaC\x80" + len(info).to_bytes(3, "big") + info)
        song = FLAC(path)
        song["artist"] = ["Jane Roe"]
        cover = Picture()
        cover.type, cover.mime, cover.desc, cover.data = 3, "image/jpeg", "Jane at home", b"\xff\xd8\xff\xd9"
        song.add_picture(cover)
        song.save()
        stripped, _, _ = adapter._strip_metadata(path, self.tmp.name, True, True)
        clean = FLAC(stripped)
        self.assertFalse(clean.tags)
        self.assertEqual(clean.pictures, [])
        with open(stripped, "rb") as f:
            self.assertNotIn(b"Jane", f.read())

    def video(self, name, fragment=b""):
        """A video whose second track records where it was filmed, as action cameras do."""
        def box(kind, *parts):
            body = b"".join(parts)
            return struct.pack(">I4s", len(body) + 8, kind) + body

        def track(handler, offset):
            table = box(b"stbl", box(b"stsz", struct.pack(">5I", 0, 0, 2, 4, 6)),
                        box(b"stsc", struct.pack(">5I", 0, 1, 1, 2, 1)), box(b"stco", struct.pack(">3I", 0, 1, offset)))
            return box(b"trak", box(b"mdia", box(b"mdhd", bytes(4), b"DATEDATE", bytes(12)),
                                    box(b"hdlr", bytes(8), handler, bytes(12), b"Jane Roe\0"), box(b"minf", table)))

        path = os.path.join(self.tmp.name, name)
        start = box(b"ftyp", b"isom" + bytes(4))
        played = box(b"mdat", b"PICTURES!!", b"GPS40.6892")
        place = b"+40.6892-074.0445/"
        with open(path, "wb") as f:
            f.write(start + played + box(
                b"moov", box(b"mvhd", bytes(4), b"DATEDATE", bytes(88)), track(b"vide", len(start) + 8), track(b"meta", len(start) + 18),
                box(b"udta", box(b"\xa9xyz", struct.pack(">HH", len(place), 0), place)), box(b"meta", b"Jane Roe"))
                + box(b"uuid", bytes(16), b"Jane Roe") + fragment)
        return path

    def test_strip_removes_location_names_and_dates_from_videos(self):
        for ext in ("mp4", "mov"):
            with self.subTest(ext=ext):
                src = self.video(f"clip.{ext}")
                stripped, _, _ = adapter._strip_metadata(src, self.tmp.name, True, True)
                with open(src, "rb") as a, open(stripped, "rb") as b:
                    before, after = a.read(), b.read()
                self.assertEqual(len(after), len(before))
                self.assertEqual(after.index(b"PICTURES!!"), before.index(b"PICTURES!!"))
                for text in (b"40.6892", b"Jane Roe", b"DATE"):
                    self.assertIn(text, before)
                    self.assertNotIn(text, after)

    def test_strip_refuses_videos_it_cannot_clean(self):
        broken = os.path.join(self.tmp.name, "broken.mp4")
        with open(broken, "wb") as f:
            f.write(b"not a video")
        for src in (broken, self.video("live.mp4", struct.pack(">I4s", 8, b"moof"))):
            with self.subTest(src=src), self.assertRaises(ValueError):
                adapter._strip_metadata(src, self.tmp.name, True, True)

    def test_strip_cleans_pictures_and_comments_inside_a_pdf(self):
        photo, src = (os.path.join(self.tmp.name, name) for name in ("gps.jpg", "report.pdf"))
        Image.effect_noise((64, 48), 60).save(photo, exif=piexif.dump({"0th": {piexif.ImageIFD.Artist: b"Jane Roe"}}), comment=b"Jane Roe")
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_image(fitz.Rect(100, 100, 200, 200), filename=photo)
            page.add_text_annot((72, 72), "keep this").set_info(title="Jane Roe")
            field = fitz.Widget()
            field.field_type, field.field_name, field.rect = fitz.PDF_WIDGET_TYPE_TEXT, "email", fitz.Rect(72, 300, 200, 320)
            page.add_widget(field)
            xml = doc.get_new_xref()
            doc.update_object(xml, "<</Type/Metadata/Subtype/XML>>")
            doc.update_stream(xml, b"<a>Jane Roe</a>")
            doc.xref_set_key(page.xref, "Metadata", f"{xml} 0 R")
            doc.save(src)
        stripped, _, _ = adapter._strip_metadata(src, self.tmp.name, True, True)
        with fitz.open(src) as before, fitz.open(stripped) as after:
            self.assertEqual(after[0].get_pixmap().samples, before[0].get_pixmap().samples)
            self.assertEqual([a.info["content"] for a in after[0].annots()], ["keep this"])
            self.assertEqual([w.field_name for w in after[0].widgets()], ["email"])
            for xref in range(1, after.xref_length()):
                self.assertNotIn("Jane Roe", after.xref_object(xref))
                if after.xref_is_stream(xref):
                    self.assertNotIn(b"Jane Roe", after.xref_stream_raw(xref) + after.xref_stream(xref))

    def test_strip_removes_names_kept_outside_the_id3_tag(self):
        wav, aiff, mp3 = (os.path.join(self.tmp.name, f"note.{ext}") for ext in ("wav", "aiff", "mp3"))
        name = b"Jane Roe"
        body = b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16) + b"data" + struct.pack("<I", 4) + b"\1\2\3\4"
        body += b"".join(kind + struct.pack("<I", 8) + name for kind in (b"bext", b"iXML"))
        with open(wav, "wb") as f:
            f.write(b"RIFF" + struct.pack("<I", len(body)) + body)
        rate = bytes.fromhex("400bfa00000000000000")
        body = b"AIFFCOMM" + struct.pack(">IhIh", 18, 1, 2, 16) + rate + b"SSND" + struct.pack(">III", 12, 0, 0) + b"\1\2\3\4"
        body += b"".join(kind + struct.pack(">I", 8) + name for kind in (b"NAME", b"AUTH", b"(c) "))
        with open(aiff, "wb") as f:
            f.write(b"FORM" + struct.pack(">I", len(body)) + body)
        with open(mp3, "wb") as f:
            f.write((b"\xff\xfb\x90\x00" + bytes(413)) * 8)
        tags = APEv2()
        tags["Artist"] = "Jane Roe"
        tags.save(mp3)
        for src in (wav, aiff, mp3):
            with self.subTest(src=src):
                stripped, _, _ = adapter._strip_metadata(src, self.tmp.name, True, True)
                with open(stripped, "rb") as f:
                    data = f.read()
                self.assertNotIn(name, data)
                self.assertIn(b"\xff\xfb\x90\x00" if src == mp3 else b"\1\2\3\4", data)

    def test_strip_checks_chunk_tables_before_erasing_location(self):
        data = Path(self.video("clip.mp4")).read_bytes()
        index = data.rindex(b"stco")
        start = data.index(b"PICTURES!!")
        for label, at, number in (
            ("shared with video", index + 12, start), ("overlap", index + 12, start + 9),
            ("past media", index + 12, start + 11), ("inside header", index + 12, 4),
            ("missing offset", index + 8, 0), ("missing samples", data.rindex(b"stsz") + 12, 1),
            ("incomplete run", data.rindex(b"stsc") + 16, 1), ("bad run", data.rindex(b"stsc") + 12, 2),
            ("short date header", data.index(b"mdhd") - 4, 12)):
            with self.subTest(label=label):
                path = Path(self.tmp.name, "damaged.mp4")
                path.write_bytes(data[:at] + struct.pack(">I", number) + data[at + 4:])
                with self.assertRaises(ValueError):
                    adapter._strip_metadata(str(path), self.tmp.name, True, True)
                self.assertFalse(Path(self.tmp.name, "stripped.mp4").exists())

    def test_fixed_samples_and_64_bit_offsets_follow_every_chunk_run(self):
        source = io.BytesIO()
        tables = {}

        def table(key, code, *values):
            start = source.tell()
            source.write(struct.pack(">I" + code, 0, *values))
            tables[key] = start, source.tell()

        table(b"stsz", "II", 5, 5)
        table(b"co64", "IQQQ", 3, 2 ** 32, 2 ** 32 + 50, 2 ** 32 + 80)
        table(b"stsc", "7I", 2, 1, 2, 1, 3, 1, 1)
        start = 2 ** 32
        self.assertEqual(list(adapter._chunks(source, tables)),
                         [(start, start + 10), (start + 50, start + 60), (start + 80, start + 85)])
        with self.assertRaises(ValueError):
            adapter._check_tracks(source, [tables], [(start, start + 82)])

    def test_strip_cleans_wrapped_progressive_photos_without_changing_pixels(self):
        path = Path(self.tmp.name, "wrapped.pdf")
        photo = io.BytesIO()
        Image.effect_noise((80, 48), 60).save(photo, "JPEG", progressive=True, exif=piexif.dump({
            "0th": {piexif.ImageIFD.Artist: b"Jane Roe"}, "GPS": {piexif.GPSIFD.GPSLatitudeRef: b"N",
            piexif.GPSIFD.GPSLatitude: ((40, 1), (22, 1), (3, 1))}}))
        jpeg = photo.getvalue()
        # Comments can also appear between scans of a progressive JPEG.
        at = jpeg.rindex(b"\xff\xda")
        jpeg = jpeg[:at] + b"\xff\xfe\x00\x0aJane Roe" + jpeg[at:]
        for filters, payload in (("/DCTDecode", jpeg), ("[/ASCII85Decode/DCTDecode]", base64.a85encode(jpeg) + b"~>"),
                                 ("[/ASCIIHexDecode/DCTDecode]", jpeg.hex().encode() + b">"),
                                 ("[/FlateDecode/DCTDecode]", zlib.compress(jpeg))):
            with self.subTest(filters=filters), fitz.open() as doc:
                page = doc.new_page()
                image = page.insert_image(fitz.Rect(0, 0, 160, 96), stream=jpeg)
                doc.update_stream(image, payload, compress=False)
                ref = doc.get_new_xref()
                doc.update_object(ref, filters)
                doc.xref_set_key(image, "Filter", f"{ref} 0 R")
                doc.save(path)
                stripped, _, _ = adapter._strip_metadata(str(path), self.tmp.name, True, True)
                with fitz.open(path) as before, fitz.open(stripped) as after:
                    self.assertEqual(before[0].get_pixmap().samples, after[0].get_pixmap().samples)
                    cleaned = after.extract_image(after[0].get_images()[0][0])["image"]
                    self.assertNotIn(b"Jane Roe", cleaned)
                    self.assertNotIn(b"Exif\0", cleaned)

    def test_strip_cleans_inline_jpegs_in_pages_and_forms(self):
        photo = io.BytesIO()
        Image.effect_noise((80, 48), 60).save(photo, "JPEG", exif=piexif.dump({
            "0th": {piexif.ImageIFD.Artist: b"Jane Roe"}, "GPS": {piexif.GPSIFD.GPSLatitudeRef: b"N"}}))
        for nested in (False, True):
            with self.subTest(nested=nested), fitz.open() as doc:
                page = doc.new_page(width=200, height=160)
                page.insert_text((14, 28), "Keep this")
                data = (b"q 160 0 0 96 10 18 cm BI /W 80 /H 48 /BPC 8 /CS /G /F [/A85 /DCT] ID\n"
                        + base64.a85encode(photo.getvalue()) + b"~>\nEI Q\n")
                if nested:
                    form = doc.get_new_xref()
                    doc.update_object(form, "<</Subtype/Form/Type/XObject/BBox[0 0 200 160]/Resources<<>>>>")
                    doc.update_stream(form, data)
                    resources = int(doc.xref_get_key(page.xref, "Resources")[1].split()[0])
                    doc.xref_set_key(resources, "XObject", f"<</Draw {form} 0 R>>")
                    data = b"q /Draw Do Q"
                ref = page.get_contents()[0]
                doc.update_stream(ref, doc.xref_stream(ref) + data)
                src = Path(self.tmp.name, "inline.pdf")
                doc.save(src)
                stripped, _, _ = adapter._strip_metadata(str(src), self.tmp.name, True, True)
                with fitz.open(stripped) as out:
                    self.assertEqual(page.get_pixmap().samples, out[0].get_pixmap().samples)
                    self.assertEqual(page.get_text(), out[0].get_text())
                    image = next(b["image"] for b in out[0].get_text("dict")["blocks"] if b["type"] == 1)
                    self.assertFalse(piexif.load(image)["GPS"])
                    self.assertNotIn(b"Jane Roe", image)

    def test_strip_removes_stacked_mp3_tags_and_keeps_every_frame(self):
        path = Path(self.tmp.name, "tagged.mp3")
        frames = (b"\xff\xfb\x90\x00" + bytes(413)) * 8
        for tagged in (False, True):
            path.write_bytes(frames)
            if tagged:
                path.write_bytes(frames + b"TAG" + b"Jane Roe".ljust(125, b"\0"))
                tags = APEv2()
                tags["Artist"] = "John Smith"
                tags.save(str(path))
            stripped, _, _ = adapter._strip_metadata(str(path), self.tmp.name, True, True)
            self.assertEqual(Path(stripped).read_bytes(), frames)

    def test_strip_keeps_wav_cues_and_pcm_only(self):
        def chunk(key, body):
            return key + struct.pack("<I", len(body)) + body + bytes(len(body) % 2)

        def riff(body):
            return chunk(b"RIFF", b"WAVE" + body)

        fmt = chunk(b"fmt ", struct.pack("<HHIIHH", 1, 1, 8000, 16000, 2, 16))
        audio = chunk(b"data", bytes(range(128)))
        cue = chunk(b"LIST", b"adtl" + chunk(b"labl", bytes(4) + b"Intro"))
        name = b"Jane Roe!"
        tags = chunk(b"LIST", b"INFO" + chunk(b"IART", name)) + chunk(b"bext", name)
        for kind in (b"ID3 ", b"id3 "):
            tags += chunk(kind, b"ID3\x03\x00\x00\x00\x00\x00\x00" + name)
        path = Path(self.tmp.name, "note.wav")
        path.write_bytes(riff(fmt + tags + cue + audio))
        # A short broadcast extension need not hide an otherwise valid PCM stream.
        props = adapter._read_metadata(str(path))
        self.assertEqual((props["sample_rate"], props["duration_sec"]), (8000, 0.008))
        stripped, _, _ = adapter._strip_metadata(str(path), self.tmp.name, True, True)
        self.assertEqual(Path(stripped).read_bytes(), riff(fmt + cue + audio))

    def test_read_keeps_wav_info_tags_without_id3(self):
        path = Path(self.tmp.name, "artist.wav")
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", ""))
            wav.writeframes(bytes(128))
        data = path.read_bytes() + b"LIST\x14\x00\x00\x00INFOIART\x08\x00\x00\x00Artist!\x00"
        path.write_bytes(data[:4] + struct.pack("<I", len(data) - 8) + data[8:])
        self.assertEqual(adapter._read_metadata(str(path))["tags"]["artist"], "Artist!")


    def test_write_read_strip(self):
        out_dir = os.path.join(self.tmp.name, "out")
        os.makedirs(out_dir)

        rw = adapter.invoke({
            "capability": "media.metadata.write@1",
            "inputs": {"file": {"path": self.jpg, "format": "jpg"}},
            "settings": {"author": "Alice", "copyright": "CC0", "description": "Test shot"},
            "output_dir": out_dir,
        })
        tagged = rw["outputs"]["file"]["path"]

        rr = adapter.invoke({
            "capability": "media.metadata.read@1",
            "inputs": {"file": {"path": tagged, "format": "jpg"}},
            "settings": {},
            "output_dir": out_dir,
        })
        with open(rr["outputs"]["metadata"]["path"], encoding="utf-8") as f:
            meta = json.load(f)
        self.assertEqual(meta["tags"]["exif"]["0th.Artist"], "Alice")

        rs = adapter.invoke({
            "capability": "media.metadata.strip@1",
            "inputs": {"file": {"path": tagged, "format": "jpg"}},
            "settings": {"keep_icc": True},
            "output_dir": out_dir,
        })
        stripped = rs["outputs"]["file"]["path"]
        rr2 = adapter.invoke({
            "capability": "media.metadata.read@1",
            "inputs": {"file": {"path": stripped, "format": "jpg"}},
            "settings": {},
            "output_dir": out_dir,
        })
        with open(rr2["outputs"]["metadata"]["path"], encoding="utf-8") as f:
            meta2 = json.load(f)
        self.assertNotIn("exif", meta2["tags"])

    def test_tiff_write_keeps_existing_text_tags(self):
        src = os.path.join(self.tmp.name, "owned.tif")
        Image.new("RGB", (8, 8)).save(src, tiffinfo={ExifTags.Base.Artist: "José".encode("utf-8"),
                                                     ExifTags.Base.Copyright: "(c) Alice",
                                                     ExifTags.Base.PageName: "Cover"})
        tagged, _, _ = adapter._write_metadata(src, self.tmp.name, {"title": "Scan"})
        with Image.open(tagged) as out:
            self.assertEqual(out.tag_v2[ExifTags.Base.PageName], "Cover")
        tags = adapter._read_metadata(tagged)["tags"]["exif"]
        self.assertEqual((tags["0th.DocumentName"], tags["0th.Artist"], tags["0th.Copyright"]),
                         ("Scan", "José", "(c) Alice"))

    def test_tiff_text_keeps_non_ascii_characters(self):
        src = os.path.join(self.tmp.name, "scan.tif")
        Image.new("RGB", (8, 8)).save(src)
        tagged, _, _ = adapter._write_metadata(src, self.tmp.name, {"title": "Café 日本", "author": "José"})
        with Image.open(tagged) as result:
            tags = result.getexif()
            for tag, expected in ((ExifTags.Base.DocumentName, "Café 日本"), (ExifTags.Base.Artist, "José")):
                self.assertEqual(tags[tag].encode("latin-1").decode("utf-8"), expected)


if __name__ == "__main__":
    unittest.main()
