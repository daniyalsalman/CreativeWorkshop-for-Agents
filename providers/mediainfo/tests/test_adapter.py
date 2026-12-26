"""The report must be plain, true, and refuse files it cannot describe.

tracks.mkv is a made-up clip with 10-bit HDR video in wide pixels, two audio languages and a subtitle.
sideways.jpg is a made-up photo that a phone held upright would save: 64 by 48, marked as turned.
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTER = os.path.join(os.path.dirname(HERE), "src", "adapter.py")
ROOT = os.environ.get("CW_ROOT") or os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
FIXTURES = os.path.join(ROOT, "conformance", "fixtures")
CLIP = os.path.join(FIXTURES, "video", "clip.mp4")
sys.path.insert(0, os.path.dirname(ADAPTER))
import adapter  # noqa: E402
from pymediainfo import Track  # noqa: E402


def _track(kind, **facts):
    """A track as MediaInfo reports it: what it does not know is None."""
    track = Track(ElementTree.Element("track", {"type": kind}))
    track.__dict__.update(facts)
    return track


class InfoTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = folder.name

    def ask(self, path):
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": "media.probe.info@1", "settings": {}, "inputs": {"file": {"path": path}}, "output_dir": self.tmp}}
        done = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=json.dumps(request) + "\n",
                              capture_output=True, text=True, encoding="utf-8", check=True)
        return json.loads(done.stdout)

    def probe(self, *parts):
        reply = self.ask(os.path.join(*parts))
        self.assertNotIn("error", reply, reply.get("error"))
        output = reply["result"]["outputs"]["info"]
        with open(output["path"], encoding="utf-8") as f:
            return json.load(f), output["props"]

    def save(self, name, data):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_bad_requests_do_not_end_the_session_or_reuse_a_previous_id(self):
        requests = ['{"jsonrpc":"2.0","id":1,"method":"describe"}', "{", "[]",
                    '{"jsonrpc":"2.0","id":2,"method":[]}', '{"jsonrpc":"2.0","id":3,"method":"describe"}']
        done = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER],
                              input="\n".join(requests) + "\n", capture_output=True, text=True, check=True)
        replies = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, None, None, 2, 3])
        self.assertEqual([r["error"]["code"] for r in replies[1:4]], [-32700, -32600, -32600])
        self.assertEqual(replies[-1]["result"]["bindings"], ["media.probe.info@1"])
        self.assertRegex(replies[-1]["result"]["upstream_version"], r"^\d+\.\d+")

    def test_a_video_with_sound(self):
        info, props = self.probe(CLIP)
        self.assertEqual(info, {
            "kind": "video", "container": "MP4", "size_bytes": 32708, "duration_sec": 2.0, "bit_rate": 130832,
            "incomplete": False,
            "video": [{
                "codec": "H.264", "profile": "High@L1", "width": 160, "height": 120, "rotation": 0,
                "pixel_aspect_ratio": 1.0, "display_aspect_ratio": 1.333, "frame_rate": 15.0,
                "variable_frame_rate": False, "frames": 30, "bit_depth": 8, "chroma": "4:2:0", "color_primaries": None,
                "hdr": None, "hdr_metadata": None, "interlaced": False, "bit_rate": 69884, "duration_sec": 2.0}],
            "audio": [{
                "codec": "AAC", "channels": 1, "channel_layout": "M", "sample_rate": 16000, "bit_depth": None,
                "bit_rate": 50472, "duration_sec": 2.0, "language": None, "title": None, "default": True}],
            "subtitles": [], "images": []})
        self.assertEqual(props, {"kind": "video", "container": "MP4", "duration_sec": 2.0, "width": 160, "height": 120})

    def test_hdr_wide_pixels_languages_and_subtitles(self):
        info, _ = self.probe(HERE, "tracks.mkv")
        [video] = info["video"]
        self.assertEqual((video["codec"], video["bit_depth"], video["hdr"], video["color_primaries"]),
                         ("H.265", 10, "HLG", "BT.2020"))
        self.assertEqual((video["pixel_aspect_ratio"], video["display_aspect_ratio"], video["frame_rate"]),
                         (1.333, 1.778, 29.97))
        self.assertEqual([(a["codec"], a["language"], a["title"], a["channels"], a["bit_depth"], a["default"])
                          for a in info["audio"]],
                         [("AC-3", "en", "Original", 2, None, True), ("FLAC", "fr", None, 1, 16, False)])
        self.assertEqual(info["subtitles"], [{"format": "UTF-8", "language": "de", "title": None,
                                              "default": False, "forced": False}])

    def test_dolby_vision_is_hdr_even_when_the_curve_is_not_stated(self):
        track = SimpleNamespace(transfer_characteristics=None, hdr_format="Dolby Vision")
        self.assertEqual(adapter._hdr(track), "Dolby Vision")
        track.transfer_characteristics = "PQ"
        self.assertEqual(adapter._hdr(track), "PQ")

    def test_an_mp3_with_a_cover_is_sound_without_a_size(self):
        with open(os.path.join(HERE, "sideways.jpg"), "rb") as f:
            cover = b"\0image/jpeg\0\3\0" + f.read()
        picture = b"APIC" + len(cover).to_bytes(4, "big") + bytes(2) + cover
        tag = b"ID3\3\0\0" + bytes(len(picture) >> shift & 127 for shift in (21, 14, 7, 0)) + picture
        frame = bytes.fromhex("fffb90c0") + bytes(413)          # 128 kb/s, 44.1 kHz, mono, silent
        info, props = self.probe(self.save("quiet.mp3", tag + frame * 40))
        self.assertEqual((info["kind"], info["audio"][0]["codec"], info["audio"][0]["sample_rate"]), ("audio", "MP3", 44100))
        self.assertEqual(len(info["images"]), 1)
        self.assertNotIn("width", props)

    def test_a_bitmap_does_not_claim_24_bits_for_each_color(self):
        size = struct.pack("<IiiHH", 40, 8, 4, 1, 24) + bytes(24)
        info, _ = self.probe(self.save("old.bmp", b"BM" + struct.pack("<IHHI", 54 + 96, 0, 0, 54) + size + bytes(96)))
        self.assertEqual((info["images"][0]["width"], info["images"][0]["bit_depth"]), (8, None))

    def test_a_sideways_video_is_measured_as_it_is_seen(self):
        with open(CLIP, "rb") as f:
            data = bytearray(f.read())
        matrix = data.index(b"tkhd") + 44                # the first track is the video
        data[matrix:matrix + 20] = b"".join(n.to_bytes(4, "big", signed=True) for n in (0, 65536, 0, -65536, 0))
        info, props = self.probe(self.save("phone.mp4", data))
        self.assertEqual((info["video"][0]["width"], info["video"][0]["height"], info["video"][0]["rotation"]), (120, 160, 90))
        self.assertEqual((props["width"], props["height"]), (120, 160))

    def test_a_sideways_photo_is_measured_as_it_is_seen(self):
        info, _ = self.probe(HERE, "sideways.jpg")
        self.assertEqual(info["kind"], "image")
        self.assertEqual(info["images"], [{"codec": "JPEG", "width": 48, "height": 64, "rotation": 90, "frames": None,
                                           "bit_depth": 8, "color": "YUV"}])

    def test_sound_alone(self):
        info, props = self.probe(FIXTURES, "audio", "tone.wav")
        self.assertEqual((info["kind"], info["container"], info["audio"][0]["codec"], info["audio"][0]["bit_depth"]),
                         ("audio", "Wave", "PCM", 16))
        self.assertEqual(props, {"kind": "audio", "container": "Wave", "duration_sec": 2.0})

    def test_an_animated_gif_is_an_image(self):
        info, props = self.probe(FIXTURES, "image", "anim.gif")
        self.assertEqual((info["kind"], info["video"], info["duration_sec"]), ("image", [], 0.3))
        self.assertEqual((info["images"][0]["width"], info["images"][0]["frames"]), (32, 2))
        self.assertEqual((props["width"], props["height"]), (32, 24))

    def test_a_half_downloaded_file_is_marked(self):
        with open(os.path.join(FIXTURES, "audio", "tone.wav"), "rb") as f:
            whole = f.read()
        self.assertTrue(self.probe(self.save("part.wav", whole[:len(whole) // 2]))[0]["incomplete"])

    def test_a_name_in_any_language(self):
        path = os.path.join(self.tmp, "vidéo 日本.mp4")
        shutil.copy(CLIP, path)
        self.assertEqual(self.probe(path)[0]["kind"], "video")

    def test_a_broken_video_is_refused_as_broken(self):
        with open(CLIP, "rb") as f:
            data = f.read()
        sound_and_picture = data[data.index(b"mdat") - 4:]
        start = data[:data.index(b"ftyp") - 4 + data[3]] + sound_and_picture[:3000]     # the index never arrived
        error = self.ask(self.save("cut.mp4", start))["error"]["data"]
        self.assertEqual(error["code"], "media.damaged")

    def test_other_files_are_refused(self):
        for path in (os.path.join(FIXTURES, "document", "sample.pdf"), os.path.join(FIXTURES, "font", "sample.ttf"),
                     os.path.join(FIXTURES, "vector", "mark.svg"), self.save("fake.mp4", b"hello"),
                     self.save("empty.mp4", b"")):
            with self.subTest(os.path.basename(path)):
                self.assertEqual(self.ask(path)["error"]["data"]["code"], "media.not-media")


    def test_a_cover_kept_as_a_video_track_does_not_make_a_song_a_video(self):
        for name, stated, codec in (("V_MJPEG", {"format": "V_MJPEG"}, "JPEG"), ("PNG", {"format": "PNG"}, "PNG")):
            with self.subTest(name):
                cover = _track("Video", frame_count="1", default="No", width=64, height=48, **stated)
                info = self.report("Matroska", cover, _track("Audio", format="AAC"))
                self.assertEqual((info["kind"], info["video"], info["images"][0]["codec"]), ("audio", [], codec))
        moving = _track("Video", format="V_MJPEG", frame_count="50", default="No")
        self.assertEqual(self.report("Matroska", moving, _track("Audio", format="AAC"))["kind"], "video")

    def test_every_kind_of_animated_picture_is_an_image(self):
        for container in ("GIF", "APNG", "WebP"):
            with self.subTest(container):
                info = self.report(container, _track("Video", format=container, frame_count="5"))
                self.assertEqual((info["kind"], info["video"], info["images"][0]["frames"]), ("image", [], 5))

    def test_sound_with_a_compatible_core_reports_the_full_version(self):
        # MediaInfo writes both: the full sound first, then what older players hear.
        sound = _track("Audio", format="DTS", channel_s="8 / 6", sampling_rate="48000 / 24000", bit_depth="24 / 16",
                       bit_rate="Unknown / 1509000")
        audio = self.report("Matroska", sound)["audio"][0]
        self.assertEqual((audio["channels"], audio["sample_rate"], audio["bit_depth"], audio["bit_rate"]),
                         (8, 48000, 24, None))

    def test_sound_is_called_what_people_call_it(self):
        self.assertEqual(self.report("Matroska", _track("Audio", format="MLP FBA"))["audio"][0]["codec"], "TrueHD")

    def test_what_the_file_does_not_state_is_not_reported_as_no(self):
        info, _ = self.probe(FIXTURES, "audio", "tone.wav")
        self.assertIsNone(info["audio"][0]["default"])

    def test_unknown_or_nonfinite_metadata_does_not_invent_facts(self):
        video = _track("Video", frame_rate="Unknown", scan_type="Unknown", rotation="Unknown",
                       duration="N/A", pixel_aspect_ratio="NaN", bit_rate="inf")
        info = self.report("Matroska", video, _track("Audio", default="Unknown"))
        for key in ("frame_rate", "interlaced", "rotation", "duration_sec", "pixel_aspect_ratio", "bit_rate"):
            self.assertIsNone(info["video"][0][key], key)
        self.assertIsNone(info["audio"][0]["default"])

    def test_incomplete_webp_is_marked(self):
        # Keep the WebP container header, as if the transfer stopped before its first image.
        path = self.save("partial.webp", b"RIFF" + struct.pack("<I", 2000) + b"WEBP")
        general = _track("General", format="WebP")
        with mock.patch.object(adapter.MediaInfo, "parse", return_value=SimpleNamespace(tracks=[general, _track("Image")])):
            self.assertTrue(adapter._report(path)["incomplete"])

    def test_unverified_file_is_not_marked_complete(self):
        with open(os.path.join(FIXTURES, "image", "landscape.png"), "rb") as f:
            data = f.read()
        info, _ = self.probe(self.save("half.png", data[:len(data) // 2]))
        self.assertIsNone(info["incomplete"])

    def test_sound_that_outlasts_the_picture_shows_in_the_lengths(self):
        info = self.report("MPEG-4", _track("Video", format="AVC", duration="2000"), _track("Audio", format="AAC", duration="5000"))
        self.assertEqual((info["video"][0]["duration_sec"], info["audio"][0]["duration_sec"]), (2.0, 5.0))

    def report(self, container, *tracks):
        """The report on a file that MediaInfo describes with these tracks."""
        general = _track("General", format=container)
        with mock.patch.object(adapter.MediaInfo, "parse", return_value=SimpleNamespace(tracks=[general, *tracks])):
            return adapter._report(CLIP)


if __name__ == "__main__":
    unittest.main()
