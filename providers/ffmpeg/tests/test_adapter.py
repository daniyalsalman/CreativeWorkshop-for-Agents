"""Provider tests for FFmpeg adapter, run inside its own isolated environment.

    .cw/envs/ffmpeg/bin/python -I providers/ffmpeg/tests/test_adapter.py
"""
import array
import cmath
import filecmp
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
import wave
import xml.etree.ElementTree as ET
import zipfile
from unittest.mock import patch

import imageio_ffmpeg

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bleep import BleepTests, BleepTimeTests, BleepWordTests  # noqa: E402,F401

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_animatic import AnimaticFilmTests, AnimaticPlanTests  # noqa: E402,F401
from test_mono_compatibility import MonoCompatibilityTests  # noqa: E402,F401
import areas  # noqa: E402
import camera  # noqa: E402
import adapter  # noqa: E402
import animatic  # noqa: E402
import sound_mix  # noqa: E402
import speed_ramp  # noqa: E402
import camera_move  # noqa: E402
import slideshow  # noqa: E402
import chart_race  # noqa: E402
import frame_screen  # noqa: E402
import fit_size  # noqa: E402
import edit_blueprint as edits  # noqa: E402
import subtitle_sync  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_subtitle_readable import SubtitleReadableTests  # noqa: E402,F401

ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
# The macOS build writes DASH but cannot read it
DASH_READER = re.search(r"^ D\S* +dash ", subprocess.run([FFMPEG, "-hide_banner", "-demuxers"], capture_output=True, text=True).stdout, re.M)
# The libvmaf in the macOS build refuses a picture with a side of 32 pixels. Asked with the tool's n_threads=1.
TINY = ["-f", "lavfi", "-i", "testsrc2=size=32x32:duration=0.1"]
VMAF_SCORES_32 = b"invalid size (32x32)" not in subprocess.run(
    [FFMPEG, "-v", "error", *TINY, *TINY, "-lavfi", "libvmaf=n_threads=1", "-f", "null", "-"],
    capture_output=True).stderr


def face(path, start=0.0, end=4.0, size=60):
    """A face whose middle is at path(t), seen eight times a second."""
    times = [start + n / 8 for n in range(int((end - start) * 8) + 1)]
    return [(t, path(t) - size / 2, path(t) + size / 2) for t in times]


def cut_off_jpeg(path, out):
    """A JPEG that ends in its Huffman tables, as an interrupted download of one written by libjpeg does.
    Its size can still be read, but no picture can be decoded from it."""
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x200", "-frames:v", "1",
                    "-huffman", "optimal", path], check=True)
    with open(path, "rb") as f:
        data = f.read()
    size, tables = data.index(b"\xff\xc0"), data.index(b"\xff\xc4")    # FFmpeg writes the tables first, libjpeg the size
    length = int.from_bytes(data[size + 2:size + 4], "big")
    with open(out, "wb") as f:
        f.write(data[:tables] + data[size:size + 2 + length] + data[tables:tables + 150])
    return out

class SlideshowPlanTests(unittest.TestCase):
    def test_duplicate_beats_do_not_change_picture_order_or_end_time(self):
        options = dict(fps=10, seconds=1, first=2, every=2)
        runs = slideshow.plan(3, beats=[1, 1, 2, 3, 3, 4, 4], **options)
        self.assertEqual(runs, [(0, 20), (1, 20), (2, 10)])
        self.assertEqual(slideshow.plan(2, beats=[0, 0], fps=10, seconds=2), [(0, 20)])

    def test_beats_are_rounded_one_by_one_so_a_long_song_does_not_drift(self):
        beats = [n * 0.3013 for n in range(1, 600)]
        runs = slideshow.plan(3, fps=30, seconds=1, beats=beats, music=200)
        starts = [sum(frames for _, frames in runs[:n]) for n in range(1, len(runs))]
        self.assertLessEqual(max(abs(start / 30 - beat) for start, beat in zip(starts, beats)), 1 / 60 + 1e-9)

    def test_first_beat_and_beats_per_picture_choose_the_changes(self):
        runs = slideshow.plan(2, fps=10, seconds=1, every=2, first=2, beats=[1, 2, 3, 4, 5], music=6)
        self.assertEqual(runs, [(0, 20), (1, 20), (0, 20)])

    def test_without_music_every_picture_is_shown_once(self):
        self.assertEqual(slideshow.plan(3, fps=10, seconds=1.5), [(0, 15), (1, 15), (2, 15)])


class ChartRaceTests(unittest.TestCase):
    def table(self, text, encoding="utf-8"):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = os.path.join(folder, "table.csv")
        with open(path, "w", encoding=encoding, newline="") as f:
            f.write(text)
        return path

    def test_the_table_is_read_with_gaps_carried_forward(self):
        names, moments, rows = chart_race.read_table(self.table('Year,A,B\n2021,"1,200",\n2022,,5\n'))
        self.assertEqual((names, moments, rows), (["A", "B"], ["2021", "2022"], [[1200.0, 0.0], [1200.0, 5.0]]))

    def test_literal_inches_and_multiline_column_names(self):
        for header, expected in [('40";50", flat', ['40"', '50", flat']),
                                 ('"A, B, C,\nD";Total', ["A, B, C,\nD", "Total"])]:
            with self.subTest(header=header):
                text = f"Year;{header}\n2024;1;2\n2025;3;4\n"
                names, _, rows = chart_race.read_table(self.table(text))
                self.assertEqual(names, expected)
                self.assertEqual(rows, [[1, 2], [3, 4]])

    def test_multiline_headings_render_as_one_line(self):
        for line_break in ("\r\n", "\r", "\n"):
            with self.subTest(line_break=line_break):
                text = f'Year,"North{line_break}East",West\r\n2024,1,2\r\n2025,3,4\r\n'
                table = chart_race.read_table(self.table(text))
                drawing, _ = chart_race.script(*table, width=640, height=360, fps=10)
                self.assertIn("North East\n", drawing)
                self.assertNotIn("\r", drawing)

    def test_unquoted_punctuation_that_does_not_recur_in_the_rows(self):
        for sep, label in [(";", "North, East, West, South"), (",", "A;B;C;D"), ("\t", "A,B,C,D")]:
            with self.subTest(separator=sep):
                text = f'Year{sep}{label}{sep}Total\n2024{sep}1{sep}2\n2025{sep}3{sep}4\n'
                names, _, rows = chart_race.read_table(self.table(text))
                self.assertEqual(names, [label, "Total"])
                self.assertEqual(rows, [[1, 2], [3, 4]])

    def test_quoted_punctuation_does_not_choose_the_table_separator(self):
        for sep, label in ((";", "North, East, West, South"), ("\t", "A,B,C"), (",", "A;B;C;D")):
            text = f'\nYear{sep}"{label}"{sep}Total\n2024{sep}1{sep}2\n2025{sep}3{sep}4\n'
            names, _, rows = chart_race.read_table(self.table(text))
            self.assertEqual(names, [label, "Total"])
            self.assertEqual(rows, [[1, 2], [3, 4]])

    def test_decimal_commas_can_tie_the_number_of_column_separators(self):
        for ending in ("\n", "\r\n", "\r"):
            with self.subTest(ending=ending):
                text = ending.join(["Time;Sales, North, 1;South", '"2026; Q1";1,5;2,5', "2027;3,5;4,5"])
                names, periods, rows = chart_race.read_table(self.table(text))
                self.assertEqual(names, ["Sales, North, 1", "South"])
                self.assertEqual(periods, ["2026; Q1", "2027"])
                self.assertEqual(rows, [[1.5, 2.5], [3.5, 4.5]])

    def test_semicolons_in_the_first_column_do_not_change_a_comma_table(self):
        text = "Time;Month;Day,A,B\n2026;2;6,1,2\n2027;3;5,3,4\n"
        names, periods, rows = chart_race.read_table(self.table(text))
        self.assertEqual((names, periods, rows), (["A", "B"], ["2026;2;6", "2027;3;5"], [[1, 2], [3, 4]]))

    def test_semicolon_tables_are_read(self):
        names, _, rows = chart_race.read_table(self.table("Year;A;B\n1;2;3\n2;4;5\n"))
        self.assertEqual((names, rows), (["A", "B"], [[2.0, 3.0], [4.0, 5.0]]))

    def test_tables_saved_as_unicode_text_are_read(self):
        for encoding in ("utf-8-sig", "utf-16"):        # utf-16 with tabs is what Excel calls Unicode Text
            with self.subTest(encoding=encoding):
                names, moments, rows = chart_race.read_table(self.table("Year\tZ\u00fcrich\tB\n1\t2\t3\n2\t4\t5\n", encoding))
                self.assertEqual((names, moments, rows), (["Z\u00fcrich", "B"], ["1", "2"], [[2.0, 3.0], [4.0, 5.0]]))
        for encoding in ("cp1252", "utf-16"):
            path = self.table("Year,Z\u00fcrich,B\n1,2,3\n2,4,5\n", encoding)
            if encoding == "utf-16":
                with open(path, "ab") as f:
                    f.write(b"\0")                      # half a letter: the file was cut off
            with self.subTest(damaged=encoding), self.assertRaisesRegex(ValueError, "save it as CSV UTF-8"):
                chart_race.read_table(path)

    def test_comma_decimals_require_valid_thousands_groups(self):
        _, _, rows = chart_race.read_table(self.table("Year;A;B\n2020;1.234.567,8;0,25\n2021;2,1;3\n"))
        self.assertEqual(rows[0], [1234567.8, 0.25])
        for number in ("1.23,4", "1.2.3,4", "1..234,5", "1.23.456,7"):
            with self.subTest(number=number), self.assertRaisesRegex(ValueError, "row 2"):
                chart_race.read_table(self.table(f"Year;A;B\n2020;{number};1\n2021;3;4\n"))

    def test_comma_decimals_are_not_read_as_thousands(self):
        _, _, rows = chart_race.read_table(self.table("Year;A;B\n2020;1,5;12\n2021;2,25;1.234,5\n"))
        self.assertEqual(rows, [[1.5, 12.0], [2.25, 1234.5]])
        _, _, rows = chart_race.read_table(self.table('Year,A,B\n2020,"1,200","1,234,567.5"\n2021,3,4\n'))
        self.assertEqual(rows[0], [1200.0, 1234567.5])
        for text in ('Year,A,B\n2020,"1,5",2\n2021,3,4\n', "Year\tA\tB\n2020\t2,25\t2\n2021\t3\t4\n"):
            with self.subTest(text), self.assertRaisesRegex(ValueError, "decimal point"):
                chart_race.read_table(self.table(text))

    def test_tables_that_cannot_race_are_refused_with_the_reason(self):
        for text, reason in (("Year,A,B\n1,2,3\n", "two rows"), ("Year,A\n1,2\n2,3\n", "two named"),
                             ("Year,A,A\n1,2,3\n2,3,4\n", "same name"), ("Year,A,B\n1,x,3\n2,3,4\n", "not a number"),
                             ("Year,A,B\n1,-1,3\n2,3,4\n", "zero or more"), ("Year,A,B\n1,0,0\n2,0,0\n", "zero")):
            with self.subTest(reason), self.assertRaisesRegex(ValueError, reason):
                chart_race.read_table(self.table(text))

    def test_values_move_evenly_and_bars_glide_past_each_other(self):
        shots = list(chart_race.frames([[10, 0], [10, 20]], fps=10, seconds_per_row=1, hold=1))
        self.assertEqual(len(shots), 20)
        self.assertEqual(shots[0], (0, [10, 0], [0.0, 1.0]))
        self.assertAlmostEqual(shots[5][1][1], 10)
        places = [shot[2][1] for shot in shots]
        self.assertEqual(places, sorted(places, reverse=True))
        self.assertTrue(any(0.1 < place < 0.9 for place in places))
        self.assertLess(places[-1], 0.01)

    def test_race_reaches_the_last_row_without_a_hold(self):
        rows = [[100, 0], [0, 100]]
        shots = list(chart_race.frames(rows, fps=10, seconds_per_row=1, hold=0))
        self.assertEqual(len(shots), 10)
        self.assertEqual(shots[0][:2], (0, rows[0]))
        self.assertEqual(shots[-1][:2], (1, rows[-1]))

    def test_a_race_that_is_too_long_is_refused(self):
        with self.assertRaises(OverflowError):
            next(chart_race.frames([[1, 2]] * 100, fps=10, seconds_per_row=10, hold=0))

    def test_grid_lines_use_round_steps(self):
        self.assertEqual([chart_race.nice_step(n) for n in (8, 100, 1700, 0.9)], [2, 50, 500, 0.5])

    def test_colours_and_words_are_safe_in_the_drawing(self):
        self.assertEqual(chart_race.ass_color("#f80"), "&H0088FF&")
        with self.assertRaises(ValueError):
            chart_race.ass_color("red")
        drawing, _ = chart_race.script(["{\\b1}A", "B"], ["1", "2"], [[1, 2], [3, 4]], width=640, height=360, fps=10)
        self.assertNotIn("{\\b1}", drawing)

    def test_only_the_leading_bars_are_drawn(self):
        drawing, total = chart_race.script(["Ant", "Bee", "Cat"], ["1", "2"], [[3, 2, 1], [3, 2, 1]],
                                           width=640, height=360, fps=10, bars=2, hold=0)
        self.assertEqual(total, 10)
        self.assertEqual((drawing.count("}Ant\n"), drawing.count("}Cat\n")), (10, 0))


class FrameScreenPlanTests(unittest.TestCase):
    def test_zooms_are_filled_in_and_read_from_text(self):
        self.assertEqual(frame_screen.read_zooms('[{"at": 1}]'),
                         [{"at": 1.0, "duration": 2.5, "x": 0.5, "y": 0.5, "zoom": 2.0}])
        self.assertEqual(frame_screen.read_zooms(""), [])

    def test_zooms_that_cannot_be_followed_are_refused_with_the_reason(self):
        for value, reason in (("{", "JSON"), ({"at": 1}, "list"), ([{"x": 0.5}], "needs a time"),
                              ([{"at": 1, "speed": 2}], "unknown fields: speed"), ([{"at": 1, "x": 2}], "from 0 to 1"),
                              ([{"at": 1, "zoom": True}], "number"), ([{"at": 3}, {"at": 1}], "time order"),
                              ([{"at": n} for n in range(33)], "at most 32")):
            with self.subTest(reason), self.assertRaisesRegex(ValueError, reason):
                frame_screen.read_zooms(value)

    def test_a_zoom_moves_in_holds_and_moves_out(self):
        path = frame_screen.camera_path(frame_screen.read_zooms([{"at": 1, "duration": 3}]), 0.5)
        self.assertEqual([(f["t"], f["zoom"]) for f in path], [(1, 1), (1.5, 2), (3.5, 2), (4, 1)])

    def test_zooms_that_overlap_glide_without_zooming_out(self):
        zooms = frame_screen.read_zooms([{"at": 1, "duration": 3, "x": 0.2}, {"at": 3, "x": 0.8, "zoom": 3}])
        path = frame_screen.camera_path(zooms, 0.5)
        self.assertEqual([(f["t"], f["zoom"], f["x"]) for f in path],
                         [(1, 1, 0.2), (1.5, 2, 0.2), (3, 2, 0.2), (3.5, 3, 0.8), (5, 3, 0.8), (5.5, 1, 0.8)])

    def test_times_of_the_camera_always_increase(self):
        zooms = frame_screen.read_zooms([{"at": 1, "duration": 0.4}, {"at": 1.1}])
        times = [f["t"] for f in frame_screen.camera_path(zooms, 3)]
        self.assertEqual(times, sorted(set(times)))

    def test_the_recording_keeps_its_shape_inside_the_padding(self):
        self.assertEqual(frame_screen.layout(1920, 1080, 1920, 1080, 0.1, 0), (192, 108, 1536, 864, 0))
        left, top, w, h, radius = frame_screen.layout(1920, 1080, 1080, 1920, 0, 0.1)
        self.assertEqual((left, w, h), (0, 1080, 608))
        self.assertEqual(top, (1920 - 608) // 2)
        self.assertAlmostEqual(radius, 60.8)

    def test_it_composes_larger_only_as_far_as_the_recording_has_detail(self):
        zooms = frame_screen.read_zooms([{"at": 0, "zoom": 3}])
        self.assertEqual(frame_screen.supersample([], 3840, 640, 1280, 720), 1)
        self.assertEqual(frame_screen.supersample(zooms, 1280, 1100, 1280, 720), 1280 / 1100)
        self.assertEqual(frame_screen.supersample(zooms, 8000, 1100, 1920, 1080), 2)

    def test_one_or_two_colours(self):
        self.assertEqual(frame_screen.colours("#ff0000"), ((255, 0, 0), (255, 0, 0)))
        self.assertEqual(frame_screen.colours("000000, #0000ff"), ((0, 0, 0), (0, 0, 255)))
        for bad in ("red", "#123456,#123456,#123456", ""):
            with self.assertRaises(ValueError):
                frame_screen.colours(bad)


class FitSizePlanTests(unittest.TestCase):
    def test_the_budget_is_split_between_picture_and_sound(self):
        video, audio = fit_size.rates(10_000_000, 60, 30, True)
        self.assertEqual(audio, 128_000)
        self.assertLess((video + audio) * 60 / 8, 10_000_000)
        self.assertGreater((video + audio) * 60 / 8, 9_500_000)
        self.assertEqual(fit_size.rates(10_000_000, 60, 30, False)[1], 0)
        self.assertEqual(fit_size.rates(1_000_000, 60, 30, True)[1], 24_000)

    def test_an_impossible_target_has_a_smallest_one_that_works(self):
        self.assertIsNone(fit_size.rates(1_000_000, 3600, 30, True))
        smallest = fit_size.smallest_target(3600, 30, True)
        self.assertIsNotNone(fit_size.rates(int(smallest * fit_size.MEGABYTE), 3600, 30, True))
        self.assertIsNone(fit_size.rates(int((smallest - 0.1) * fit_size.MEGABYTE), 3600, 30, True))

    def test_the_picture_shrinks_only_when_there_is_too_little_detail(self):
        self.assertEqual(fit_size.picture(1920, 1080, 30, 8_000_000), (1920, 1080, 30))
        self.assertEqual(fit_size.picture(1920, 1080, 30, 1_000_000), (960, 540, 30))
        self.assertEqual(fit_size.picture(1080, 1920, 60, 1_000_000), (540, 960, 30))
        self.assertEqual(fit_size.picture(1920, 1080, 30, 30_000), (256, 144, 30))
        self.assertEqual(fit_size.picture(128, 96, 30, 30_000), (128, 96, 30))

    def test_a_result_that_came_out_too_large_gets_a_lower_rate(self):
        self.assertEqual(fit_size.next_rate(1_000_000, 11_000_000, 10_000_000), 863_636)


class CameraTests(unittest.TestCase):
    """The picture is 1000 wide and the crop 300, so its left edge runs from 0 to 700."""

    def plan(self, faces, shots=((0, 4),)):
        return camera.plan(faces, list(shots), 1000, 300)

    def at(self, path, t):
        return next(a + (b - a) * (t - t0) / (t1 - t0) for (t0, a), (t1, b) in zip(path, path[1:]) if t0 <= t <= t1)

    def test_a_person_who_sits_still_gets_a_still_camera(self):
        path, = self.plan([face(lambda t: 500 + 8 * (-1) ** int(t * 8))])
        self.assertEqual(len(path), 2)
        self.assertEqual(path[0][1], path[1][1])
        self.assertAlmostEqual(path[0][1], 350, delta=10)

    def test_a_walker_stays_in_frame_and_the_camera_never_jerks(self):
        path, = self.plan([face(lambda t: 200 + 150 * t)])
        for n in range(1, 40):
            left = self.at(path, n / 10)
            self.assertTrue(left <= 200 + 15 * n - 30 and left + 300 >= 200 + 15 * n + 30, n / 10)
            self.assertLess(abs(left - self.at(path, n / 10 - 0.1)), 25)

    def test_the_camera_never_leaves_the_picture(self):
        path, = self.plan([face(lambda t: 20 + 240 * t)])
        self.assertTrue(all(0 <= x <= 700 for _, x in path))

    def test_it_cuts_when_the_video_cuts(self):
        first, second = self.plan([face(lambda t: 200, 0, 1.9), face(lambda t: 800, 2, 4)], [(0, 2), (2, 4)])
        self.assertAlmostEqual(first[-1][1], 50, delta=1)
        self.assertAlmostEqual(second[0][1], 650, delta=1)

    def test_a_cut_that_changes_nothing_does_not_nudge_the_framing(self):
        first, second = self.plan([face(lambda t: 500 if t < 2 else 510)], [(0, 2), (2, 4)])
        self.assertEqual(first[-1][1], second[0][1])

    def test_people_who_fit_share_the_frame(self):
        path, = self.plan([face(lambda t: 420), face(lambda t: 580)])
        self.assertAlmostEqual(path[0][1], 350, delta=1)

    def test_people_who_do_not_fit_or_nobody_shows_the_whole_picture(self):
        self.assertEqual(self.plan([face(lambda t: 100), face(lambda t: 900)]), [None])
        self.assertEqual(self.plan([]), [None])

    def test_someone_small_in_the_background_is_ignored(self):
        path, = self.plan([face(lambda t: 300), face(lambda t: 900, size=20)])
        self.assertAlmostEqual(path[0][1], 150, delta=1)


class LongRecording(io.RawIOBase):
    """A 48 kHz stereo 24-bit WAV of any length that takes no room: silence, then the samples in `tail`.

    Its header is what FFmpeg leaves when a file grows beyond 4 GiB, where the real size does not fit.
    """
    head = (b"RIFF\xff\xff\xff\xffWAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 2, 48000, 288000, 6, 24)
            + b"data\xff\xff\xff\xff")

    def __init__(self, frames, tail=b"", missing=0):
        self.size, self.tail, self.at = len(self.head) + frames * 6, tail, 0
        self.end = self.size - missing

    def seek(self, offset, whence=0):
        self.at = offset + (0, self.at, self.size)[whence]
        return self.at

    def tell(self):
        return self.at

    def read(self, count=-1):
        first, last = self.at, max(self.at, min(self.end, self.at + count))
        data = bytearray(last - first)
        for at, part in ((0, self.head), (self.size - len(self.tail), self.tail)):
            low, high = max(first, at), min(last, at + len(part))
            if low < high:
                data[low - first:high - first] = part[low - at:high - at]
        self.at = last
        return bytes(data)


class FFmpegAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.video = os.path.join(cls.tmp, "clip.mp4")
        cls.audio = os.path.join(cls.tmp, "tone.wav")
        cls.srt = os.path.join(cls.tmp, "sub.srt")
        cls.spec = os.path.join(cls.tmp, "tone.json")

        subprocess.run([
            FFMPEG, "-hide_banner", "-y", "-nostdin",
            "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=15:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=2",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", cls.video,
        ], check=True, capture_output=True)

        subprocess.run([
            FFMPEG, "-hide_banner", "-y", "-nostdin",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=0.7",
            "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=0.6",
            "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=16000:duration=0.7",
            "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1[a]",
            "-map", "[a]", "-c:a", "pcm_s16le", cls.audio,
        ], check=True, capture_output=True)

        with open(cls.srt, "w", encoding="utf-8") as f:
            f.write("1\n00:00:00,100 --> 00:00:01,500\nHello world\n")
        with open(cls.spec, "w", encoding="utf-8") as f:
            json.dump({"waveform": "sine", "frequency": 523.25, "duration": 0.5}, f)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True, text=True,
                             encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def invoke(self, cap, port, path, settings=None, *, extra_inputs=None):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        fmt = os.path.splitext(path)[1].lstrip(".")
        return self.call({"method": "invoke", "params": {
            "capability": cap, "settings": settings or {},
            "inputs": {port: {"path": path, "format": fmt}, **(extra_inputs or {})},
            "output_dir": out_dir,
        }})[0]

    def test_split_pauses_refuses_silence(self):
        source = os.path.join(self.tmp, "quiet.wav")
        with wave.open(source, "wb") as f:
            f.setparams((1, 2, 8000, 0, "NONE", ""))
            f.writeframes(bytes(48000))
        reply = self.invoke("audio.edit.split-pauses@1", "audio", source)
        self.assertIn("no takes", reply["error"]["message"])

    def test_split_pauses_preserves_short_breath_and_source_times(self):
        source = os.path.join(self.tmp, "takes.wav")
        tone = struct.pack("<h", 12000) * 8000
        gap = bytes(3 * len(tone))
        samples = gap + tone + bytes(4000) + tone + gap + tone + gap + tone + gap
        with wave.open(source, "wb") as f:
            f.setparams((1, 2, 8000, 0, "NONE", ""))
            f.writeframes(samples)
        result = self.invoke("audio.edit.split-pauses@1", "audio", source, {"padding": 0.25})
        with zipfile.ZipFile(result["result"]["outputs"]["archive"]["path"]) as z:
            takes = json.loads(z.read("manifest.json"))["takes"]
            self.assertEqual(len(takes), 3)
            self.assertEqual((takes[0]["start"], takes[0]["end"]), (2.75, 5.5))
            for take in takes:
                with z.open(take["file"]) as stream, wave.open(stream) as clip:
                    self.assertEqual(clip.readframes(clip.getnframes()),
                                     samples[round(take["start"] * 16000):round(take["end"] * 16000)])

    def test_split_pauses_keeps_the_bit_depth_and_every_sample(self):
        for codec, layout in (("pcm_s16le", "stereo"), ("pcm_s24le", "mono"), ("pcm_s24le", "5.1"), ("pcm_s32le", "mono"),
                              ("pcm_f32le", "stereo")):
            with self.subTest(codec=codec, layout=layout):
                source, count = os.path.join(self.tmp, "deep.wav"), {"mono": 1, "stereo": 2, "5.1": 6}[layout]
                tone = "|".join(["0.3*sin(2*PI*441*t)*lt(mod(t,4),1.0001)"] * count)
                subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"aevalsrc='{tone}':s=44100:d=8:c={layout}",
                                "-c:a", codec, source], check=True)
                read = lambda path: subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-f", "f64le", "-"])
                samples = read(source)
                result = self.invoke("audio.edit.split-pauses@1", "audio", source)
                parts = tempfile.mkdtemp(dir=self.tmp)
                with zipfile.ZipFile(result["result"]["outputs"]["archive"]["path"]) as z:
                    z.extractall(parts)
                    takes = json.loads(z.read("manifest.json"))["takes"]
                self.assertEqual(len(takes), 2)
                for take in takes:
                    path = os.path.join(parts, take["file"])
                    facts = subprocess.run([FFMPEG, "-i", path], capture_output=True, text=True).stderr
                    self.assertRegex(facts, rf"Audio: {codec} .* 44100 Hz, {layout},")
                    self.assertAlmostEqual(adapter._probe(path)["duration"], take["end"] - take["start"], delta=0.011)
                    first, last = (round(take[at] * 44100) * 8 * count for at in ("start", "end"))
                    self.assertEqual(read(path), samples[first:last])

    FIVE_HOURS = 5 * 3600 * 48000

    def split_long(self, gaps, **options):
        """Split a five-hour recording that is not on the disk. Returns the folder and the result."""
        folder, real = tempfile.mkdtemp(dir=self.tmp), open

        def pretend(path, *args, **kwargs):
            return LongRecording(self.FIVE_HOURS, **options) if str(path).endswith("recording.wav") else real(path, *args, **kwargs)

        def silences(_source, _settings, work):
            path = os.path.join(work, "silences.json")
            with real(path, "w", encoding="utf-8") as f:
                json.dump({"silences": [{"start": a, "end": b} for a, b in gaps]}, f)
            return {"silences": {"path": path}}

        with patch.object(adapter, "_run"), patch.object(adapter, "_probe", return_value={"wav_codec": "pcm_s24le"}), \
                patch.object(adapter, "audio_analyze_silence", silences), patch.object(adapter, "open", pretend, create=True):
            try:
                return folder, adapter.audio_edit_split_pauses("long.wav", {"padding": 0}, folder)["archive"]["path"]
            except Exception as exc:
                return folder, exc

    def test_wav_reader_knows_the_length_beyond_4_gib(self):
        wav = adapter.bleeps.Wav(LongRecording(self.FIVE_HOURS, tail=b"abcdef"), "pcm_s24le")
        self.assertEqual(wav.frames, self.FIVE_HOURS)
        self.assertEqual(wav.span(17999, 18000), (self.FIVE_HOURS - 48000, self.FIVE_HOURS))
        self.assertEqual(wav.read(self.FIVE_HOURS - 1, 1), b"abcdef")
        with self.assertRaisesRegex(ValueError, "ended"):
            wav.read(self.FIVE_HOURS - 1, 2)
        # The size in the header counts everything after its first 8 bytes and is at most 0xFFFFFFFF.
        most = (0xFFFFFFFF - 36) // 6
        self.assertEqual(struct.unpack_from("<I", wav.header(most), 4)[0], 36 + most * 6)
        self.assertFalse(wav.fits(most + 1))
        with self.assertRaisesRegex(ValueError, "4 GB"):
            wav.header(most + 1)

    def test_split_pauses_keeps_the_end_of_a_recording_beyond_4_gib(self):
        tail = bytes(range(1, 241)) * 1200          # the last second
        _, made = self.split_long([(1, 17999)], tail=tail)
        with zipfile.ZipFile(made) as z:
            self.assertEqual([(t["start"], t["end"]) for t in json.loads(z.read("manifest.json"))["takes"]], [(0, 1), (17999, 18000)])
            data = z.read("take-0002.wav")
        with wave.open(io.BytesIO(data)) as take:
            self.assertEqual(take.getnframes(), 48000)
            self.assertEqual(take.readframes(48000), tail)

    def test_split_pauses_refuses_a_take_beyond_4_gib_before_writing(self):
        with patch.object(adapter.bleeps.Wav, "read", side_effect=AssertionError("a take was written")):
            folder, error = self.split_long([(1, 2)])
        self.assertIsInstance(error, adapter.Stop)
        self.assertEqual(error.code, "audio.take-too-long")
        self.assertRegex(str(error), "from 0:00:02 to 5:00:00 .* 4 GB")
        self.assertEqual(os.listdir(folder), [])

    def test_split_pauses_stops_when_the_recording_is_cut_short(self):
        folder, error = self.split_long([(1, 17999)], missing=600)
        self.assertIsInstance(error, ValueError)
        self.assertRegex(str(error), "ended")
        self.assertEqual(os.listdir(folder), [])

    def test_split_pauses_no_long_gap_or_overlapping_handles(self):
        for settings, count in [({}, 1), ({"min_duration": 0.3, "padding": 2}, 2)]:
            reply = self.invoke("audio.edit.split-pauses@1", "audio", self.audio, settings)
            with zipfile.ZipFile(reply["result"]["outputs"]["archive"]["path"]) as z:
                takes = json.loads(z.read("manifest.json"))["takes"]
                self.assertEqual(len(takes), count)
                self.assertEqual(sum(t["end"] - t["start"] for t in takes), 2)

    def test_describe_reports_bindings(self):
        res = self.call({"method": "describe"})[0]["result"]
        self.assertEqual(res["provider"], "ffmpeg")
        # Compare actual names so that adding another binding cannot mask a missing one.
        manifest = os.path.join(os.path.dirname(os.path.dirname(ADAPTER)), "machine.yaml")
        with open(manifest, encoding="utf-8") as f:
            bindings = [line[4:].strip() for line in f if line.startswith("  - ") and "@" in line]
        self.assertCountEqual(res["bindings"], bindings)
        self.assertIn("video.analyze.detect-scenes@1", res["bindings"])

    def quality_report(self, video, **settings):
        reply = self.invoke("video.analyze.compare-quality@1", "video", video, settings)
        self.assertIn("result", reply, reply)
        report = reply["result"]["outputs"]["report"]
        with open(report["path"], encoding="utf-8") as stream:
            return json.load(stream)

    def quality_encode(self, name, *flags):
        path = os.path.join(self.tmp, name)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-i", self.video, "-an",
                        *flags, path], check=True, capture_output=True)
        return path

    def test_compare_quality_self(self):
        report = self.quality_report(self.video)
        self.assertEqual(report["frame_count"], 30)
        self.assertGreater(report["vmaf"], 95)
        self.assertLessEqual(report["vmaf"], 100)
        self.assertIsNone(report["psnr"])
        self.assertEqual(report["ssim"], 1)
        self.assertNotIn("per_frame", report)

    def test_compare_quality_compressed_and_per_frame(self):
        compressed = self.quality_encode("quality-compressed.mp4", "-c:v", "libx264", "-crf", "40")
        report = self.quality_report(compressed, reference=self.video, include_per_frame=True)
        self.assertTrue(0 < report["vmaf"] < 95, report["vmaf"])
        self.assertTrue(15 < report["psnr"] < 40, report["psnr"])
        self.assertTrue(0.5 < report["ssim"] < 1, report["ssim"])
        frames = report.pop("per_frame")
        self.assertEqual(report["frame_count"], 30)
        self.assertEqual([frame["frame"] for frame in frames], list(range(30)))
        self.assertAlmostEqual(sum(frame["vmaf"] for frame in frames) / 30, report["vmaf"], places=5)
        self.assertAlmostEqual(sum(frame["ssim"] for frame in frames) / 30, report["ssim"], places=5)
        self.assertTrue(all(math.isfinite(frame["psnr"]) for frame in frames))
        self.assertEqual(report, self.quality_report(compressed, reference=self.video))

    def test_compare_quality_resizes_and_aligns_overlapping_frames(self):
        smaller = self.quality_encode("quality-smaller.mkv", "-vf", "scale=128:96,format=yuv444p",
                                      "-c:v", "ffv1", "-t", "1", "-output_ts_offset", "7")
        report = self.quality_report(self.video, reference=smaller, include_per_frame=True)
        # The container rounds timestamps to milliseconds, including at the overlap boundary.
        self.assertIn(report["frame_count"], (14, 15))
        self.assertEqual(len(report["per_frame"]), report["frame_count"])
        self.assertGreater(report["ssim"], 0.9)
        self.assertTrue(math.isfinite(report["psnr"]))

    def test_compare_quality_rejects_invalid_and_audio_only_files_on_either_side(self):
        invalid = os.path.join(self.tmp, "invalid.mp4")
        with open(invalid, "wb") as stream:
            stream.write(b"invalid video")
        for path in (invalid, self.audio, os.path.join(self.tmp, "missing.mp4")):
            for label, video, reference in (("Input", path, self.video), ("Reference", self.video, path)):
                with self.subTest(path=path, label=label):
                    error = self.invoke("video.analyze.compare-quality@1", "video", video,
                                        {"reference": reference})["error"]
                    self.assertIn(f"{label} has no readable video stream", error["message"])

    def test_compare_quality_requires_a_32_pixel_reference_on_each_axis(self):
        for width, height in ((16, 32), (32, 16), (31, 48), (48, 31)):
            with self.subTest(width=width, height=height):
                tiny = self.quality_encode(f"quality-{width}x{height}.mkv",
                                           "-vf", f"scale={width}:{height}", "-c:v", "ffv1")
                for video, reference in ((tiny, ""), (self.video, tiny)):
                    error = self.invoke("video.analyze.compare-quality@1", "video", video,
                                        {"reference": reference})["error"]
                    self.assertIn("The reference must be at least 32 by 32 pixels", error["message"])
                self.assertGreater(self.quality_report(tiny, reference=self.video)["frame_count"], 0)
        minimum = self.quality_encode("quality-32x32.mkv", "-vf", "scale=32:32", "-c:v", "ffv1")
        if VMAF_SCORES_32:
            self.assertGreater(self.quality_report(minimum)["frame_count"], 0)
        else:
            error = self.invoke("video.analyze.compare-quality@1", "video", minimum)["error"]
            self.assertEqual(error["data"]["code"], "video.reference-too-small")
            self.assertIn("This FFmpeg cannot score a reference of 32 by 32 pixels", error["message"])
        larger = self.quality_encode("quality-33x33.mkv", "-vf", "scale=33:33", "-c:v", "ffv1")
        self.assertGreater(self.quality_report(larger)["frame_count"], 0)

    def test_compare_quality_says_why_when_libvmaf_leaves_no_report(self):
        # libvmaf can refuse the pictures while FFmpeg still exits with status 0, as the macOS build does for a side
        # of 32 pixels. Here the comparison is not run: the tool is handed FFmpeg's log, and no report is written.
        advice = ("Use a reference more than 32 pixels wide and more than 32 pixels high, or resize the input "
                  "before comparing it with itself")
        for width, height in ((32, 32), (48, 32), (32, 48)):
            small = self.quality_encode(f"refused-{width}x{height}.mkv",
                                        "-vf", f"scale={width}:{height}", "-c:v", "ffv1")
            log = ("Input #0, matroska,webm, from 'small.mkv':\n"
                   f"libvmaf ERROR adm: invalid size ({width}x{height}), width/height must be greater than 32\n"
                   "libvmaf ERROR vmaf_predict_score_at_index(): no feature at index 0\n")
            for video, reference in ((small, ""), (self.video, small)):     # its own reference, or a larger video's
                with self.subTest(width=width, height=height, video=os.path.basename(video)):
                    with patch.object(adapter, "_run", return_value=log), self.assertRaises(adapter.Stop) as stop:
                        adapter.video_analyze_compare_quality(video, {"reference": reference},
                                                              tempfile.mkdtemp(dir=self.tmp))
                    self.assertEqual(stop.exception.code, "video.reference-too-small")
                    self.assertEqual(str(stop.exception),
                                     f"This FFmpeg cannot score a reference of {width} by {height} pixels")
                    self.assertEqual(stop.exception.fix, advice)

        def leaves_an_empty_report(args, cwd=None):
            open(os.path.join(cwd, "vmaf.json"), "w").close()
            return log
        with patch.object(adapter, "_run", side_effect=leaves_an_empty_report), self.assertRaises(adapter.Stop) as stop:
            adapter.video_analyze_compare_quality(small, {}, tempfile.mkdtemp(dir=self.tmp))
        self.assertEqual((stop.exception.code, str(stop.exception)),
                         ("video.reference-too-small", "This FFmpeg cannot score a reference of 32 by 48 pixels"))
        # Another reason for a missing report is not blamed on the reference: not by the indented lines FFmpeg prints
        # for a file's metadata, not when libvmaf names another size, and not by libvmaf's other words. FFmpeg's last
        # eight lines say what happened. Tried with a reference that is fine and with one 32 pixels wide.
        for video, size in ((self.video, "160x120"), (small, "32x48")):
            refusal = "libvmaf ERROR adm: invalid size ({}), width/height must be greater than 32"
            lines = ["    title           : " + refusal.format(size)]
            lines += [refusal.format(other) for other in ("31x31", "160x32", "32x120")]
            lines += ["libvmaf ERROR vmaf_predict_score_at_index(): no feature at index 0"]
            lines += [f"frame={n}" for n in range(4)] + ["[out#0/null @ 0x0] Output file is empty, nothing was encoded"]
            with self.subTest(size=size), patch.object(adapter, "_run", return_value="\n".join(lines) + "\n"), \
                    self.assertRaises(RuntimeError) as failure:
                adapter.video_analyze_compare_quality(video, {}, tempfile.mkdtemp(dir=self.tmp))
            self.assertEqual(str(failure.exception), "libvmaf wrote no report: " + "\n".join(lines[-8:]))

    def test_frames_in_different_formats_all_reach_the_video(self):
        archive = os.path.join(self.tmp, "mixed.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            for n, (color, ext) in enumerate((("black", "png"), ("white", "jpg"), ("black", "jpeg"), ("white", "png")), 1):
                frame = os.path.join(self.tmp, f"mixed-{n}.{ext}")
                subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=64x64", "-frames:v", "1",
                                frame], check=True, capture_output=True)
                zf.write(frame, f"{n}.{ext}")
        video = self.invoke("video.frames.assemble@1", "frames", archive, {"fps": 4})["result"]["outputs"]["video"]
        pixels = subprocess.run([FFMPEG, "-v", "error", "-i", video["path"], "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                                check=True, capture_output=True).stdout
        self.assertEqual([pixels[at] > 128 for at in range(0, len(pixels), 64 * 64)], [False, True, False, True])

    def test_mac_zip_of_mixed_formats_skips_finder_data(self):
        archive = os.path.join(self.tmp, "mac.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            for name in ("1.png", "2.jpg"):
                path = os.path.join(self.tmp, name)
                subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=red:s=64x64", "-frames:v", "1", path],
                               check=True, capture_output=True)
                zf.write(path, f"shots/{name}")
                zf.writestr(f"__MACOSX/shots/._{name}", b"\0\5\x16\7" + b"\0" * 116)
        res = self.invoke("video.frames.assemble@1", "frames", archive, {"fps": 2})
        self.assertEqual(res["result"]["outputs"]["video"]["props"]["duration"], 1.0)

    def test_no_picture_is_left_out_of_a_video(self):
        def picture(fmt, grey):
            path = os.path.join(self.tmp, f"picture.{fmt}")
            subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=0x{grey:02x}{grey:02x}{grey:02x}:s=64x64",
                            "-frames:v", "1", path], check=True)
            with open(path, "rb") as f:
                return f.read()

        def assemble(**pictures):
            archive = os.path.join(self.tmp, "pictures.zip")
            with zipfile.ZipFile(archive, "w") as zf:
                for name, data in pictures.items():
                    zf.writestr(name.replace("_", "."), data)
            return self.invoke("video.frames.assemble@1", "frames", archive, {"fps": 2})

        png, jpg, webp, bmp = picture("png", 50), picture("jpg", 100), picture("webp", 150), picture("bmp", 200)
        # the extension says png or jpg, whatever the picture is
        for pictures, shades in (({"1_png": png, "2_png": webp, "3_png": jpg, "4_png": bmp}, [50, 150, 100, 200]),
                                 ({"1_png": png, "2_gif": picture("png", 150), "3_png": png}, [50, 150, 50]),
                                 ({"1": jpg, "2_dat": bmp, "info_txt": b"metadata", "finder_png": b"\0\5\x16\7" + png},
                                  [100, 200]),
                                 ({"1_jpg": webp, "2_jpg": png}, [150, 50]), ({"1_png": jpg, "2_png": jpg}, [100, 100]),
                                 ({"1_jpg": jpg, "2_jpg": b"\r\n" + jpg}, [100, 100])):
            video = assemble(**pictures)["result"]["outputs"]["video"]["path"]
            self.assertEqual(self.assembled_levels(video), shades)
        for bad in (png[:60], png[:20], b"", b"<html>not found</html>"):
            for pictures in ({"1_png": png, "bad_png": bad}, {"0bad_png": bad, "1_png": png}, {"1_jpg": jpg, "bad_png": bad}):
                with self.subTest(bad=bad[:8], first=next(iter(pictures))):
                    self.assertIn("bad.png' in the ZIP is damaged", assemble(**pictures)["error"]["message"])

    def assembled_levels(self, video):
        """The brightness in the middle of each frame, to the nearest 10."""
        pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", video, "-vf", "crop=2:2", "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        return [round(value, -1) for value in pixels[::4]]

    def test_fade_out_longer_than_the_clip(self):
        clip = os.path.join(self.tmp, "brief.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=white:s=64x64:r=30:d=0.4",
                        "-f", "lavfi", "-i", "sine=440:r=48000:d=0.4", clip], check=True)
        res = self.invoke("video.effects.fade@1", "video", clip, {"fade_in": 0, "fade_out": 1.5})
        pixels = self.scene_pixels(res["result"]["outputs"]["video"]["path"])
        self.assertGreater(pixels[0], 230)
        self.assertLess(pixels[-1], 40)

    def test_fade_out_reaches_the_end_of_both_tracks(self):
        for picture, sound in ((1, 2.5), (2.5, 1), (1, 1)):
            with self.subTest(picture=picture, sound=sound):
                clip = os.path.join(self.tmp, "uneven.mp4")
                subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=white:s=64x64:r=24:d={picture}",
                                "-f", "lavfi", "-i", f"sine=440:r=48000:d={sound},volume=6", "-pix_fmt", "yuv420p",
                                "-c:a", "aac", clip], check=True)
                res = self.invoke("video.effects.fade@1", "video", clip, {"fade_in": 0, "fade_out": 0.5})
                out = res["result"]["outputs"]["video"]["path"]
                levels = subprocess.check_output([FFMPEG, "-v", "error", "-i", out, "-vf", "scale=1:1", "-f", "rawvideo",
                                                  "-pix_fmt", "gray", "-"])
                self.assertGreater(levels[int((picture - 0.6) * 24)], 225)
                self.assertLess(levels[-1], 40)

                def loudest(start, end):
                    heard = subprocess.check_output([FFMPEG, "-v", "error", "-i", out, "-af", f"atrim={start}:{end}",
                                                     "-ac", "1", "-f", "s16le", "-"])
                    return max(map(abs, array.array("h", heard)))
                self.assertLess(loudest(sound - 0.05, sound), loudest(sound - 0.8, sound - 0.6) / 5)

    def test_a_guessed_length_does_not_silence_or_skip_the_end(self):
        # Without a stored length FFmpeg guesses it from the bitrate at the start, here 7 or 9 and 15 or 34 of 10 seconds.
        busy, calm = "0.5*(random(0)*2-1)", "0.1*sin(2*PI*440*t)"
        for name, first, last in (("short", busy, calm), ("long", "0.001*sin(2*PI*440*t)", busy)):
            for ext, coding in (("mp3", ["-q:a", "4", "-write_xing", "0"]), ("aac", ["-b:a", "128k"])):
                with self.subTest(guess=name, format=ext):
                    path = os.path.join(self.tmp, f"guessed-{name}.{ext}")
                    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"aevalsrc='if(lt(t,5),{first},{last})':s=44100:d=10",
                                    *coding, path], check=True, capture_output=True)

                    def loudest(file, start, length):
                        raw = subprocess.check_output([FFMPEG, "-v", "error", "-i", file, "-ss", str(start), "-t", str(length),
                                                       "-f", "f32le", "-"])
                        return max(map(abs, array.array("f", raw)))

                    faded = self.invoke("audio.edit.fade@1", "audio", path, {"fade_in": 0, "fade_out": 1})
                    faded = faded["result"]["outputs"]["audio"]["path"]
                    self.assertAlmostEqual(loudest(faded, 8.7, 0.3), loudest(path, 8.7, 0.3), delta=0.01)
                    self.assertLess(loudest(faded, 9.97, 1), 0.1 * loudest(path, 8.7, 0.3))
                    rest = self.invoke("audio.edit.trim@1", "audio", path, {"start": 9.5, "end": 0})
                    self.assertAlmostEqual(rest["result"]["outputs"]["audio"]["props"]["duration"], 0.53, delta=0.03)

    def test_audio_fade_out_longer_than_the_sound_still_ends_in_silence(self):
        for seconds, fade_out in ((0.4, 1.5), (0.4, 60), (0.1, 0.25), (1.0, 0.25)):
            with self.subTest(seconds=seconds, fade_out=fade_out):
                sound = os.path.join(self.tmp, "brief.wav")
                subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=440:r=48000:d={seconds}", sound], check=True)
                res = self.invoke("audio.edit.fade@1", "audio", sound, {"fade_in": 0, "fade_out": fade_out})
                heard = array.array("h", subprocess.check_output(
                    [FFMPEG, "-v", "error", "-i", res["result"]["outputs"]["audio"]["path"], "-f", "s16le", "-"]))
                self.assertEqual(len(heard), round(seconds * 48000))
                start, end = max(map(abs, heard[:480])), max(map(abs, heard[-48:]))
                self.assertGreater(start, 3500)             # it begins at full volume
                self.assertLess(end, start / 20)            # and the last thousandth of a second is nearly silent

    def test_every_split_clip_has_the_length_asked_for(self):
        for rate in ("24", "30", "30000/1001"):
            with self.subTest(rate=rate):
                clip = os.path.join(self.tmp, "steady.mp4")
                subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"testsrc=s=64x64:r={rate}:d=3",
                                "-pix_fmt", "yuv420p", clip], check=True, capture_output=True)
                res = self.invoke("video.timeline.split@1", "video", clip, {"segment_seconds": 1})
                self.assertEqual(res["result"]["outputs"]["archive"]["props"]["count"], 3)

    def test_speed_up_keeps_a_picture_in_a_one_frame_clip(self):
        clip = os.path.join(self.tmp, "one-frame-speed.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=white:s=64x64:r=30",
                        "-frames:v", "1", "-pix_fmt", "yuv420p", clip], check=True)
        result = self.invoke("video.timeline.change-speed@1", "video", clip, {"factor": 4})
        out = result["result"]["outputs"]["video"]["path"]
        pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", out, "-map", "0:v:0",
                                          "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        self.assertEqual(len(pixels), 64 * 64)

    def test_a_faster_clip_has_the_right_length_and_even_steps(self):
        for rate, factor, frames in (("30", 2, 60), ("30", 4, 30), ("30000/1001", 2, 60), ("60", 1.5, 160), ("25", 0.5, 100)):
            with self.subTest(rate=rate, factor=factor):
                clip = os.path.join(self.tmp, "count.mp4")
                count = round(4 * (30 if "/" in rate else int(rate)))
                subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=black:s=64x64:r={rate}",
                                "-vf", "geq=lum='16+N*200/240':cb=128:cr=128", "-frames:v", str(count), "-crf", "1",
                                "-pix_fmt", "yuv420p", clip], check=True)
                video = self.invoke("video.timeline.change-speed@1", "video", clip, {"factor": factor})["result"]["outputs"]["video"]
                pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", video["path"], "-vf", "crop=2:2",
                                                  "-f", "rawvideo", "-pix_fmt", "gray", "-"])[::4]
                self.assertEqual(len(pixels), frames)
                if factor == 4:     # each step skips the same number of frames
                    steps = [b - a for a, b in zip(pixels, pixels[1:])]
                    self.assertLessEqual(max(steps) - min(steps), 2)
        # a recording that only claims a high rate does not grow
        clip = os.path.join(self.tmp, "recorded.webm")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=64x64:r=30:d=2", "-vf",
                        "settb=1/1000,setpts='N*33+mod(N*7,5)'", "-fps_mode", "passthrough", "-enc_time_base", "1:1000", "-c:v", "libvpx", clip], check=True)
        video = self.invoke("video.timeline.change-speed@1", "video", clip, {"factor": 2})["result"]["outputs"]["video"]["path"]
        log = subprocess.run([FFMPEG, "-i", video, "-f", "null", "-"], capture_output=True, text=True).stderr
        self.assertLess(int(re.findall(r"frame=\s*(\d+)", log)[-1]), 200)

    def changing_resolution_clip(self):
        clip = os.path.join(self.tmp, "changing resolution.mp4")
        if os.path.isfile(clip):
            return clip
        for width, background, flash in ((64, "black", "white"), (128, "black", "white"), (96, "white", "black")):
            subprocess.run([
                FFMPEG, "-f", "lavfi", "-i",
                f"color={background}:s={width}x48:r=10:d=2,drawbox=color={flash}:t=fill:enable='between(n,5,14)'",
                "-c:v", "libx264", "-bf", "0", "-muxdelay", "0", f"{width}.ts",
            ], cwd=self.tmp, check=True, capture_output=True)
        subprocess.run([
            FFMPEG, "-f", "lavfi", "-i", "anullsrc=d=8", "-itsoffset", "2",
            "-i", "concat:64.ts|128.ts|96.ts", "-c:v", "copy", "-c:a", "aac", clip,
        ], cwd=self.tmp, check=True, capture_output=True)
        return clip

    def test_scene_cuts_stay_relative_to_first_frame_across_resolution_changes(self):
        clip = self.changing_resolution_clip()
        for settings, times in (({}, [0.5, 1.5, 2.5, 3.5, 4.0, 4.5, 5.5]), ({"threshold": 100}, [])):
            with self.subTest(settings=settings):
                res = self.invoke("video.analyze.detect-scenes@1", "video", clip, settings)
                self.assertIn("result", res)
                cuts = res["result"]["outputs"]["cuts"]
                self.assertEqual(cuts["props"]["count"], len(times))
                with open(cuts["path"], encoding="utf-8") as f:
                    self.assertEqual(json.load(f), {"count": len(times), "cuts_seconds": times})

    def test_still_video_has_no_cuts(self):
        clip = os.path.join(self.tmp, "still.mp4")
        subprocess.run([FFMPEG, "-f", "lavfi", "-i", "color=black:s=64x48:d=1", clip],
                       check=True, capture_output=True)
        res = self.invoke("video.analyze.detect-scenes@1", "video", clip)
        with open(res["result"]["outputs"]["cuts"]["path"], encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"count": 0, "cuts_seconds": []})

    def test_scene_detection_requires_video(self):
        res = self.invoke("video.analyze.detect-scenes@1", "video", self.audio)
        self.assertEqual(res["error"]["data"]["code"], "provider.failed")

    def make_edit_clip(self, name, picture, *, audio=None):
        path = os.path.join(tempfile.mkdtemp(dir=self.tmp), name + ".mp4")
        args = [FFMPEG, "-v", "error", "-f", "lavfi", "-i", picture]
        if audio:
            args += ["-f", "lavfi", "-i", audio, "-c:a", "aac"]
        subprocess.run(args + ["-c:v", "libx264", "-pix_fmt", "yuv420p", path],
                       check=True, capture_output=True)
        return path

    def split_scenes(self, clip, **settings):
        reply = self.invoke("video.timeline.split-scenes@1", "video", clip, settings)
        self.assertIn("result", reply, reply)
        archive = reply["result"]["outputs"]["archive"]
        folder = tempfile.mkdtemp(dir=self.tmp)
        with zipfile.ZipFile(archive["path"]) as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
            self.assertEqual(archive["props"]["count"], len(manifest["files"]))
            self.assertEqual(bundle.namelist(), manifest["files"] + ["manifest.json"])
            return manifest, [bundle.extract(name, folder) for name in manifest["files"]]

    def scene_pixels(self, clip):
        return subprocess.check_output([FFMPEG, "-v", "error", "-i", clip, "-vf", "scale=1:1",
                                        "-fps_mode", "passthrough", "-pix_fmt", "gray", "-f", "rawvideo", "-"])

    def test_split_scenes_keeps_the_full_picture_clock_across_resolution_changes(self):
        manifest, clips = self.split_scenes(self.changing_resolution_clip())
        self.assertEqual(manifest["duration_seconds"], 6)
        self.assertEqual([len(self.scene_pixels(path)) for path in clips], [5, 10, 10, 10, 5, 5, 10, 5])

    def test_split_scenes_keeps_every_frame_and_sound_in_its_scene(self):
        clip = self.make_edit_clip("cuts", "color=black:s=96x64:r=10:d=3,"
                                   "drawbox=color=white:t=fill:enable='between(n,7,20)'",
                                   audio="aevalsrc='0.6*sin(2*PI*440*t)*between(t,1.1,1.4)':s=16000:d=4")
        manifest, clips = self.split_scenes(clip)
        self.assertEqual(manifest["cuts_seconds"], [0.7, 2.1])
        self.assertEqual(manifest["scenes"][1], {"file": "scene_0002.mp4", "start_seconds": 0.7,
                                                "end_seconds": 2.1, "frames": 14})
        self.assertEqual(manifest["scenes"][-1]["end_seconds"], 3.0)
        self.assertEqual(manifest["files"], ["scene_0001.mp4", "scene_0002.mp4", "scene_0003.mp4"])
        pixels = [self.scene_pixels(path) for path in clips]
        self.assertEqual(list(map(len, pixels)), [7, 14, 9])
        self.assertTrue(max(pixels[0] + pixels[2]) < 10 and min(pixels[1]) > 245)
        self.assertLess(self.loudness(clips[1], 0, 0.3), 5)
        self.assertGreater(self.loudness(clips[1], 0.45, 0.65), 30)
        self.assertLess(self.loudness(clips[2], 0, 0.8), 5)

    def test_split_scenes_merges_short_ends_and_accepts_video_without_audio(self):
        clip = self.make_edit_clip("short", "color=black:s=96x64:r=10:d=2,"
                                   "drawbox=color=white:t=fill:enable='between(n,2,17)'")
        for settings in ({"min_seconds": 0.5}, {"threshold": 100}):
            manifest, clips = self.split_scenes(clip, **settings)
            self.assertEqual(manifest["cuts_seconds"], [])
            self.assertEqual(len(clips), 1)
            self.assertEqual(len(self.scene_pixels(clips[0])), 20)
            self.assertFalse(adapter._probe(clips[0])["has_audio"])

    def test_split_scenes_handles_fractional_rates_and_audio_ending_early(self):
        clip = self.make_edit_clip("fractional", "color=black:s=96x64:r=30000/1001:d=4,"
                                   "drawbox=color=white:t=fill:enable='between(n,17,76)'",
                                   audio="sine=frequency=500:duration=0.35")
        manifest, clips = self.split_scenes(clip)
        self.assertEqual([len(self.scene_pixels(path)) for path in clips], [17, 60, 43])
        self.assertAlmostEqual(manifest["cuts_seconds"][0], 17 * 1001 / 30000, places=6)
        self.assertLess(self.loudness(clips[-1], 0, 1), 5)

    def test_split_scenes_rejects_audio(self):
        self.assertIn("error", self.invoke("video.timeline.split-scenes@1", "video", self.audio, {}))

    def test_split_scenes_keeps_first_transport_stream_frames(self):
        clip = os.path.join(self.tmp, "broadcast.ts")
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=white:s=64x64:r=25:d=2",
                        "-c:v", "libx264", "-g", "25", clip], check=True)
        _, clips = self.split_scenes(clip)
        self.assertEqual([len(self.scene_pixels(path)) for path in clips], [50])

    def extract_edit(self, path, settings=None):
        reply = self.invoke("video.analyze.edit-blueprint@1", "video", path, settings)
        self.assertIn("result", reply, reply)
        blueprint = reply["result"]["outputs"]["blueprint"]
        with open(blueprint["path"], encoding="utf-8") as stream:
            return blueprint, json.load(stream)

    def apply_edit(self, path, blueprint, extras=""):
        return self.invoke("video.timeline.apply-edit-blueprint@1", "video", path,
                           {"extra_videos": extras}, extra_inputs={"blueprint": blueprint})

    def overlap_report(self, first, second, **settings):
        reply = self.run_with("video.analyze.shot-overlap@1", {"video": first, "following": second}, settings)
        self.assertIn("result", reply, reply)
        with open(reply["result"]["outputs"]["report"]["path"], encoding="utf-8") as stream:
            return json.load(stream)

    def test_overlap_finds_a_moving_sequence_after_reencoding(self):
        pattern = "testsrc2=s=192x108:r=10:d=2"
        first = self.make_edit_clip("before", pattern + ",trim=end_frame=12", audio="sine=d=2")
        second = self.make_edit_clip("after", pattern + ",trim=start_frame=7,setpts=PTS-STARTPTS")
        report = self.overlap_report(first, second, tolerance=6)
        self.assertEqual(report["status"], "candidate", report)
        match, = report["candidates"]
        self.assertEqual((match["frames"], match["outgoing_start_frame"]), (5, 7))
        self.assertAlmostEqual(match["outgoing_start_seconds"], 0.7)
        self.assertAlmostEqual(match["incoming_last_seconds"], 0.4)
        self.assertAlmostEqual(report["outgoing_last_seconds"], 1.1)

    def test_overlap_single_shared_frame_and_clean_continuation(self):
        pattern = "testsrc2=s=192x108:r=10:d=2"
        first = self.make_edit_clip("before", pattern + ",trim=end_frame=12")
        for start, expected in [(11, "candidate"), (12, "none")]:
            with self.subTest(start=start):
                second = self.make_edit_clip("after", pattern + f",trim=start_frame={start},setpts=PTS-STARTPTS")
                report = self.overlap_report(first, second)
                self.assertEqual(report["status"], expected, report)
                self.assertEqual([m["frames"] for m in report["candidates"]], [1] if start == 11 else [])

    def test_overlap_marks_static_and_single_frame_clips_for_review(self):
        hold = self.make_edit_clip("hold", "color=black:s=96x54:r=10:d=2")
        still = self.make_edit_clip("still", "color=black:s=96x54:r=10:d=0.1")
        for other in (hold, still):
            report = self.overlap_report(hold, other, window=3)
            self.assertEqual(report["status"], "ambiguous")
            self.assertIn("flat_boundary", report["review_reasons"])
            self.assertLessEqual(len(report["candidates"]), 3)

    def test_overlap_not_fooled_by_a_small_moving_object(self):
        base = "color=black:s=192x108:r=10:d=1,drawbox=y=40:w=12:h=12:color=white:t=fill:x="
        left = self.make_edit_clip("left", base + "20")
        right = self.make_edit_clip("right", base + "100")
        self.assertEqual(self.overlap_report(left, right)["status"], "none")

    def test_overlap_flags_different_timing(self):
        pattern = "testsrc2=s=192x108:r=10:d=2"
        first = self.make_edit_clip("before", pattern + ",trim=end_frame=12")
        slower = self.make_edit_clip("after", pattern + ",trim=start_frame=7,setpts=2*(PTS-STARTPTS),fps=5")
        report = self.overlap_report(first, slower, tolerance=6)
        self.assertIn("different_timing", report["review_reasons"], report)
        self.assertAlmostEqual(report["candidates"][0]["incoming_last_seconds"], 0.8)

    def test_overlap_uses_presentation_times_across_an_irregular_gap(self):
        pattern = "testsrc2=s=192x108:r=10:d=2"
        first = self.make_edit_clip("before", pattern + ",trim=end_frame=12")
        path = os.path.join(self.tmp, "variable.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", pattern,
                        "-vf", "trim=start_frame=7,setpts='PTS-STARTPTS+if(gte(N,2),3,0)'",
                        "-fps_mode", "vfr", "-c:v", "libx264", path], check=True, capture_output=True)
        report = self.overlap_report(first, path, tolerance=6)
        self.assertIn("different_timing", report["review_reasons"], report)
        self.assertAlmostEqual(report["candidates"][0]["incoming_last_seconds"], 0.7)

    def test_overlap_uses_one_clock_across_a_resolution_change(self):
        parts = []
        for width, offset in ((64, 0), (96, 2)):
            part = os.path.join(self.tmp, f"shot-{width}.ts")
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={width}x64:r=10:d=2",
                            "-c:v", "libx264", "-bf", "0", "-muxdelay", "0", "-output_ts_offset", str(offset), part],
                           check=True, capture_output=True)
            with open(part, "rb") as stream:
                parts.append(stream.read())
        mixed = os.path.join(self.tmp, "shot-resolution-change.ts")
        with open(mixed, "wb") as stream:
            stream.write(b"".join(parts))
        following = self.make_edit_clip("next", "testsrc2=s=96x64:r=10:d=2,trim=start_frame=14,setpts=PTS-STARTPTS")
        report = self.overlap_report(mixed, following, window=8, tolerance=6)
        match, = report["candidates"]
        self.assertEqual((match["frames"], match["outgoing_start_frame"]), (6, 34))
        self.assertAlmostEqual(match["outgoing_start_seconds"], 3.4)
        self.assertAlmostEqual(report["outgoing_last_seconds"], 3.9)

    def test_edit_blueprint_measures_reference_cuts_color_and_audio(self):
        reference = self.make_edit_clip(
            "reference",
            "color=black:s=96x64:r=10:d=2,geq=lum='if(lt(N,6),45,170)+30*X/W':cb=128:cr=145,setsar=4/3",
            audio="aevalsrc='0.7*sin(2*PI*440*t)*(between(t,0.2,0.29)+between(t,1.15,1.24))':s=16000:d=3",
        )
        blueprint, data = self.extract_edit(reference)
        self.assertEqual(blueprint["props"]["shot_count"], 2)
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["video"]["aspect_ratio"], {"numerator": 2, "denominator": 1})
        self.assertEqual(data["video"]["fps"], {"numerator": 10, "denominator": 1})
        self.assertEqual(data["cuts_seconds"], [0.6])
        self.assertEqual(data["shot_durations_seconds"], [0.6, 1.4])
        self.assertGreater(data["color"]["contrast"], 50)
        self.assertGreater(data["color"]["mean_rgb"][0], data["color"]["mean_rgb"][2])
        self.assertGreater(data["color"]["dominant_colors"][0]["share"], 0.1)
        self.assertEqual(len(data["audio"]["energy_dbfs"]), 40)
        self.assertIsNone(data["audio"]["energy_dbfs"][0])
        self.assertEqual(len(data["audio"]["onset_peaks_seconds"]), 2)
        for onset, expected in zip(data["audio"]["onset_peaks_seconds"], (0.2, 1.15)):
            self.assertAlmostEqual(onset, expected, delta=0.05)
        _, high_threshold = self.extract_edit(reference, {"threshold": 100})
        self.assertEqual(high_threshold["cuts_seconds"], [])

    def test_apply_blueprint_matches_clip_boundaries_and_keeps_target_audio(self):
        reference = self.make_edit_clip(
            "timing", "color=black:s=96x64:r=10:d=2,drawbox=color=white:t=fill:enable='gte(n,6)'",
        )
        first = self.make_edit_clip(
            "first", "color=0x404040:s=80x64:r=20:d=1",
            audio="aevalsrc='0.6*sin(2*PI*440*t)*between(t,0.45,0.7)':s=16000:d=1",
        )
        second = self.make_edit_clip("second, silent", "color=0xa0a0a0:s=64x80:r=15:d=1")
        blueprint, reference_data = self.extract_edit(reference)
        self.assertEqual(reference_data["audio"]["energy_dbfs"], [])
        self.assertEqual(reference_data["audio"]["onset_peaks_seconds"], [])
        reply = self.apply_edit(first, blueprint, second)
        self.assertIn("result", reply, reply)
        video = reply["result"]["outputs"]["video"]
        self.assertEqual((video["props"]["width"], video["props"]["height"]), (96, 64))
        frames = subprocess.run(
            [FFMPEG, "-v", "error", "-i", video["path"], "-map", "0:v",
             "-vf", "crop=16:16,scale=1:1,format=gray", "-f", "rawvideo", "-"],
            check=True, capture_output=True,
        ).stdout
        self.assertEqual(len(frames), 20)
        self.assertLess(max(frames[:6]) + 96, min(frames[6:]))
        _, data = self.extract_edit(video["path"])
        self.assertEqual(data["video"]["fps"], {"numerator": 10, "denominator": 1})
        self.assertEqual(data["cuts_seconds"], [0.6])
        self.assertAlmostEqual(data["audio"]["onset_peaks_seconds"][0], 0.27, delta=0.06)
        self.assertTrue(all(level is None or level < -65 for level in data["audio"]["energy_dbfs"][14:]))

    def test_apply_blueprint_reads_one_saved_by_windows_programs(self):
        clip = self.make_edit_clip("clip", "color=black:s=96x64:r=10:d=1")
        blueprint, data = self.extract_edit(clip)
        for encoding in ("utf-8-sig", "utf-16"):
            with self.subTest(encoding=encoding):
                with open(blueprint["path"], "w", encoding=encoding) as f:
                    json.dump(data, f)
                self.assertIn("result", self.apply_edit(clip, blueprint))

    def test_apply_blueprint_retimes_a_single_silent_clip_at_fractional_rate(self):
        reference = self.make_edit_clip(
            "fractional",
            "color=black:s=64x64:r=24000/1001:d=1,drawbox=color=white:t=fill:enable='between(n,5,13)'",
        )
        target = self.make_edit_clip(
            "one target",
            "color=gray:s=64x64:r=24:d=1.5,geq=lum='40+60*floor(N/12)':cb=128:cr=128",
        )
        blueprint, data = self.extract_edit(reference)
        self.assertEqual(blueprint["props"]["shot_count"], 3)
        self.assertEqual(data["video"]["fps"], {"numerator": 24000, "denominator": 1001})
        reply = self.apply_edit(target, blueprint)
        self.assertIn("result", reply, reply)
        result = reply["result"]["outputs"]["video"]
        self.assertFalse(result["props"]["has_audio"])
        frames = subprocess.run(
            [FFMPEG, "-v", "error", "-i", result["path"], "-vf", "scale=1:1,format=gray", "-f", "rawvideo", "-"],
            check=True, capture_output=True,
        ).stdout
        self.assertEqual(len(frames), 24)
        self.assertLess(max(frames[:5]), min(frames[5:14]))
        self.assertLess(max(frames[5:14]), min(frames[14:]))

    def test_edit_blueprint_coalesces_a_vfr_cut_before_the_first_output_frame(self):
        reference = os.path.join(self.tmp, "two milliseconds.mp4")
        picture = ("color=black:s=96x64:r=30:d=1,"
                   "drawbox=color=white:t=fill:enable='eq(n,1)+gte(n,15)',"
                   "settb=1/16000,setpts='if(eq(N,1),32,PTS)'")
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", picture, "-c:v", "libx264", "-bf", "0",
                        "-enc_time_base:v", "filter", "-fps_mode", "passthrough", reference],
                       check=True, capture_output=True)
        blueprint, data = self.extract_edit(reference)
        target = self.make_edit_clip("different footage", "color=red:s=96x64:r=24:d=1")
        reply = self.apply_edit(target, blueprint)
        self.assertIn("result", reply, reply)
        self.assertEqual(data["video"]["fps"], {"numerator": 30, "denominator": 1})
        self.assertEqual(data["measured_cuts_seconds"], [0.002, 0.5])
        self.assertEqual(data["cuts_seconds"], [0.5])
        self.assertEqual(data["shot_durations_seconds"], [0.5, 0.5])
        self.assertEqual(blueprint["props"]["shot_count"], 2)
        output = reply["result"]["outputs"]["video"]
        self.assertAlmostEqual(output["props"]["duration"], 1, places=3)

    def test_edit_blueprint_refuses_references_outside_renderer_limits(self):
        for name, picture, message in (
            ("fast", "color=black:s=64x64:r=300:d=0.1", "frame rate"),
            ("wide", "color=black:s=200x200:r=10:d=0.2,setsar=100/1", "frame size"),
            ("busy", f"color=black:s=64x64:r=30:d={2 * (edits.MAX_SHOTS + 1) / 30 + 0.01},"
                     "drawbox=color=white:t=fill:enable='mod(floor(n/2),2)'", "shots"),
        ):
            with self.subTest(name=name):
                reference = self.make_edit_clip(name, picture)
                reply = self.invoke("video.analyze.edit-blueprint@1", "video", reference)
                error = reply["error"]["data"]
                self.assertEqual(error["code"], "video.edit-reference-limit")
                self.assertIn(message, error["message"])

    def test_apply_blueprint_reports_invalid_timing_and_incompatible_clip_counts(self):
        blueprint, data = self.extract_edit(self.video, {"threshold": 100})
        reply = self.apply_edit(self.video, blueprint, self.video)
        self.assertEqual(reply["error"]["data"]["code"], "video.edit-clip-count")
        too_many = {**data, "duration_seconds": edits.MAX_SHOTS + 1, "cuts_seconds": list(range(1, edits.MAX_SHOTS + 1)),
                    "shot_durations_seconds": [1] * (edits.MAX_SHOTS + 1)}
        too_wide = {**data, "video": {**data["video"], "height": 200, "aspect_ratio": {"numerator": 100, "denominator": 1}}}
        too_fast = {**data, "video": {**data["video"], "fps": {"numerator": 300, "denominator": 1}}}
        for malformed in ({"version": 9}, {**data, "cuts_seconds": [0.01], "shot_durations_seconds": [0.01, 1.99]},
                          too_many, too_wide, too_fast):
            with self.subTest(data=malformed):
                with open(blueprint["path"], "w", encoding="utf-8") as stream:
                    json.dump(malformed, stream)
                error = self.apply_edit(self.video, blueprint)["error"]["data"]
                self.assertEqual(error["code"], "video.invalid-blueprint")
                self.assertIn("Extract a fresh", error["fix"])

    def test_video_to_gif_and_thumbnail_and_audio_extract(self):
        gif = self.invoke("video.format.to-animation@1", "video", self.video, {"format": "gif", "fps": 8, "width": 120})
        self.assertIn("result", gif)
        self.assertTrue(os.path.getsize(gif["result"]["outputs"]["image"]["path"]) > 100)

        thumb = self.invoke("video.frames.thumbnail@1", "video", self.video, {"time": 0.5, "width": 80})
        self.assertEqual(thumb["result"]["outputs"]["image"]["props"]["width"], 80)

        wav = self.invoke("video.audio.extract@1", "video", self.video, {"format": "mp3"})
        self.assertEqual(wav["result"]["outputs"]["audio"]["format"], "mp3")

        muted = self.invoke("video.audio.mute@1", "video", self.video)
        self.assertFalse(muted["result"]["outputs"]["video"]["props"]["has_audio"])

    def test_lut_path_with_apostrophe(self):
        lut = os.path.join(self.tmp, "Sam's look, v2.cube")
        with open(lut, "w", encoding="utf-8") as f:
            f.write("LUT_3D_SIZE 2\n" + "".join(f"{r} {g} {b}\n" for b in (0, 1) for g in (0, 1) for r in (0, 1)))
        for intensity in (1.0, 0.5):
            res = self.invoke("video.color.apply-lut@1", "video", self.video, {"lut_path": lut, "intensity": intensity})
            self.assertIn("result", res)

    def test_video_crop_keeps_odd_offsets_on_subsampled_frames(self):
        # The white region starts at (5, 7), also the centered origin for 32x32.
        clip = self.make_edit_clip("border", "color=black:s=42x46:r=5:d=1,format=yuv444p,"
                                   "drawbox=x=5:y=7:w=32:h=32:color=white:t=fill")
        for offsets in ({"x": 5, "y": 7}, {}, {"x": 4, "y": 6}):
            with self.subTest(offsets=offsets):
                reply = self.invoke("video.transform.crop@1", "video", clip,
                                    {"width": 32, "height": 32, **offsets})
                self.assertIn("result", reply, reply)
                path = reply["result"]["outputs"]["video"]["path"]
                pixels = subprocess.run(
                    [FFMPEG, "-v", "error", "-i", path, "-frames:v", "1",
                     "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                    check=True, capture_output=True).stdout
                self.assertEqual(len(pixels), 32 * 32)
                # The even origin deliberately includes a black row and column.
                border = offsets.get("x") == 4
                self.assertEqual(pixels[16] < 128, border)
                self.assertEqual(pixels[16 * 32] < 128, border)
                self.assertGreater(pixels[33], 128)

    def test_video_reframe_and_trim_and_rotate(self):
        reframed = self.invoke("video.transform.reframe@1", "video", self.video,
                               {"aspect": "9:16", "mode": "blur", "width": 180})
        props = reframed["result"]["outputs"]["video"]["props"]
        self.assertEqual((props["width"], props["height"]), (180, 320))

        trimmed = self.invoke("video.timeline.trim@1", "video", self.video, {"start": 0.0, "end": 0.8})
        self.assertLess(trimmed["result"]["outputs"]["video"]["props"]["duration"], 1.3)

        rot = self.invoke("video.transform.rotate@1", "video", self.video, {"mode": "cw90"})
        rprops = rot["result"]["outputs"]["video"]["props"]
        self.assertEqual((rprops["width"], rprops["height"]), (120, 160))

    def test_contact_sheet_samples_the_whole_video(self):
        video = os.path.join(self.tmp, "long.mp4")
        subprocess.run([FFMPEG, "-f", "lavfi", "-i", "color=black:s=32x32:r=1:d=60",
                        "-vf", "negate=enable='gte(t,30)'", video], check=True, capture_output=True)
        res = self.invoke("video.frames.contact-sheet@1", "video", video, {"columns": 2, "rows": 1, "tile_width": 32})
        image = res["result"]["outputs"]["image"]["path"]
        pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", image, "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        self.assertLess(pixels[0], 10)
        self.assertGreater(pixels[-1], 245)

    def test_review_flags_find_black_and_frozen_intervals(self):
        video = os.path.join(self.tmp, "review-flags.mp4")
        subprocess.run([FFMPEG, "-y",
                        "-f", "lavfi", "-i", "testsrc2=s=96x64:r=10:d=1",
                        "-f", "lavfi", "-i", "color=black:s=96x64:r=10:d=1",
                        "-f", "lavfi", "-i", "testsrc2=s=96x64:r=10:d=1",
                        "-f", "lavfi", "-i", "color=white:s=96x64:r=10:d=2",
                        "-filter_complex", "[0:v][1:v][2:v][3:v]concat=n=4:v=1:a=0",
                        "-c:v", "libx264", video], check=True, capture_output=True)
        result = self.invoke("video.analyze.review-flags@1", "video", video,
                             {"minimum_black_seconds": 0.3, "minimum_frozen_seconds": 0.5})
        with open(result["result"]["outputs"]["report"]["path"], encoding="utf-8") as f:
            report = json.load(f)
        intervals = report["intervals"]
        self.assertEqual(report["count"], 3)
        self.assertEqual([item["kind"] for item in intervals], ["black", "frozen", "frozen"])
        for interval in intervals[:2]:
            self.assertAlmostEqual(interval["start_seconds"], 1, delta=0.1)
            self.assertAlmostEqual(interval["end_seconds"], 2, delta=0.1)
        self.assertAlmostEqual(intervals[-1]["start_seconds"], 3, delta=0.1)
        self.assertIsNone(intervals[-1]["end_seconds"])
        self.assertGreater(intervals[-1]["observed_seconds"], 1.5)

    def test_review_flags_ignore_audio_tail_and_report_no_transition(self):
        video = os.path.join(self.tmp, "review-audio-tail.mp4")
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=black:s=32x32:r=10:d=1",
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=5",
                        "-c:v", "libx264", "-c:a", "aac", video], check=True, capture_output=True)
        result = self.invoke("video.analyze.review-flags@1", "video", video,
                             {"minimum_black_seconds": 0.3, "minimum_frozen_seconds": 0.3})
        with open(result["result"]["outputs"]["report"]["path"], encoding="utf-8") as f:
            report = json.load(f)
        self.assertEqual(report["count"], 2)
        self.assertLessEqual(report["observed_until_seconds"], 1.01)
        for interval in report["intervals"]:
            self.assertAlmostEqual(interval["start_seconds"], 0, delta=0.01)
            self.assertIsNone(interval["end_seconds"])
            self.assertGreater(interval["observed_seconds"], 0.8)

    def test_review_flags_leave_a_moving_picture_alone(self):
        video = os.path.join(self.tmp, "review-moving.mp4")
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "testsrc2=s=96x64:r=10:d=2",
                        "-c:v", "libx264", video], check=True, capture_output=True)
        result = self.invoke("video.analyze.review-flags@1", "video", video)
        with open(result["result"]["outputs"]["report"]["path"], encoding="utf-8") as f:
            self.assertEqual(json.load(f)["intervals"], [])

    def test_review_flags_counts_the_display_time_of_the_last_frozen_frame(self):
        video = os.path.join(self.tmp, "review-low-rate-freeze.mp4")
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=blue:s=64x64:r=1:d=2",
                        "-c:v", "libx264", video], check=True, capture_output=True)
        result = self.invoke("video.analyze.review-flags@1", "video", video,
                             {"minimum_frozen_seconds": 1.5})
        with open(result["result"]["outputs"]["report"]["path"], encoding="utf-8") as f:
            report = json.load(f)
        self.assertEqual(report["intervals"], [{"kind": "frozen", "start_seconds": 0,
                                               "end_seconds": None, "observed_seconds": 2}])

    def test_contact_sheet_uses_picture_duration_not_longer_audio(self):
        video = os.path.join(self.tmp, "long-audio.mp4")
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=white:s=32x32:r=24:d=1",
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=5",
                        "-c:v", "libx264", "-c:a", "aac", video], check=True, capture_output=True)
        res = self.invoke("video.frames.contact-sheet@1", "video", video,
                          {"columns": 3, "rows": 2, "tile_width": 32})
        image = res["result"]["outputs"]["image"]["path"]
        pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", image,
                                          "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        width = 96
        self.assertEqual(len(pixels), width * 64)
        centers = [pixels[(y * 32 + 16) * width + x * 32 + 16]
                   for y in range(2) for x in range(3)]
        self.assertTrue(all(value > 245 for value in centers), centers)

    def test_contact_sheet_can_fill_grid_from_a_single_frame(self):
        video = os.path.join(self.tmp, "single-frame.mp4")
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=white:s=32x32:r=24",
                        "-frames:v", "1", "-c:v", "libx264", video], check=True, capture_output=True)
        res = self.invoke("video.frames.contact-sheet@1", "video", video,
                          {"columns": 3, "rows": 2, "tile_width": 32})
        image = res["result"]["outputs"]["image"]["path"]
        pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", image,
                                          "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        self.assertEqual(len(pixels), 96 * 64)
        self.assertGreater(min(pixels), 245)

    def test_short_clip_still_produces_a_preview_frame(self):
        res = self.invoke("video.frames.extract@1", "video", self.video, {"fps": 0.1})
        self.assertEqual(res["result"]["outputs"]["archive"]["props"]["count"], 1)

    def test_image_overlay_keeps_all_video_frames(self):
        thumb = self.invoke("video.frames.thumbnail@1", "video", self.video, {"time": 0.5, "width": 80})
        still = thumb["result"]["outputs"]["image"]["path"]
        res = self.invoke("video.composite.overlay@1", "video", self.video, {"overlay_path": still})
        video = res["result"]["outputs"]["video"]["path"]
        pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", video, "-an", "-f", "rawvideo",
                                          "-pix_fmt", "gray", "-"])
        self.assertEqual(len(pixels), 160 * 120 * 30)

    def test_a_mono_clip_does_not_turn_the_others_mono(self):
        def sound(name, source, rate):
            path = os.path.join(self.tmp, name)
            subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"aevalsrc={source}:s={rate}:d=1", path],
                           check=True, capture_output=True)
            return path

        def clip(name, audio):
            path = os.path.join(self.tmp, name)
            subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=s=160x120:r=15:d=1", "-i", audio, "-c:v", "libx264",
                            "-pix_fmt", "yuv420p", "-c:a", "aac", path], check=True, capture_output=True)
            return path

        voice = sound("voice.wav", "0.2*sin(2*PI*300*t)", 22050)
        music = sound("music.wav", "0.2*sin(2*PI*300*t)|0.2*sin(2*PI*15000*t)", 48000)
        for cap, first, key, second in (
                ("audio.mix.tracks@1", voice, "extra_audio", music),
                ("audio.edit.concat@1", voice, "extra_audio", music),
                ("video.timeline.concat@1", clip("voice.mp4", voice), "extra_videos", clip("music.mp4", music))):
            for more in ({}, {"crossfade": 0.2}) if cap == "audio.edit.concat@1" else ({},):
                res = self.run_with(cap, {cap.split(".")[0]: first}, {key: second, **more})
                out = next(iter(res["result"]["outputs"].values()))["path"]
                facts = subprocess.run([FFMPEG, "-i", out], capture_output=True, text=True).stderr
                self.assertRegex(facts, r"48000 Hz, stereo")
                right = subprocess.check_output([FFMPEG, "-v", "error", "-sseof", "-0.5", "-i", out, "-af",
                                                 "pan=mono|c0=c1,highpass=f=12000:p=2", "-f", "u8", "-"])
                self.assertGreater(max(right) - min(right), 20, cap)  # its bright right channel is still there

    def test_a_mono_clip_stays_as_loud_next_to_a_stereo_one(self):
        def sound(name, source):
            path = os.path.join(self.tmp, name)
            subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"aevalsrc={source}:s=48000:d=1", path], check=True, capture_output=True)
            return path

        def clip(name, audio):
            path = os.path.join(self.tmp, name)
            subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=s=64x64:r=15:d=1", "-i", audio, "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-b:a", "192k", path], check=True, capture_output=True)
            return path

        voice, silence = sound("voice.wav", "0.5*sin(2*PI*440*t)"), sound("silence.wav", "0|0")
        voice_clip, silent_clip = clip("voice.mp4", voice), clip("silence.mp4", silence)
        for cap, one, two, settings in (
                ("audio.edit.concat@1", voice, silence, {}), ("audio.edit.concat@1", voice, silence, {"crossfade": 0.2}),
                ("audio.mix.tracks@1", voice, silence, {"mix_volume": 1}), ("video.timeline.concat@1", voice_clip, silent_clip, {}),
                ("video.transition.crossfade@1", voice_clip, silent_clip, {"duration": 0.2})):
            kind = cap.split(".")[0]
            for first, second in ((one, two), (two, one)):
                with self.subTest(cap=cap, settings=settings, mono_first=first == one):
                    res = self.run_with(cap, {kind: first}, {f"extra_{'videos' if kind == 'video' else kind}": second, **settings})
                    raw = subprocess.check_output([FFMPEG, "-v", "error", "-i", res["result"]["outputs"][kind]["path"],
                                                   "-map", "0:a", "-f", "f32le", "-"])
                    heard = array.array("f", raw)
                    for side in (heard[0::2], heard[1::2]):
                        self.assertAlmostEqual(max(side), 0.5, delta=0.02 if kind == "video" else 0.001)

    def test_mix_and_join_preserve_the_surround_layout_and_rear_channel(self):
        voice = os.path.join(self.tmp, "speech.wav")
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "sine=r=22050:d=0.4", voice],
                       check=True, capture_output=True)
        for layout, count in (("quad", 4), ("3.0", 3), ("5.1(side)", 6)):
            music = os.path.join(self.tmp, "surround.wav")
            source = "|".join(["0"] * (count - 1) + ["0.4*sin(2*PI*1100*t)"])
            subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"aevalsrc={source}:s=48000:d=1:c={layout}", music],
                           check=True, capture_output=True)
            for cap in ("audio.edit.concat@1", "audio.mix.tracks@1"):
                with self.subTest(layout=layout, cap=cap):
                    res = self.run_with(cap, {"audio": voice}, {"extra_audio": music})
                    out = res["result"]["outputs"]["audio"]["path"]
                    facts = subprocess.run([FFMPEG, "-i", out], capture_output=True, text=True).stderr
                    self.assertIn(f"48000 Hz, {layout},", facts)
                    rear = subprocess.check_output([FFMPEG, "-v", "error", "-sseof", "-0.3", "-i", out,
                                                    "-af", f"pan=mono|c0=c{count-1}", "-f", "u8", "-"])
                    self.assertGreater(max(rear) - min(rear), 30)

    def test_split_keeps_the_recording_title_and_artist(self):
        for extension in ("mp3", "ogg", "opus"):
            with self.subTest(source=extension):
                self._check_split_tags(extension)

    def _check_split_tags(self, extension):
        song = os.path.join(self.tmp, "tagged." + extension)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=1",
                        "-metadata", "title=Afternoon", "-metadata", "artist=River", song], check=True)
        for fmt in ("mp3", "flac", "wav"):
            result = self.invoke("audio.edit.split@1", "audio", song, {"format": fmt, "segment_seconds": 0.5})
            with zipfile.ZipFile(result["result"]["outputs"]["archive"]["path"]) as zf:
                parts = [name for name in zf.namelist() if name.endswith("." + fmt)]
                self.assertEqual(len(parts), 2)
                for name in parts:
                    with self.subTest(part=name):
                        path = zf.extract(name, path=self.tmp)
                        tags = subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-f", "ffmetadata", "-"])
                        self.assertIn(b"title=afternoon", tags.lower())
                        self.assertIn(b"artist=river", tags.lower())

    def test_split_flac_parts_start_at_zero_and_know_their_length(self):
        tone = os.path.join(self.tmp, "to-split.wav")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=r=44100:d=14", "-c:a", "pcm_s24le", tone], check=True)
        for seconds, lengths in ((4, [4, 4, 4, 2]), (0.25, [0.25] * 56)):
            with self.subTest(seconds=seconds):
                res = self.invoke("audio.edit.split@1", "audio", tone, {"format": "flac", "segment_seconds": seconds})
                parts = tempfile.mkdtemp(dir=self.tmp)
                with zipfile.ZipFile(res["result"]["outputs"]["archive"]["path"]) as zf:
                    zf.extractall(parts)
                names = sorted(name for name in os.listdir(parts) if not name.endswith(".json"))
                self.assertEqual(names, [f"part_{n:04d}.flac" for n in range(len(lengths))])
                total = 0
                for name, length in zip(names, lengths):
                    facts = subprocess.run([FFMPEG, "-i", os.path.join(parts, name)], capture_output=True, text=True).stderr
                    minutes, secs = re.search(r"Duration: 00:(\d+):([\d.]+), start: 0\.0+,", facts).groups()
                    self.assertAlmostEqual(int(minutes) * 60 + float(secs), length, delta=0.1)
                    self.assertIn("(24 bit)", facts)
                    total += len(subprocess.check_output([FFMPEG, "-v", "error", "-i", os.path.join(parts, name),
                                                          "-f", "s16le", "-"])) // 2
                self.assertEqual(total, 14 * 44100)

    def test_split_parts_have_the_asked_length_and_no_gaps(self):
        for rate, seconds, count in ((44100, 1, 3), (8000, 0.25, 8), (44100, 0.7, 4), (96000, 1, 2)):
            tone = os.path.join(self.tmp, "steady.wav")
            subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                            f"aevalsrc=0.5*sin(2*PI*440*t):s={rate}:d={seconds * count}", tone], check=True)
            for fmt in ("wav", "flac", "mp3"):
                with self.subTest(rate=rate, seconds=seconds, fmt=fmt):
                    res = self.invoke("audio.edit.split@1", "audio", tone, {"format": fmt, "segment_seconds": seconds})
                    parts = tempfile.mkdtemp(dir=self.tmp)
                    with zipfile.ZipFile(res["result"]["outputs"]["archive"]["path"]) as zf:
                        zf.extractall(parts)
                    names = sorted(name for name in os.listdir(parts) if name.endswith(fmt))
                    self.assertEqual(len(names), count)         # an MP3 had one more, without any sound in it
                    for name in names:
                        sound = array.array("f", subprocess.check_output(
                            [FFMPEG, "-v", "error", "-i", os.path.join(parts, name), "-ar", str(rate), "-f", "f32le", "-"]))
                        self.assertAlmostEqual(len(sound) / rate, seconds, delta=0.001)
                        self.assertGreater(max(sound[:rate // 200]), 0.3)       # the tone plays from the first 5 ms on

    def test_split_cuts_at_the_asked_times_also_between_samples(self):
        # 0.333 s is 14685.3 samples at 44.1 kHz: no cut may miss its time by more than half a sample, and nothing may add up.
        for rate, seconds, count in ((44100, 0.333, 4), (44100, 1.005, 4), (22050, 0.25, 60), (44100, 0.333, 2.4)):
            tone, total = os.path.join(self.tmp, "steady.wav"), round(rate * seconds * count)
            subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"aevalsrc=0.5*sin(2*PI*440*t):s={rate}:d=60,"
                            f"atrim=end_sample={total}", tone], check=True)
            samples = lambda path: array.array("h", subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-f", "s16le", "-"]))
            for fmt in ("wav", "flac", "mp3"):
                with self.subTest(rate=rate, seconds=seconds, count=count, fmt=fmt):
                    res = self.invoke("audio.edit.split@1", "audio", tone, {"format": fmt, "segment_seconds": seconds})
                    parts = tempfile.mkdtemp(dir=self.tmp)
                    with zipfile.ZipFile(res["result"]["outputs"]["archive"]["path"]) as zf:
                        zf.extractall(parts)
                    made = [samples(os.path.join(parts, name)) for name in sorted(os.listdir(parts)) if name.endswith(fmt)]
                    self.assertEqual(len(made), math.ceil(count))
                    at = 0
                    for number, part in enumerate(made[:-1], 1):
                        at += len(part)
                        self.assertLessEqual(abs(at - number * seconds * rate), 0.5 + 1e-6)
                    self.assertEqual(at + len(made[-1]), total)
                    if fmt != "mp3":
                        self.assertEqual(sum(made, array.array("h")), samples(tone))

    def test_split_low_rate_audio_to_ogg(self):
        speech = os.path.join(self.tmp, "speech.wav")
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "sine=r=22050:d=2", speech], check=True, capture_output=True)
        res = self.invoke("audio.edit.split@1", "audio", speech, {"format": "ogg"})
        self.assertGreaterEqual(res["result"]["outputs"]["archive"]["props"]["count"], 2)

    def spotlight_frames(self, **settings):
        src = self.make_edit_clip("even-gray", "color=gray:s=160x96:r=10:d=2")
        reply = self.invoke("video.color.spotlight@1", "video", src, settings)
        self.assertIn("result", reply, reply)
        out = reply["result"]["outputs"]["video"]
        self.assertFalse(out["props"]["has_audio"])
        pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", out["path"], "-pix_fmt", "gray",
                                          "-f", "rawvideo", "-"])
        self.assertEqual(len(pixels), 20 * 160 * 96)
        return lambda frame, x=80, y=48: pixels[(frame*96 + y)*160 + x]

    def test_spotlight_moves_only_inside_selected_time_and_area(self):
        sample = self.spotlight_frames(start=.5, end=1.5, x=.25, to_x=.75, radius_x=.12, strength=.65)
        self.assertAlmostEqual(sample(4, 40), 128, delta=6)
        self.assertGreater(sample(5, 40), 195)
        self.assertAlmostEqual(sample(5, 80), 128, delta=6)
        self.assertGreater(sample(10), 195)
        self.assertAlmostEqual(sample(10, 40), 128, delta=6)
        self.assertGreater(sample(14, 112), 195)
        self.assertAlmostEqual(sample(15, 120), 128, delta=6)

    def test_spotlight_softness_darkening_and_axis_radii(self):
        sample = self.spotlight_frames(strength=-.75, softness=1, radius_x=.25, radius_y=.125)
        self.assertLess(sample(3), 45)
        self.assertTrue(55 < sample(3, 100) < 110)
        self.assertAlmostEqual(sample(3, 80, 68), 128, delta=6)
        self.assertAlmostEqual(sample(3, 130), 128, delta=6)

    def test_spotlight_fades_and_hard_edge(self):
        sample = self.spotlight_frames(start=0, end=1, fade=2, softness=0, strength=.8)
        self.assertAlmostEqual(sample(0), 128, delta=6)
        self.assertLess(sample(2), sample(5))
        self.assertAlmostEqual(sample(2), sample(8), delta=6)
        self.assertAlmostEqual(sample(5), sample(5, 100), delta=6)
        self.assertAlmostEqual(sample(5, 122), 128, delta=6)

    def test_spotlight_keeps_original_audio_and_rejects_bad_times(self):
        reply = self.invoke("video.color.spotlight@1", "video", self.video)
        self.assertIn("result", reply, reply)
        def audio(path):
            return subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-map", "0:a:0",
                                            "-c:a", "copy", "-f", "adts", "-"])
        self.assertEqual(audio(reply["result"]["outputs"]["video"]["path"]), audio(self.video))
        for start, end in [(1, 1), (2, 1)]:
            reply = self.invoke("video.color.spotlight@1", "video", self.video, {"start": start, "end": end})
            self.assertEqual(reply["error"]["data"]["code"], "video.invalid-range")

    def test_spotlight_requires_a_picture_in_the_half_open_interval(self):
        source = self.make_edit_clip("short-picture", "color=gray:s=64x64:r=10:d=0.5", audio="sine=d=3")
        for start, end in ((0.31, 0.4), (1, 2), (10, 12)):
            with self.subTest(start=start, end=end):
                reply = self.invoke("video.color.spotlight@1", "video", source, {"start": start, "end": end})
                self.assertEqual(reply["error"]["data"]["code"], "video.empty-range")
        reply = self.invoke("video.color.spotlight@1", "video", source, {"start": 0.4, "end": 0.5})
        self.assertIn("result", reply, reply)

    def test_concat_preserves_sound_after_a_silent_clip(self):
        muted = self.invoke("video.audio.mute@1", "video", self.video)["result"]["outputs"]["video"]["path"]
        res = self.invoke("video.timeline.concat@1", "video", muted, {"extra_videos": self.video})
        video = res["result"]["outputs"]["video"]["path"]
        samples = subprocess.check_output([FFMPEG, "-v", "error", "-i", video, "-vn", "-f", "u8",
                                           "-ar", "8000", "-ac", "1", "-"])
        self.assertEqual(max(samples[:8000]), 128)
        self.assertGreater(max(samples[20000:]), 130)

    def flash_and_beep(self, name, *args):
        """A clip of 4 seconds that turns white and beeps at 2 seconds. Its sound starts at 1.5 seconds."""
        path = os.path.join(self.tmp, name)
        sound = os.path.join(self.tmp, "beep.m4a")
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "aevalsrc='0.5*sin(2*PI*600*t)*gte(t,0.5)':s=16000:d=2.5",
                        "-c:a", "aac", sound], check=True, capture_output=True)
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i",
                        "color=black:size=160x120:rate=20:duration=4,drawbox=t=fill:color=white:enable='gte(t,2)'",
                        "-itsoffset", "1.5", "-i", sound, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", *args, path],
                       check=True, capture_output=True)
        return path

    def flash_and_beep_times(self, video):
        """When a clip turns white, and when it becomes loud."""
        read = [FFMPEG, "-v", "error", "-i", video]
        picture = subprocess.check_output([*read, "-an", "-vf", "fps=20,scale=1:1", "-pix_fmt", "gray", "-f", "rawvideo", "-"])
        sound = subprocess.check_output([*read, "-vn", "-af", "aresample=8000:async=1:first_pts=0", "-ac", "1",
                                         "-f", "u8", "-"])
        return (next(n for n, level in enumerate(picture) if level > 128) / 20,
                next(n for n, level in enumerate(sound) if level > 150) / 8000)

    def test_sound_that_starts_later_stays_with_the_picture(self):
        for name in ("late.mp4", "late.ts"):
            clip = self.flash_and_beep(name)
            for capability, settings, expected in (
                ("video.timeline.change-speed@1", {"factor": 2}, 1),
                ("video.timeline.change-speed@1", {"factor": 0.5}, 4),
                ("video.timeline.cut-out@1", {"start": 0.5, "end": 1}, 1.5),
                ("video.timeline.cut-out@1", {"start": 3, "end": 3.5}, 2),
                ("video.composite.stack@1", {}, 2),
            ):
                with self.subTest(name=name, capability=capability, settings=settings):
                    video = self.invoke(capability, "video", clip, settings)["result"]["outputs"]["video"]["path"]
                    flash, beep = self.flash_and_beep_times(video)
                    self.assertAlmostEqual(flash, expected, delta=0.1)
                    self.assertAlmostEqual(beep, expected, delta=0.1)

    def test_sound_that_starts_later_keeps_its_place_when_extracted(self):
        for name in ("late.mp4", "late.ts", "late.mkv"):
            clip = self.flash_and_beep(name)
            for fmt in ("wav", "mp3"):
                with self.subTest(name=name, format=fmt):
                    audio = self.invoke("video.audio.extract@1", "video", clip, {"format": fmt})["result"]["outputs"]["audio"]["path"]
                    heard = subprocess.check_output([FFMPEG, "-v", "error", "-i", audio, "-ar", "8000", "-ac", "1", "-f", "u8", "-"])
                    # The beep is at 2 seconds in the video, so captions made from this sound fit the picture.
                    self.assertAlmostEqual(next(n for n, level in enumerate(heard) if level > 150) / 8000, 2, delta=0.1)
                    self.assertAlmostEqual(len(heard) / 8000, 4, delta=0.15)
        only_sound = os.path.join(self.tmp, "beep.m4a")
        audio = self.invoke("video.audio.extract@1", "video", only_sound)["result"]["outputs"]["audio"]["path"]
        heard = subprocess.check_output([FFMPEG, "-v", "error", "-i", audio, "-ar", "8000", "-ac", "1", "-f", "u8", "-"])
        self.assertAlmostEqual(next(n for n, level in enumerate(heard) if level > 150) / 8000, 0.5, delta=0.1)

    def test_sound_that_starts_later_stays_with_the_picture_played_backwards(self):
        for name in ("late.mp4", "late.ts"):
            clip = self.flash_and_beep(name)
            for mode, expected in (("reverse", 0), ("boomerang", 2)):
                with self.subTest(name=name, mode=mode):
                    video = self.invoke("video.timeline.reverse@1", "video", clip, {"mode": mode})["result"]["outputs"]["video"]["path"]
                    flash, beep = self.flash_and_beep_times(video)
                    self.assertAlmostEqual(flash, expected, delta=0.1)
                    self.assertAlmostEqual(beep, expected, delta=0.1)

    def test_stack_ends_with_the_picture_when_sound_is_longer_or_shorter(self):
        short = os.path.join(self.tmp, "stack-short.mp4")
        subprocess.run([
            FFMPEG, "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=15:duration=1",
            "-c:v", "libx264", short,
        ], check=True, capture_output=True)
        for seconds, layout in ((2, "horizontal"), (0.5, "vertical")):
            with self.subTest(seconds=seconds, layout=layout):
                primary = os.path.join(self.tmp, f"stack-primary-{seconds}.mp4")
                subprocess.run([
                    FFMPEG, "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=15:duration=2",
                    "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=16000:duration={seconds}",
                    "-c:v", "libx264", "-c:a", "aac", primary,
                ], check=True, capture_output=True)
                res = self.invoke("video.composite.stack@1", "video", primary,
                                  {"second_video": short, "layout": layout})
                video = res["result"]["outputs"]["video"]["path"]
                frames = subprocess.check_output([FFMPEG, "-v", "error", "-i", video, "-an",
                                                  "-f", "rawvideo", "-pix_fmt", "gray", "-"])
                self.assertEqual(len(frames), 15 * 2 * 160 * 120)
                samples = subprocess.check_output([FFMPEG, "-v", "error", "-i", video, "-vn",
                                                   "-ar", "8000", "-ac", "1", "-f", "u8", "-"])
                self.assertAlmostEqual(len(samples) / 8000, 1, delta=0.08)
                self.assertGreater(max(samples[:2000]), 135)
                if seconds < 1:
                    self.assertLessEqual(max(samples[6000:]), 129)

    def test_stack_keeps_only_the_primary_clips_audio_tracks(self):
        dual = os.path.join(self.tmp, "stack-dual.mp4")
        silent = os.path.join(self.tmp, "stack-silent.mp4")
        subprocess.run([FFMPEG, "-i", self.video, "-map", "0:v", "-map", "0:a", "-map", "0:a", "-c", "copy", dual],
                       check=True, capture_output=True)
        subprocess.run([FFMPEG, "-i", self.video, "-an", "-c", "copy", "-t", "1", silent],
                       check=True, capture_output=True)
        result = self.invoke("video.composite.stack@1", "video", dual, {"second_video": silent})
        video = result["result"]["outputs"]["video"]["path"]
        for track in ("0:a:0", "0:a:1"):
            samples = subprocess.check_output([FFMPEG, "-v", "error", "-i", video, "-map", track,
                                               "-ar", "8000", "-ac", "1", "-f", "u8", "-"])
            self.assertAlmostEqual(len(samples) / 8000, 1, delta=0.08)
        result = self.invoke("video.composite.stack@1", "video", silent, {"second_video": dual})
        self.assertFalse(result["result"]["outputs"]["video"]["props"]["has_audio"])

    def test_crossfade_cannot_exceed_a_clip(self):
        bad = self.invoke("audio.edit.concat@1", "audio", self.audio, {"crossfade": 3})
        self.assertIn("crossfade", bad["error"]["message"])
        good = self.invoke("audio.edit.concat@1", "audio", self.audio, {"crossfade": 0.5})
        self.assertAlmostEqual(good["result"]["outputs"]["audio"]["props"]["duration"], 3.5, delta=0.02)

    def test_crossfade_uses_decoded_samples(self):
        clip = os.path.join(self.tmp, "short.wav")
        with wave.open(clip, "wb") as f:
            f.setparams((1, 2, 48000, 0, "NONE", ""))
            f.writeframes(bytes(5952 * 2))
        for seconds, overlap in ((0.122, 5856), (0.124, 5952), (0.0001, 5)):
            with self.subTest(seconds=seconds):
                result = self.invoke("audio.edit.concat@1", "audio", clip, {"crossfade": seconds})
                self.assertIn("result", result)
                with wave.open(result["result"]["outputs"]["audio"]["path"]) as f:
                    self.assertEqual(f.getnframes(), 2 * 5952 - overlap)

    def test_crossfade_rejects_a_shorter_second_clip(self):
        clip = os.path.join(self.tmp, "second.wav")
        with wave.open(clip, "wb") as f:
            f.setparams((1, 2, 48000, 0, "NONE", ""))
            f.writeframes(bytes(6192 * 2))
        bad = self.invoke("audio.edit.concat@1", "audio", self.audio, {"crossfade": 0.13, "extra_audio": clip})
        self.assertIn("error", bad)
        self.assertIn("crossfade", bad["error"]["message"])

    def color_clip(self, name, color, seconds=2, size="160x120", rate=15, tone=None, tone_seconds=None):
        path = os.path.join(self.tmp, 'crossfade-' + name)
        if os.path.isfile(path):
            return path
        sound = ["-f", "lavfi", "-i", f"sine=frequency={tone}:sample_rate=16000:duration={tone_seconds or seconds}",
                 "-c:a", "aac"] if tone else []
        subprocess.run([FFMPEG, "-v", "error", "-y",
                        "-f", "lavfi", "-i", f"color={color}:size={size}:rate={rate}:duration={seconds}",
                        *sound, "-c:v", "libx264", "-pix_fmt", "yuv420p", path], check=True, capture_output=True)
        return path

    def join(self, first, *others, **settings):
        res = self.invoke("video.transition.crossfade@1", "video", first,
                          {"extra_videos": ",".join(others), **settings})
        self.assertNotIn("error", res)
        return res["result"]["outputs"]["video"]

    def pixels(self, path, seconds, *points):
        """The colours at some points of a 160x120 frame."""
        frame = subprocess.check_output([FFMPEG, "-v", "error", "-ss", str(seconds), "-i", path, "-frames:v", "1",
                                         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
        return [tuple(frame[(y * 160 + x) * 3:][:3]) for x, y in points]

    def transition_pixel(self, path, seconds, x=80, y=60):
        return self.pixels(path, seconds, (x, y))[0]

    def loudness(self, path, start, end):
        samples = subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-vn", "-f", "u8",
                                           "-ar", "8000", "-ac", "1", "-"])
        return max(abs(n - 128) for n in samples[int(start * 8000):int(end * 8000)])

    def assertColor(self, pixel, wanted):
        for got, want in zip(pixel, wanted):
            self.assertAlmostEqual(got, want, delta=30, msg=f"{pixel} is not {wanted}")

    def ramp(self, name, seconds=2, sound=True):
        """A grey picture that grows brighter with every frame, so each moment can be told apart."""
        path = os.path.join(self.tmp, name)
        audio = ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=16000:duration={seconds}",
                 "-c:a", "aac"] if sound else []
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"color=black:size=64x48:rate=15:duration={seconds},format=gray,geq=lum='16+N*6'",
                        *audio, "-c:v", "libx264", "-crf", "1", "-pix_fmt", "yuv420p", path],
                       check=True, capture_output=True)
        return path

    def loop_levels(self, path):
        data = subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-f", "rawvideo",
                                        "-pix_fmt", "gray", "-"])
        return [data[i] for i in range(0, len(data), 64 * 48)]

    def loop(self, path, **settings):
        res = self.invoke("video.timeline.loop@1", "video", path, settings)
        self.assertIn("result", res, res)
        return res["result"]["outputs"]["video"]

    def still(self, name, colour, size="160x120"):
        path = os.path.join(self.tmp, name)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color={colour}:size={size}",
                        "-frames:v", "1", path], check=True, capture_output=True)
        return path

    def slideshow(self, pictures, inputs=None, **settings):
        extra = {name: {"path": path, "format": os.path.splitext(path)[1][1:]} for name, path in (inputs or {}).items()}
        settings = {"extra_images": ",".join(pictures[1:]), "punch": 0, **settings}
        return self.invoke("video.timeline.slideshow@1", "image", pictures[0], settings, extra_inputs=extra)

    def beats_file(self, name, times):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"beats_sec": times}, f)
        return path

    def chart_race(self, text, **settings):
        path = os.path.join(self.tmp, "table.csv")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return self.invoke("video.generate.chart-race@1", "table", path, settings)

    def race_pixel(self, video, at, x, y):
        raw = subprocess.run([FFMPEG, "-v", "error", "-ss", str(at), "-i", video, "-frames:v", "1", "-vf",
                              f"format=rgb24,crop=1:1:{x}:{y}", "-f", "rawvideo", "-"],
                             check=True, capture_output=True).stdout
        return tuple(raw)

    def test_chart_race_draws_the_bars_and_swaps_their_places(self):
        out = self.chart_race("Year,Red,Blue\n2021,100,10\n2022,100,400\n", width=640, height=360, fps=10,
                              hold=1, colors="#ff0000,#0000ff", background="#000000")
        self.assertIn("result", out, out)
        out = out["result"]["outputs"]["video"]
        self.assertEqual((out["props"]["width"], out["props"]["height"], out["props"]["bars"]), (640, 360, 2))
        self.assertAlmostEqual(out["props"]["duration"], 2.0, delta=0.15)
        x = 640 // 2 - 140          # just right of where the bars begin
        first, last = self.race_pixel(out["path"], 0, x, 100), self.race_pixel(out["path"], 1.9, x, 100)
        self.assertGreater(first[0], 180)       # red leads at the start
        self.assertGreater(last[2], 180)        # blue has overtaken it
        self.assertLess(last[0], 80)

    def test_chart_race_refuses_a_bad_table_and_a_bad_colour(self):
        for text, settings in (("Year,A,B\n1,x,2\n2,3,4\n", {}), ("Year,A,B\n1,1,2\n2,3,4\n", {"background": "blue"})):
            path = os.path.join(self.tmp, "table.csv")
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            res = self.call({"method": "invoke", "params": {"capability": "video.generate.chart-race@1",
                                       "inputs": {"table": {"path": path, "format": "csv"}},
                                       "settings": settings, "output_dir": self.tmp}})[0]
            self.assertEqual(res["error"]["data"]["code"], "video.bad-table", res)

    def screen_pixel(self, video, at, point):
        raw = subprocess.check_output([FFMPEG, "-v", "error", "-ss", str(at), "-i", video, "-frames:v", "1", "-vf",
                                       f"format=rgb24,crop=1:1:{point[0]}:{point[1]}", "-f", "rawvideo", "-"])
        return tuple(raw)

    def screen_recording(self):
        """Red with a blue patch near the bottom right corner, and sound."""
        path = os.path.join(self.tmp, "screen.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=red:size=320x180:rate=15:duration=2,drawbox=x=240:y=135:w=60:h=30:color=blue:t=fill",
                        "-f", "lavfi", "-i", "sine=duration=2", "-pix_fmt", "yuv420p", path],
                       check=True, capture_output=True)
        return path

    def test_frame_screen_puts_the_recording_on_a_background_with_round_corners(self):
        res = self.invoke("video.effects.frame-screen@1", "video", self.screen_recording(),
                          {"background": "#00ff00", "padding": 0.1, "corner_radius": 0.2, "shadow": 0})
        self.assertIn("result", res, res)
        out = res["result"]["outputs"]["video"]
        self.assertEqual((out["props"]["width"], out["props"]["height"], out["props"]["zooms"]), (320, 180, 0))
        self.assertAlmostEqual(out["props"]["duration"], 2.0, delta=0.1)
        self.assertTrue(out["props"]["has_audio"])
        # the recording is 256x144 at (32, 18): its very corner is rounded away
        for point, colour in (((5, 5), (0, 255, 0)), ((34, 20), (0, 255, 0)), ((160, 90), (255, 0, 0))):
            self.assertColor(self.screen_pixel(out["path"], 0.5, point), colour)

    def test_frame_screen_keeps_square_corners_opaque(self):
        recording = self.screen_recording()
        for radius in (0, 0.0005):
            with self.subTest(radius=radius):
                res = self.invoke("video.effects.frame-screen@1", "video", recording,
                                  {"background": "#000000", "padding": 0.1, "corner_radius": radius, "shadow": 0})
                path = res["result"]["outputs"]["video"]["path"]
                self.assertColor(self.screen_pixel(path, 0.5, (160, 90)), (255, 0, 0))

    def test_frame_screen_casts_a_shadow_below_the_recording(self):
        res = self.invoke("video.effects.frame-screen@1", "video", self.screen_recording(),
                          {"background": "#ffffff", "padding": 0.1, "shadow": 1})
        path = res["result"]["outputs"]["video"]["path"]
        below, above = self.screen_pixel(path, 0, (160, 165)), self.screen_pixel(path, 0, (160, 2))
        self.assertLess(below[0], above[0] - 30)

    def test_frame_screen_zooms_to_the_point_and_back(self):
        res = self.invoke("video.effects.frame-screen@1", "video", self.screen_recording(),
                          {"background": "#00ff00", "padding": 0.1, "ease": 0.2,
                           "zooms": [{"at": 0.4, "duration": 1.2, "x": 0.85, "y": 0.83, "zoom": 4}]})
        self.assertIn("result", res, res)
        path = res["result"]["outputs"]["video"]["path"]
        self.assertColor(self.screen_pixel(path, 0.1, (160, 90)), (255, 0, 0))
        self.assertColor(self.screen_pixel(path, 1.0, (160, 90)), (0, 0, 255))     # the patch now fills the middle
        self.assertColor(self.screen_pixel(path, 1.9, (160, 90)), (255, 0, 0))

    def test_frame_screen_says_why_it_cannot_be_made(self):
        video = self.screen_recording()
        for settings, code in (({"background": "green"}, "video.bad-colour"),
                               ({"zooms": "[{}]"}, "video.bad-zooms"),
                               ({"zooms": [{"at": 30}]}, "video.bad-zooms")):
            res = self.invoke("video.effects.frame-screen@1", "video", video, settings)
            self.assertEqual(res["error"]["data"]["code"], code, res)

    def fit_clip(self, name="fit.mkv", size="640x360", extra=()):
        path = os.path.join(self.tmp, name)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc2=size={size}:rate=30:duration=6,noise=alls=20:allf=t,format=yuv420p",
                        "-f", "lavfi", "-i", "sine=duration=6", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", *extra, path], check=True, capture_output=True)
        return path

    def fit_size(self, video, **settings):
        return self.invoke("video.encode.fit-size@1", "video", video, settings)

    def test_fit_size_lands_under_the_target_and_keeps_length_and_sound(self):
        video = self.fit_clip(size="1280x720")
        self.assertGreater(os.path.getsize(video), 2_000_000)
        out = self.fit_size(video, target_mb=2)["result"]["outputs"]["video"]
        self.assertLessEqual(os.path.getsize(out["path"]), 2_000_000)
        self.assertGreater(os.path.getsize(out["path"]), 1_500_000)
        self.assertAlmostEqual(out["props"]["duration"], 6, delta=0.2)
        self.assertTrue(out["props"]["has_audio"])

    def test_fit_size_makes_the_picture_smaller_unless_told_not_to(self):
        video = self.fit_clip(size="1280x720")
        small = self.fit_size(video, target_mb=0.4)["result"]["outputs"]["video"]["props"]
        self.assertTrue(small["resized"])
        self.assertLess(small["height"], 720)
        kept = self.fit_size(video, target_mb=1.5, resize="keep")["result"]["outputs"]["video"]["props"]
        self.assertEqual((kept["width"], kept["height"], kept["resized"]), (1280, 720, False))
        self.assertLessEqual(kept["size_bytes"], 1_500_000)

    def test_fit_size_can_remove_the_sound(self):
        out = self.fit_size(self.fit_clip(), target_mb=0.5, sound="remove")["result"]["outputs"]["video"]
        self.assertFalse(out["props"]["has_audio"])
        self.assertLessEqual(out["props"]["size_bytes"], 500_000)

    def test_fit_size_hands_back_a_file_that_already_fits_unchanged(self):
        video = self.fit_clip("fits.mp4")
        out = self.fit_size(video, target_mb=50)["result"]["outputs"]["video"]
        self.assertTrue(out["props"]["unchanged"])
        self.assertTrue(filecmp.cmp(video, out["path"], shallow=False))

    def test_fit_size_converts_a_small_file_of_another_kind_and_trims_an_odd_side(self):
        path = os.path.join(self.tmp, "odd.mkv")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=161x121:rate=15:duration=1,format=yuv444p", "-c:v", "ffv1", path],
                       check=True, capture_output=True)
        props = self.fit_size(path, target_mb=5)["result"]["outputs"]["video"]["props"]
        self.assertEqual((props["width"], props["height"], props["unchanged"]), (160, 120, False))
        self.assertLessEqual(props["size_bytes"], 5_000_000)

    def test_fit_size_keeps_sound_that_starts_late_in_its_place(self):
        path = os.path.join(self.tmp, "late.mkv")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=4",
                        "-itsoffset", "2", "-f", "lavfi", "-i", "sine=duration=2",
                        "-c:v", "libx264", "-crf", "5", "-c:a", "aac", path], check=True, capture_output=True)
        out = self.fit_size(path, target_mb=0.3)["result"]["outputs"]["video"]["path"]
        heard = subprocess.run([FFMPEG, "-hide_banner", "-i", out, "-af", "silencedetect=noise=-50dB:d=0.5",
                                "-f", "null", "-"], capture_output=True, text=True).stderr
        self.assertAlmostEqual(float(re.search(r"silence_end: ([\d.]+)", heard)[1]), 2, delta=0.2)

    def test_fit_size_refuses_a_target_that_is_too_small_and_names_one_that_works(self):
        video = self.fit_clip()
        res = self.fit_size(video, target_mb=0.01)
        self.assertEqual(res["error"]["data"]["code"], "video.target-too-small", res)
        smallest = float(re.search(r"at least ([\d.]+) MB", res["error"]["data"]["fix"])[1])
        self.assertIn("result", self.fit_size(video, target_mb=smallest))

    def test_slideshow_shows_each_picture_for_the_given_seconds(self):
        pictures = [self.still("red.png", "red"), self.still("lime.png", "lime"), self.still("blue.png", "blue")]
        res = self.slideshow(pictures, seconds=0.5)
        self.assertIn("result", res, res)
        video = res["result"]["outputs"]["video"]
        self.assertEqual((video["props"]["width"], video["props"]["height"]), (160, 120))
        self.assertAlmostEqual(video["props"]["duration"], 1.5, delta=0.05)
        self.assertFalse(video["props"]["has_audio"])
        for seconds, colour in ((0.2, (255, 0, 0)), (0.7, (0, 255, 0)), (1.2, (0, 0, 255))):
            self.assertColor(self.pixels(video["path"], seconds, (80, 60))[0], colour)

    def test_slideshow_changes_on_the_beat_and_lasts_as_long_as_the_music(self):
        pictures = [self.still("red.png", "red"), self.still("lime.png", "lime")]
        music = os.path.join(self.tmp, "music.wav")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=duration=2", music],
                       check=True, capture_output=True)
        beats = self.beats_file("beats.json", [0.3, 0.6, 1.4])
        res = self.slideshow(pictures, {"audio": music, "beats": beats})
        self.assertIn("result", res, res)
        video = res["result"]["outputs"]["video"]
        self.assertAlmostEqual(video["props"]["duration"], 2.0, delta=0.05)
        self.assertTrue(video["props"]["has_audio"])
        self.assertEqual(video["props"]["changes"], 3)
        red, lime = (255, 0, 0), (0, 255, 0)
        # just before and just after each beat; the pictures repeat in order
        for seconds, colour in ((0.23, red), (0.34, lime), (0.53, lime), (0.64, red), (1.34, red), (1.44, lime)):
            self.assertColor(self.pixels(video["path"], seconds, (80, 60))[0], colour)

    def test_slideshow_zooms_at_a_change_and_settles(self):
        first = self.still("black.png", "black")
        framed = os.path.join(self.tmp, "framed.png")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=black:size=160x120,drawbox=x=10:y=0:w=6:h=120:color=white:t=fill",
                        "-frames:v", "1", framed], check=True, capture_output=True)
        res = self.slideshow([first, framed], seconds=0.5, punch=0.2)
        self.assertIn("result", res, res)
        path = res["result"]["outputs"]["video"]["path"]
        # the stripe starts at x=10; while the picture is zoomed in it sits further left
        self.assertLess(self.pixels(path, 0.5, (14, 60))[0][0], 100)
        self.assertGreater(self.pixels(path, 0.9, (14, 60))[0][0], 180)

    def test_slideshow_drift_zooms_slowly_into_a_picture(self):
        framed = os.path.join(self.tmp, "drift.png")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=black:size=160x120,drawbox=x=20:y=0:w=6:h=120:color=white:t=fill",
                        "-frames:v", "1", framed], check=True, capture_output=True)
        res = self.slideshow([framed], seconds=2, drift=0.2)
        self.assertIn("result", res, res)
        path = res["result"]["outputs"]["video"]["path"]
        # the stripe starts at x=20 and moves out from the middle as the picture grows
        self.assertGreater(self.pixels(path, 0, (23, 60))[0][0], 180)
        self.assertLess(self.pixels(path, 1.9, (23, 60))[0][0], 100)

    def test_slideshow_limits_large_photos_without_squaring_them(self):
        self.assertEqual(slideshow.dimensions(6000, 4000, 0, 0), (3840, 2560))
        self.assertEqual(slideshow.dimensions(4000, 6000, 0, 0), (2560, 3840))
        self.assertEqual(slideshow.dimensions(6000, 4000, 0, 720), (1080, 720))

    def test_slideshow_cover_and_contain_keep_the_asked_size(self):
        wide = self.still("wide.png", "red", "320x120")
        for fit, corner in (("cover", (255, 0, 0)), ("contain", (0, 0, 0))):
            res = self.slideshow([wide], fit=fit, width=160, height=120, seconds=0.2)
            self.assertIn("result", res, res)
            self.assertColor(self.pixels(res["result"]["outputs"]["video"]["path"], 0, (5, 5))[0], corner)

    def test_slideshow_says_why_it_cannot_be_made(self):
        picture = self.still("red.png", "red")
        for res, code in (
                (self.slideshow([picture, os.path.join(self.tmp, "gone.png")]), "video.no-picture"),
                (self.slideshow([picture], {"beats": self.beats_file("empty.json", [])}), "video.bad-beats"),
                (self.slideshow([picture], {"audio": picture}), "video.no-sound"),
                (self.slideshow([picture], {"beats": self.beats_file("far.json", [900.0])}), "video.too-long")):
            self.assertEqual(res["error"]["data"]["code"], code, res)

    def test_loop_blends_the_end_into_the_beginning(self):
        source = self.ramp("loop-source.mp4")
        before = self.loop_levels(source)
        self.assertGreater(before[-1] - before[0], 150)
        video = self.loop(source, overlap=0.4)
        after = self.loop_levels(video["path"])
        self.assertEqual(len(after), 30 - 6)
        # the jump from the last picture back to the first is now about one step of the original
        self.assertLess(abs(after[-1] - after[0]), 20)
        self.assertLess(max(abs(a - b) for a, b in zip(after[-7:], after[-6:])), 40)
        self.assertTrue(video["props"]["has_audio"])
        self.assertAlmostEqual(video["props"]["duration"], 1.6, delta=0.1)

    def test_loop_one_frame_blend_combines_both_ends(self):
        source = os.path.join(self.tmp, "single-frame-blend.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=black:size=64x48:rate=10:duration=1,geq=lum='16+20*N':cb=128:cr=128",
                        "-c:v", "libx264", "-crf", "0", "-pix_fmt", "yuv420p", source],
                       check=True, capture_output=True)
        before = self.loop_levels(source)
        after = self.loop_levels(self.loop(source, overlap=0.1)["path"])
        self.assertEqual(len(after), len(before) - 1)
        self.assertAlmostEqual(after[-1], (before[-1] + before[0]) / 2, delta=3)

    def test_loop_boomerang_plays_back_without_repeating_the_ends(self):
        video = self.loop(self.ramp("boomerang-source.mp4"), style="boomerang")
        after = self.loop_levels(video["path"])
        self.assertEqual(len(after), 30 + 28)
        self.assertAlmostEqual(after[28], after[30], delta=3)
        self.assertAlmostEqual(after[1], after[-1], delta=3)
        self.assertGreater(abs(after[-1] - after[0]), 2)
        self.assertFalse(video["props"]["has_audio"])

    def test_loop_works_on_a_silent_video(self):
        video = self.loop(self.ramp("silent-loop.mp4", sound=False))
        self.assertFalse(video["props"]["has_audio"])
        self.assertEqual(len(self.loop_levels(video["path"])), 30 - 8)

    def test_loop_match_cuts_where_the_movement_comes_back(self):
        # brightness swings every 20 pictures; half way through it has the same level but moves the other way
        swing = os.path.join(self.tmp, "swing.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-y",
                        "-f", "lavfi", "-i", "color=black:size=64x48:rate=15:duration=4,format=gray,"
                        "trim=end_frame=50,geq=lum='128+80*sin(2*PI*N/20)'",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=3.34",
                        "-c:v", "libx264", "-crf", "1", "-pix_fmt", "yuv420p", "-c:a", "aac", swing],
                       check=True, capture_output=True)
        video = self.loop(swing, style="match")
        after = self.loop_levels(video["path"])
        self.assertEqual(len(after), 40)
        self.assertAlmostEqual(after[20], after[0], delta=3)
        self.assertTrue(video["props"]["has_audio"])
        self.assertAlmostEqual(video["props"]["duration"], 40 / 15, delta=0.1)

    def test_loop_match_rejects_a_ramp_that_resets_abruptly(self):
        ramp = os.path.join(self.tmp, "reset.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=black:size=64x48:rate=10:duration=3,geq=lum='16+11*mod(N,20)':cb=128:cr=128",
                        "-c:v", "libx264", "-crf", "0", "-pix_fmt", "yuv420p", ramp], check=True)
        reply = self.invoke("video.timeline.loop@1", "video", ramp, {"style": "match"})
        self.assertEqual(reply["error"]["data"]["code"], "video.no-loop-point")
        self.assertIn("blend", reply["error"]["data"]["fix"])

    def test_loop_match_rejects_small_motion_that_never_returns(self):
        slide = os.path.join(self.tmp, "sliding-marker.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "nullsrc=s=160x90:r=30:d=3,geq=lum='if(between(X,5+N,12+N)*between(Y,38,45),235,16)':cb=128:cr=128",
                        "-c:v", "libx264", "-crf", "0", "-pix_fmt", "yuv420p", slide],
                       check=True, capture_output=True)
        reply = self.invoke("video.timeline.loop@1", "video", slide, {"style": "match"})
        self.assertEqual(reply["error"]["data"]["code"], "video.no-loop-point")

    def test_loop_says_why_a_clip_cannot_loop(self):
        short = self.ramp("short-loop.mp4", seconds=1)
        long = self.ramp("long-loop.mp4", seconds=16, sound=False)
        for path, settings, code in ((short, {"overlap": 0.5}, "video.too-short"),
                                     (long, {"style": "boomerang"}, "video.too-long"),
                                     (short, {"style": "match"}, "video.too-short"),
                                     (self.ramp("one-way.mp4"), {"style": "match"}, "video.no-loop-point"),
                                     (self.audio, {}, "video.no-picture")):
            with self.subTest(code=code):
                error = self.invoke("video.timeline.loop@1", "video", path, settings)["error"]
                self.assertEqual(error["data"]["code"], code)

    def test_video_crossfade_rejects_an_audio_only_clip(self):
        res = self.invoke("video.transition.crossfade@1", "video", self.video,
                          {"extra_videos": self.audio, "duration": 0.5})
        self.assertIn("clip 2", res["error"]["message"])
        self.assertIn("video", res["error"]["data"]["fix"])

    def test_video_crossfade_keeps_the_rear_channel_after_a_silent_clip(self):
        silent = self.color_clip("silent.mp4", "red")
        quad = os.path.join(self.tmp, "crossfade-quad.mkv")
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=blue:s=160x120:r=15:d=2",
                        "-f", "lavfi", "-i", "aevalsrc=0|0|0|0.4*sin(2*PI*900*t):s=44100:d=2:c=quad",
                        "-c:v", "libx264", "-c:a", "flac", quad], check=True, capture_output=True)
        path = self.join(silent, quad)["path"]
        facts = subprocess.run([FFMPEG, "-i", path], capture_output=True, text=True).stderr
        self.assertIn("44100 Hz, quad,", facts)
        rear = subprocess.check_output([FFMPEG, "-v", "error", "-sseof", "-0.3", "-i", path,
                                        "-af", "pan=mono|c0=c3", "-f", "u8", "-"])
        self.assertGreater(max(rear) - min(rear), 30)

    def test_video_crossfade_blends_the_overlap(self):
        red, blue = self.color_clip("red.mp4", "red"), self.color_clip("blue.mp4", "blue")
        video = self.join(red, blue, duration=1)
        self.assertAlmostEqual(video["props"]["duration"], 3, delta=0.05)
        self.assertFalse(video["props"]["has_audio"])
        self.assertColor(self.transition_pixel(video["path"], 0.8), (255, 0, 0))
        self.assertColor(self.transition_pixel(video["path"], 1.5), (128, 0, 128))
        self.assertColor(self.transition_pixel(video["path"], 2.2), (0, 0, 255))

    def test_video_crossfade_joins_every_clip_in_order(self):
        clips = [self.color_clip(f"{c}.mp4", c) for c in ("red", "lime", "blue")]
        video = self.join(*clips, duration=0.4)     # 6 whole frames
        self.assertAlmostEqual(video["props"]["duration"], 5.2, delta=0.05)
        for seconds, color in ((1, (255, 0, 0)), (2.5, (0, 255, 0)), (4, (0, 0, 255))):
            self.assertColor(self.transition_pixel(video["path"], seconds), color)

    def test_video_crossfade_stays_smooth_after_a_mostly_still_recording(self):
        clips = [os.path.join(self.tmp, name) for name in ("screen.mp4", "moving.mp4")]
        kept = ["-vf", "select='lt(n,30)+not(mod(n,20))'", "-fps_mode", "vfr"]      # 60 fps with most frames unwritten
        for clip, look in zip(clips, (kept, [])):
            subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=60:duration=2",
                            *look, "-pix_fmt", "yuv420p", clip], check=True, capture_output=True)
        path = self.join(*clips, duration=0.5)["path"]
        about = subprocess.run([FFMPEG, "-i", path], capture_output=True, text=True).stderr
        self.assertRegex(about, r"\b60 fps")

    def test_video_crossfade_transitions_move_the_way_they_say(self):
        red, blue = self.color_clip("red.mp4", "red"), self.color_clip("blue.mp4", "blue")
        left, right, top, bottom = (10, 60), (150, 60), (80, 10), (80, 110)
        for transition, new, old in (("wipe-left", right, left), ("wipe-right", left, right),
                                     ("wipe-up", bottom, top), ("wipe-down", top, bottom),
                                     ("slide-left", right, left), ("slide-right", left, right),
                                     ("slide-up", bottom, top), ("slide-down", top, bottom)):
            with self.subTest(transition=transition):
                path = self.join(red, blue, transition=transition)["path"]
                arrived, leaving = self.pixels(path, 1.5, new, old)
                self.assertColor(arrived, (0, 0, 255))
                self.assertColor(leaving, (255, 0, 0))

    def test_video_crossfade_through_a_colour(self):
        red, blue = self.color_clip("red.mp4", "red"), self.color_clip("blue.mp4", "blue")
        for transition, color in (("fade-through-black", (0, 0, 0)), ("fade-through-white", (255, 255, 255))):
            with self.subTest(transition=transition):
                self.assertColor(self.transition_pixel(self.join(red, blue, transition=transition)["path"], 1.2), color)

    def test_video_crossfade_dissolves_pixel_by_pixel(self):
        red, blue = self.color_clip("red.mp4", "red"), self.color_clip("blue.mp4", "blue")
        path = self.join(red, blue, transition="dissolve")["path"]
        frame = subprocess.check_output([FFMPEG, "-v", "error", "-ss", "1.5", "-i", path, "-frames:v", "1",
                                         "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        self.assertGreater(max(frame) - min(frame), 30)

    def test_video_crossfade_fits_clips_of_another_size_and_frame_rate(self):
        red = self.color_clip("red.mp4", "red")
        tall = self.color_clip("tall.mp4", "blue", size="90x160", rate=30)
        video = self.join(red, tall)
        self.assertEqual((video["props"]["width"], video["props"]["height"]), (160, 120))
        self.assertAlmostEqual(video["props"]["duration"], 3, delta=0.05)
        self.assertColor(self.transition_pixel(video["path"], 2.5), (0, 0, 255))
        self.assertColor(self.transition_pixel(video["path"], 2.5, x=5), (0, 0, 0))

    def test_video_crossfade_keeps_sound_with_its_own_clip(self):
        silent = self.color_clip("red.mp4", "red")
        loud = self.color_clip("loud.mp4", "blue", tone=440)
        brief = self.color_clip("brief.mp4", "lime", tone=440, tone_seconds=0.5)
        first = self.join(silent, loud)["path"]
        self.assertLess(self.loudness(first, 0, 0.9), 3)
        self.assertGreater(self.loudness(first, 2.1, 2.9), 8)
        last = self.join(loud, silent)["path"]
        self.assertGreater(self.loudness(last, 0.1, 0.9), 8)
        self.assertLess(self.loudness(last, 2.1, 2.9), 3)
        late = self.join(brief, loud)["path"]
        self.assertLess(self.loudness(late, 0.7, 0.95), 3)
        self.assertGreater(self.loudness(late, 2.1, 2.9), 8)

    def test_video_crossfade_needs_clips_long_enough_to_overlap(self):
        long, short = self.color_clip("red.mp4", "red"), self.color_clip("short.mp4", "blue", seconds=0.8)
        for clips, duration in (((long, short), 1), ((short, long), 1), ((long, short, long), 0.5)):
            with self.subTest(clips=clips):
                res = self.invoke("video.transition.crossfade@1", "video", clips[0],
                                  {"extra_videos": ",".join(clips[1:]), "duration": duration})
                self.assertIn("too short", res["error"]["message"])
                self.assertIn("duration", res["error"]["data"]["fix"])

    def test_titles_and_late_subtitle_cues_render_literal_text(self):
        blank = os.path.join(self.tmp, "black.mp4")
        subprocess.run([FFMPEG, "-f", "lavfi", "-i", "color=black:s=160x120:d=2", blank],
                       check=True, capture_output=True)
        text = "It's: 100%"
        subtitles = os.path.join(self.tmp, "late.srt")
        with open(subtitles, "w", encoding="utf-8") as f:
            for i in range(80):
                f.write(f"{i+1}\n00:00:00,000 --> 00:00:00,050\nEarly\n\n")
            f.write(f"81\n00:00:01,000 --> 00:00:01,950\n{text}\n")
        for cap, settings in (("video.composite.text-overlay@1", {"text": text}),
                              ("video.subtitle.burn-in@1", {"subtitles_path": subtitles})):
            with self.subTest(cap=cap):
                res = self.invoke(cap, "video", blank, settings)
                video = res["result"]["outputs"]["video"]["path"]
                pixels = subprocess.check_output([FFMPEG, "-v", "error", "-ss", "1.5", "-i", video,
                                                  "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"])
                self.assertGreater(max(pixels), 200)

    def captions(self, text, ext="srt"):
        """The words burnt into a video for this subtitle file, as [(start, end, words)]."""
        path = os.path.join(self.tmp, f"captions.{ext}")
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        code = ("import json, sys; sys.path.insert(0, sys.argv[1]); import adapter; "
                "print(json.dumps([[s, e, ' '.join(w for w, _, _ in adapter._timed_words(s, e, t))] "
                "for s, e, t in adapter._parse_subtitles(sys.argv[2], keep_tags=True)]))")
        return json.loads(subprocess.check_output([sys.executable, "-X", "utf8", "-c", code, os.path.dirname(ADAPTER), path]))

    def test_captions_start_at_their_times_however_they_are_separated(self):
        first, second = "00:00:01,000 --> 00:00:02,000", "00:00:03,000 --> 00:00:04,000"
        want = [[1.0, 2.0, "Hello"], [3.0, 4.0, "World"]]
        for name, text in (
            ("blank line", f"1\n{first}\nHello\n\n2\n{second}\nWorld\n"),
            ("line of spaces", f"1\r\n{first}\r\nHello\r\n \r\n2\r\n{second}\r\nWorld\r\n"),
            ("nothing between", f"1\n{first}\nHello\n2\n{second}\nWorld\n"),
            ("no numbers", f"{first}\nHello\n{second}\nWorld"),
            ("header right above", f"WEBVTT\n{first}\nHello\n\n{second}\nWorld\n"),
            ("times in a note", f"WEBVTT\n\nNOTE was {first}\nold\n\n{first}\nHello\n\n{second} align:start\nWorld\n"),
            ("multiline note", f"WEBVTT\n\nNOTE\n{first}\nold\n\n{first}\nHello\n\n{second}\nWorld\n"),
        ):
            with self.subTest(name):
                self.assertEqual(self.captions(text), want)
        self.assertEqual(self.captions(f"1\n{first}\n1984\n\n2\n{second}\n2 + 2\n"),
                         [[1.0, 2.0, "1984"], [3.0, 4.0, "2 + 2"]])       # numbers that are the caption stay

        self.assertEqual(self.captions(f"{first}\n2026\n{second}\nWorld"), [[1.0, 2.0, "2026"], [3.0, 4.0, "World"]])

    def test_captions_lose_their_styling_but_not_their_words(self):
        for written, shown in (("{\\an8}Up <i>here</i>", "Up here"), ("I <3 you and 5 > 4", "I <3 you and 5 > 4"),
                               ("<v Bob><b>Hi</b> {all}", "Hi {all}"), ("Now <00:00:01.500><c>then</c>", "Now then")):
            with self.subTest(written):
                self.assertEqual(self.captions(f"1\n00:00:01,000 --> 00:00:02,000\n{written}\n"), [[1.0, 2.0, shown]])

    def test_a_broken_caption_time_is_named(self):
        path = os.path.join(self.tmp, "broken.srt")
        for timing in ("00:00:01,000 -->", "00:00:01,000 --> 00:broken"):
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"1\n{timing}\nHello\n")
            res = self.run_with("video.subtitle.burn-in@1", {"video": self.video, "subtitle": path})
            self.assertIn(f"could not read the caption times '{timing}'", res["error"]["message"])

    def test_ass_captions_can_be_burnt_in(self):
        blank, ass = os.path.join(self.tmp, "night.mp4"), os.path.join(self.tmp, "lines.ass")
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=black:s=160x120:d=3", blank], check=True, capture_output=True)
        with open(ass, "w", encoding="utf-8") as f:
            f.write("[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize\n"
                    "Style: Default,Arial,20\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
                    "Effect, Text\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\an8}Hello, you\n"
                    "Dialogue: 0,0:00:02.40,0:00:02.90,Default,,0,0,0,,{\\p1}m 0 0 l 10 10{\\p0}\n")
        res = self.run_with("video.subtitle.burn-in@1", {"video": blank, "subtitle": ass})
        video = res["result"]["outputs"]["video"]["path"]
        self.assertLess(max(map(max, self.frame(video, 0.4))), 60)
        self.assertGreater(max(map(max, self.frame(video, 1.5))), 200)
        self.assertLess(max(map(max, self.frame(video, 2.6))), 60)       # a drawing is not read out as letters

    def test_frames_of_another_shape_are_not_stretched(self):
        archive = os.path.join(self.tmp, "shapes.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            for name, size in (("1.png", "120x60"), ("2.png", "60x120"), ("3.png", "120x60")):
                path = os.path.join(self.tmp, name)
                subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"color=white:s={size}", "-frames:v", "1", path],
                               check=True, capture_output=True)
                zf.write(path, name)
        video = self.invoke("video.frames.assemble@1", "frames", archive, {"fps": 1})["result"]["outputs"]["video"]
        self.assertEqual((video["props"]["width"], video["props"]["height"], video["props"]["duration"]), (120, 60, 3.0))
        for at, edge in ((0, 255), (1, 0), (2, 255)):       # the tall one stands in the middle, 30 wide
            row = self.frame(video["path"], at)[30 * 120:31 * 120]
            self.assertAlmostEqual(row[10][0], edge, delta=8)
            self.assertAlmostEqual(row[60][0], 255, delta=8)

    def test_text_overlay_refuses_characters_the_font_lacks(self):
        res = self.invoke("video.composite.text-overlay@1", "video", self.video, {"text": "Caf\u00e9\n\u00a35 \U000f0000"})
        self.assertIn("cannot draw these characters: '\\U000f0000'", res["error"]["message"])
        res = self.invoke("video.composite.text-overlay@1", "video", self.video, {"text": "Caf\u00e9\n\u00a35\u200d"})
        self.assertIn("result", res)

    def test_a_long_title_stays_inside_the_video(self):
        long = "The quick brown fox jumps over the lazy dog and runs far away"
        grey = {}
        for name, size, turn in (("wide", "320x180", []), ("tall", "180x320", []),
                                 ("turned", "320x180", ["-display_rotation", "90"]), ("narrow", "360x320", [])):
            flat = os.path.join(self.tmp, f"flat-{name}.mp4")
            grey[name] = os.path.join(self.tmp, f"grey-{name}.mp4")
            filters = ["-vf", "setsar=1/2"] if name == "narrow" else []
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"color=gray:s={size}:d=0.2",
                            *filters, flat], check=True)
            subprocess.run([FFMPEG, "-v", "error", *turn, "-i", flat, "-c", "copy", grey[name]], check=True)

        def drawn(video, **settings):
            """The box around the letters, as (left, top, right, bottom), and the size of the picture."""
            res = self.invoke("video.composite.text-overlay@1", "video", grey[video], {"box_color": "", **settings})
            out = res["result"]["outputs"]["video"]
            w, h = out["props"]["width"], out["props"]["height"]
            pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", out["path"], "-frames:v", "1",
                                              "-f", "rawvideo", "-pix_fmt", "gray", "-"])
            spots = [divmod(i, w) for i, value in enumerate(pixels) if value > 190]
            ys, xs = zip(*spots)
            return (min(xs), min(ys), max(xs), max(ys)), (w, h), len(spots)

        for video in grey:
            for position in ("top", "center", "bottom", "top-left", "bottom-right"):
                with self.subTest(video=video, position=position):
                    (left, top, right, bottom), (w, h), _ = drawn(video, text=long, position=position, font_size=24)
                    self.assertTrue(left >= 8 and right < w - 8, (left, right, w))
                    self.assertTrue(top >= 8 and bottom < h - 8, (top, bottom, h))
        # a word that is wider than the video gets smaller, and a wide margin gives way
        for settings in ({"text": "Extraordinary", "font_size": 120}, {"text": "Hello there", "margin": 200, "position": "top-left"}):
            (left, top, right, bottom), (w, h), _ = drawn("tall", **settings)
            self.assertTrue(left > 0 and right < w - 1 and top > 0 and bottom < h - 1, settings)
        # each kind of line break is one line
        (_, unix, _, floor), _, _ = drawn("wide", text="One line\nTwo\nThree", font_size=40)
        for text in "One line\r\nTwo\r\nThree", "One line\rTwo\rThree":
            (_, top, _, bottom), _, _ = drawn("wide", text=text, font_size=40)
            self.assertEqual((top, bottom), (unix, floor))
        # what fits is not touched, also where joined letters are narrower than single ones
        text = "\u0645\u0631\u062d\u0628\u0627 \u0628\u0627\u0644\u0639\u0627\u0644\u0645 \u0627\u0644\u062c\u0645\u064a\u0644"
        try:
            (_, top, _, bottom), _, _ = drawn("wide", text=text, font_size=28, position="top", margin=0)
            self.assertLess(bottom - top, 34)
        except KeyError:        # the font of this computer has no Arabic
            pass
        (left, top, right, bottom), _, _ = drawn("wide", text="Hi", font_size=40, position="top-left")
        self.assertTrue(16 <= left <= 24 and 28 <= bottom - top <= 32, (left, top, right, bottom))
        res = self.invoke("video.composite.text-overlay@1", "video", grey["wide"], {"text": long * 40})
        self.assertIn("too long to be readable", res["error"]["message"])

    def test_a_shrinking_title_uses_one_horizontal_margin_at_a_corner(self):
        clip = self.make("small-title.mp4", "color=black:s=96x64:d=0.2")
        for position in ("top-left", "bottom-right"):
            for size in (10, 28):
                with self.subTest(position=position, size=size):
                    settings = {"text": "Extraordinary", "font_size": size, "position": position,
                                "margin": 16, "box_color": ""}
                    reply = self.invoke("video.composite.text-overlay@1", "video", clip, settings)
                    out = reply["result"]["outputs"]["video"]["path"]
                    pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", out, "-frames:v", "1",
                                                      "-f", "rawvideo", "-pix_fmt", "gray", "-"])
                    xs = [i % 96 for i, pixel in enumerate(pixels) if pixel > 128]
                    self.assertTrue(xs)
                    if position == "top-left":
                        self.assertGreaterEqual(min(xs), 16)
                    else:
                        self.assertLess(max(xs), 80)

    def test_a_title_fits_when_its_width_and_height_are_the_same(self):
        clip = os.path.join(self.tmp, "eight-pixel-title.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=8x8:d=0.2",
                        clip], check=True)
        result = self.invoke("video.composite.text-overlay@1", "video", clip,
                             {"text": "A", "font_size": 10, "position": "center", "box_color": ""})
        out = result["result"]["outputs"]["video"]
        pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", out["path"], "-frames:v", "1",
                                          "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        self.assertEqual(len(pixels), 8 * 8)
        self.assertGreater(max(pixels), 190)

    def test_a_right_to_left_title_reads_from_the_right(self):
        """Urdu, Arabic and Hebrew start on the right: inside a word, and before an English word."""
        clip = self.make("rtl-title.mp4", "color=gray:s=480x160:d=0.2")
        try:
            adapter._require_font_chars("\u0628\u062a\u062c HELLO", adapter._system_font())
        except (TypeError, ValueError):
            self.skipTest("the font of this computer has no Arabic letters")

        def ink(text):
            """Where the letters are drawn, as (x, y) points, and the width of the picture."""
            res = self.invoke("video.composite.text-overlay@1", "video", clip,
                              {"text": text, "font_size": 48, "position": "center", "box_color": ""})
            out = res["result"]["outputs"]["video"]
            w = out["props"]["width"]
            pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", out["path"], "-frames:v", "1",
                                              "-f", "rawvideo", "-pix_fmt", "gray", "-"])
            return [(i % w, i // w) for i, value in enumerate(pixels) if value > 190]

        def middle(points):
            return sum(x for x, _ in points) / len(points)

        # the dot under ب is the lowest ink and the two dots over ت the highest: read from the right, ب comes first
        points = ink("\u0628\u062a")
        low, high = max(y for _, y in points), min(y for _, y in points)
        below = [p for p in points if p[1] >= low - 3]
        above = [p for p in points if p[1] <= high + 3]
        self.assertGreater(middle(below), middle(above))
        # an Urdu word before an English one: the English word is drawn to its left. The bowl of ج
        # reaches far below the line that the capitals stand on
        points = ink("\u062c HELLO")
        low = max(y for _, y in points)
        below = [p for p in points if p[1] >= low - 3]
        left, right = min(x for x, _ in points), max(x for x, _ in points)
        self.assertGreater(middle(below), (left + right) / 2)

    def test_a_right_to_left_title_keeps_its_colour_and_box(self):
        clip = self.make("rtl-colour.mp4", "color=gray:s=480x160:d=0.2")
        try:
            adapter._require_font_chars("\u062c HELLO", adapter._system_font())
        except (TypeError, ValueError):
            self.skipTest("the font of this computer has no Arabic letters")
        res = self.invoke("video.composite.text-overlay@1", "video", clip,
                          {"text": "\u062c HELLO", "font_size": 48, "position": "center",
                           "color": "#ff0000", "box_color": "#0000ff"})
        out = res["result"]["outputs"]["video"]
        rgb = subprocess.check_output([FFMPEG, "-v", "error", "-i", out["path"], "-frames:v", "1",
                                       "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
        pixels = [tuple(rgb[i:i + 3]) for i in range(0, len(rgb), 3)]
        red = sum(1 for r, g, b in pixels if r > 180 and g < 80 and b < 80)
        blue = sum(1 for r, g, b in pixels if b > 180 and r < 80 and g < 80)
        self.assertGreater(red, 200)
        self.assertGreater(blue, 2000)
        self.assertGreater(blue, red)

    def title_ink(self, size, **settings):
        """The bright points of a title drawn on a grey clip, as (x, y), and the width and height of the picture."""
        clip = self.make(f"grey-{size}.mp4", f"color=gray:s={size}:d=0.2")
        res = self.invoke("video.composite.text-overlay@1", "video", clip, settings)
        out = res["result"]["outputs"]["video"]
        w, h = out["props"]["width"], out["props"]["height"]
        pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", out["path"], "-frames:v", "1",
                                          "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        return [(i % w, i // w) for i, value in enumerate(pixels) if value > 190], (w, h)

    def needs_letters(self, text):
        try:
            adapter._require_font_chars(text, adapter._system_font())
        except (TypeError, ValueError):
            self.skipTest("the font of this computer cannot draw " + text)

    def test_a_hebrew_title_reads_from_the_right(self):
        # the tail of ק reaches below the line that the capitals stand on
        self.needs_letters("\u05e7 HELLO")
        points, _ = self.title_ink("480x160", text="\u05e7 HELLO", font_size=48, position="center", box_color="")
        low = max(y for _, y in points)
        below = [x for x, y in points if y >= low - 3]
        self.assertGreater(sum(below) / len(below), (min(x for x, _ in points) + max(x for x, _ in points)) / 2)

    def test_a_wrapped_right_to_left_line_that_starts_in_english_still_reads_from_the_right(self):
        self.needs_letters("\u062c HELLO")
        first, second = "\u062c" * 5, "HELLO \u062c"
        font, size, margin = adapter._system_font(), 28, 16
        for width in range(120, 640, 2):      # the narrowest picture that breaks the title between these two
            if adapter._fit_title(f"{first} {second}", size, font, (width, 160), margin, True) == (f"{first}\n{second}", size):
                break
        else:
            self.skipTest("the font of this computer does not break this title in two")
        points, _ = self.title_ink(f"{width}x160", text=f"{first} {second}", font_size=size, position="center", box_color="")
        rows = sorted({y for _, y in points})
        gap = max(range(1, len(rows)), key=lambda i: rows[i] - rows[i - 1])
        lower = [p for p in points if p[1] >= rows[gap]]
        low = max(y for _, y in lower)
        bowl = [x for x, y in lower if y >= low - 3]
        # read from the right, HELLO comes first on that line and ج after it, on the left
        self.assertLess(sum(bowl) / len(bowl), (min(x for x, _ in lower) + max(x for x, _ in lower)) / 2)

    def test_a_right_to_left_title_gives_way_to_the_edges_like_any_title(self):
        self.needs_letters("\u062c HELLO")
        # a margin wider than the picture gives way before the title does
        for position in ("top-left", "bottom-right"):
            with self.subTest(position=position):
                points, (w, h) = self.title_ink("180x320", text="\u062c HELLO", font_size=28, margin=200,
                                                position=position, box_color="")
                self.assertTrue(points)
                self.assertTrue(min(x for x, _ in points) > 0 and max(x for x, _ in points) < w - 1)
        # three lines that drawtext would fit stay whole in libass, which spaces lines further apart
        points, (w, h) = self.title_ink("480x160", text="\u062c\n\nHELLO", font_size=48, position="top", margin=16,
                                        box_color="")
        self.assertTrue(any(y > h * 0.6 for _, y in points))
        self.assertLess(max(y for _, y in points), h - 1)

    def test_a_right_to_left_title_has_one_box_of_one_opacity(self):
        self.needs_letters("\u062c HELLO")
        clip = self.make("rtl-box.mp4", "color=gray:s=480x200:d=0.2")
        res = self.invoke("video.composite.text-overlay@1", "video", clip,
                          {"text": "\u062c HELLO\nTwo", "font_size": 40, "position": "center", "box_color": "black@0.5"})
        out = res["result"]["outputs"]["video"]
        pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", out["path"], "-frames:v", "1",
                                          "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        box = [(i % 480, i // 480) for i, value in enumerate(pixels) if 40 <= value <= 90]
        doubled = [i for i, value in enumerate(pixels) if value < 40]
        self.assertGreater(len(box), 2000)
        self.assertEqual(doubled, [])           # two boxes over each other would be darker
        rows = {}
        for x, y in box:
            rows.setdefault(y, []).append(x)
        edges = {(min(xs), max(xs)) for y, xs in rows.items() if len(xs) > 20}
        lefts, rights = {a for a, _ in edges}, {b for _, b in edges}
        self.assertLessEqual(max(lefts) - min(lefts), 2)      # one rectangle, not one per line
        self.assertLessEqual(max(rights) - min(rights), 2)

    def test_a_right_to_left_title_is_drawn_at_the_size_asked(self):
        # an invisible right-to-left mark sends HELLO through libass: it must come out as wide as drawtext draws it
        plain, _ = self.title_ink("480x160", text="HELLO", font_size=48, position="center", box_color="")
        marked, _ = self.title_ink("480x160", text="HELLO\u200f", font_size=48, position="center", box_color="")
        self.assertAlmostEqual(max(x for x, _ in marked) - min(x for x, _ in marked),
                               max(x for x, _ in plain) - min(x for x, _ in plain), delta=3)

    def test_a_right_to_left_title_keeps_its_margin_at_a_corner(self):
        self.needs_letters("\u062c HELLO")
        for position in ("top-left", "bottom-right"):
            with self.subTest(position=position):
                points, (w, h) = self.title_ink("480x160", text="\u062c HELLO", font_size=32, position=position,
                                                margin=24, box_color="")
                if position == "top-left":
                    self.assertAlmostEqual(min(x for x, _ in points), 24, delta=4)
                else:
                    self.assertAlmostEqual(max(x for x, _ in points), w - 25, delta=4)

    def test_a_right_to_left_title_is_drawn_as_written(self):
        # braces and backslashes are letters here, not libass commands
        script = adapter._ass_title("\u062c {\\b1} a\\Nb", "\u062c {\\b1} a\\Nb", 28, adapter._system_font(),
                                    "white", "", "center", 16, (480, 160), True)
        line = next(row for row in script.splitlines() if row.startswith("Dialogue: 1"))
        self.assertIn("\\{\\\u2060b1\\}", line)
        self.assertIn("a\\\u2060Nb", line)

    def test_a_right_to_left_title_gets_smaller_until_its_lines_fit(self):
        # drawtext would fit these three lines; libass spaces them further apart
        script = adapter._ass_title("\u062c\n\nHELLO", "\u062c\n\nHELLO", 48, adapter._system_font(),
                                    "white", "", "top", 16, (480, 160), True)
        points = float(re.search(r"^Style: Title,[^,]*,([\d.]+),", script, re.MULTILINE).group(1))
        self.assertLessEqual(3 * points, 160)

    def test_a_title_colour_is_a_colour_and_nothing_else(self):
        self.assertEqual(adapter._rgba("white"), (255, 255, 255, 255))
        self.assertEqual(adapter._rgba("#ff880080"), (255, 136, 0, 128))
        self.assertEqual(adapter._rgba("DarkSlateGray@0x40"), (47, 79, 79, 64))
        self.assertEqual(adapter._rgba("ff0000"), (255, 0, 0, 255))      # FFmpeg reads bare hex too
        self.assertEqual(adapter._ass_rgba(adapter._rgba("black@0.5")), "&H80000000")
        for bad in ("red:s=1x1", "red'", "white@", "white 50%", "not a colour", ""):
            with self.subTest(colour=bad), self.assertRaises(ValueError):
                adapter._rgba(bad)
        self.needs_letters("\u062c HELLO")
        res = self.invoke("video.composite.text-overlay@1", "video", self.video,
                          {"text": "\u062c HELLO", "color": "not a colour"})
        self.assertIn("error", res)

    def test_a_wrapped_line_keeps_the_direction_of_its_paragraph(self):
        # libass decides the direction again on each line: a line of an Urdu title that
        # begins with an English word would read from the left without the mark
        rtl, ltr = "\u200f", "\u200e"
        urdu = "\u06cc\u06c1 \u0648\u06cc\u0688\u06cc\u0648 CreativeWorkshop \u0633\u06d2"
        wrapped = urdu.replace(" CreativeWorkshop", "\nCreativeWorkshop")
        self.assertEqual(adapter._with_directions(wrapped, urdu), rtl + wrapped.replace("\n", "\n" + rtl))
        # an English paragraph keeps reading from the left, and each paragraph decides for itself
        mixed = "Made with \u0633\u06d2 love\n\u0633\u06d2 HELLO"
        wrapped = mixed.replace("with ", "with\n")
        self.assertEqual(adapter._with_directions(wrapped, mixed),
                         f"{ltr}Made with\n{ltr}\u0633\u06d2 love\n{rtl}\u0633\u06d2 HELLO")

    def test_add_subtitle_track(self):
        srt = os.path.join(self.tmp, "track.srt")
        with open(srt, "w", encoding="utf-8") as f:
            f.write("1\n00:00:00,000 --> 00:00:01,000\nHello\n")
        for fmt, codec in (("mp4", "mov_text"), ("mkv", "subrip")):
            with self.subTest(fmt=fmt):
                res = self.run_with("video.subtitle.add-track@1", {"video": self.video, "subtitle": srt},
                                    {"language": "eng", "format": fmt})
                out = res["result"]["outputs"]["video"]["path"]
                info = subprocess.run([FFMPEG, "-hide_banner", "-i", out], capture_output=True, text=True).stderr
                self.assertRegex(info, rf"\(eng\).*Subtitle: {codec}")

    def test_add_subtitle_track_preserves_mkv_subtitles_and_fonts(self):
        source = os.path.join(self.tmp, "styled.mkv")
        files = os.environ.get("CW_FILES_DIR") or os.path.join(sys.prefix, "files")
        font = os.path.join(files, "Poppins-ExtraBold.ttf")
        subprocess.run([FFMPEG, "-i", self.video, "-i", self.srt, "-map", "0", "-map", "1:s",
                        "-c", "copy", "-c:s", "ass", "-metadata:s:s:0", "language=fra",
                        "-attach", font, "-metadata:s:t:0", "mimetype=application/x-truetype-font", source],
                       check=True, capture_output=True)

        res = self.run_with("video.subtitle.add-track@1", {"video": source, "subtitle": self.srt},
                            {"language": "eng", "format": "mkv"})
        out = res["result"]["outputs"]["video"]["path"]
        info = subprocess.run([FFMPEG, "-hide_banner", "-i", out], capture_output=True, text=True).stderr
        self.assertRegex(info, r"\(eng\).*Subtitle: subrip")
        self.assertRegex(info, r"\(fra\).*Subtitle: ass")
        self.assertIn("Attachment: ttf", info)
        self.assertIn("Poppins-ExtraBold.ttf", info)

    def run_with(self, cap, inputs, settings=None):
        return self.call({"method": "invoke", "params": {
            "capability": cap, "settings": settings or {}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
            "inputs": {port: {"path": path} for port, path in inputs.items()}}})[0]

    def repair(self, first, second, **settings):
        reply = self.run_with("video.timeline.replace-range@1", {"video": first, "replacement": second}, settings)
        self.assertIn("result", reply, reply)
        return reply["result"]["outputs"]["video"]["path"]

    def white_frames(self, path):
        pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-vf", "scale=1:1",
                                          "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        return [i for i, value in enumerate(pixels) if value > 128], len(pixels)

    def presentation_times(self, path):
        result = subprocess.run([FFMPEG, "-nostats", "-i", path, "-map", "0:V:0", "-vf", "showinfo=checksum=0",
                                 "-fps_mode:v", "passthrough", "-f", "null", "-"], check=True, capture_output=True)
        return re.findall(rb"pts_time:(\S+)", result.stderr)

    def test_repair_preserves_fractional_source_cadence(self):
        base = self.make_edit_clip("base", "color=black:s=96x54:r=30000/1001:d=1")
        patch = self.make_edit_clip("patch", "color=white:s=64x64:r=10:d=1")
        output = self.repair(base, patch, start=0.1001, end=0.3003)
        self.assertEqual(self.white_frames(output), (list(range(3, 9)), 30))

    def test_repair_starts_at_first_selected_picture(self):
        base = self.make_edit_clip("base", "color=black:s=96x54:r=5:d=2")
        patch = self.make_edit_clip("patch", "color=white:s=64x64:r=25:d=0.04")
        output = self.repair(base, patch, start=0.01, end=0.5, short="reveal")
        self.assertEqual(self.white_frames(output), ([1], 10))

    def test_repair_exact_boundaries_and_original_audio(self):
        base = self.make_edit_clip("base", "color=black:s=96x54:r=10:d=2", audio="sine=f=440:d=2")
        patch = self.make_edit_clip("patch", "color=white:s=64x64:r=7:d=3", audio="sine=f=880:d=3")
        output = self.repair(base, patch, start=0.4, end=1.2)
        self.assertEqual(self.white_frames(output), (list(range(4, 12)), 20))

        def packets(path):
            return subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-map", "0:a:0",
                                            "-c:a", "copy", "-f", "adts", "-"])
        self.assertTrue(packets(base))
        self.assertEqual(packets(output), packets(base))

    def test_repair_short_take_either_holds_or_reveals_original(self):
        base = self.make_edit_clip("base", "color=black:s=96x54:r=10:d=2")
        patch = self.make_edit_clip("patch", "color=white:s=64x64:r=10:d=0.3", audio="sine=d=1")
        for mode, stop in (("hold", 10), ("reveal", 5)):
            with self.subTest(mode=mode):
                output = self.repair(base, patch, start=0.2, end=1.0, short=mode)
                self.assertEqual(self.white_frames(output), (list(range(2, stop)), 20))
                info = subprocess.run([FFMPEG, "-i", output], capture_output=True)
                self.assertNotIn(b"Audio:", info.stderr)

    def test_repair_contain_pads_instead_of_stretching(self):
        base = self.make_edit_clip("base", "color=red:s=96x54:r=10:d=1")
        patch = self.make_edit_clip("patch", "color=white:s=64x64:r=10:d=2")
        path = self.repair(base, patch, start=0, end=2, fit="contain")
        frame = self.frame(path, 0)
        self.assertEqual(len(frame), 96 * 54)
        self.assertLess(max(frame[0]), 20)
        self.assertGreater(min(frame[48]), 230)
        self.assertEqual(self.white_frames(path)[1], 10)

    def test_repair_rejects_empty_interval_even_if_sound_continues(self):
        base = self.make_edit_clip("short", "color=black:s=64x64:r=10:d=1", audio="sine=d=2")
        for start, end, reason in ((1, 0, "invalid"), (1.2, 1.8, "empty"), (0.01, 0.02, "empty")):
            reply = self.run_with("video.timeline.replace-range@1", {"video": base, "replacement": self.video},
                                  {"start": start, "end": end})
            self.assertEqual(reply["error"]["data"]["code"], f"video.{reason}-range")

    def test_repair_preserves_irregular_frame_timing(self):
        base = os.path.join(self.tmp, "gap.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=black:s=64x64:r=10:d=1",
                        "-vf", "setpts='PTS+if(gte(N,4),3,0)'", "-fps_mode", "vfr", "-c:v", "libx264", base],
                       check=True, capture_output=True)
        patch = self.make_edit_clip("patch", "color=white:s=64x64:r=12:d=1")
        output = self.repair(base, patch, start=0.45, end=0.9)
        self.assertEqual(self.white_frames(output), ([4, 5], 10))
        self.assertEqual(self.presentation_times(output), self.presentation_times(base))

    def test_picture_edits_preserve_submillisecond_spacing(self):
        source = os.path.join(self.tmp, "closely-spaced-frames.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=black:s=64x64:r=30:d=1",
                        "-vf", "settb=1/16000,setpts='if(eq(N,1),8,PTS)'", "-enc_time_base:v", "filter",
                        "-fps_mode:v", "passthrough", "-c:v", "libx264", "-bf", "0", source],
                       check=True, capture_output=True)
        stamps = self.presentation_times(source)
        self.assertEqual(stamps[:2], [b"0", b"0.0005"])
        patch = self.make_edit_clip("bright-patch", "color=white:s=64x64:r=30:d=1")
        repaired = self.repair(source, patch, start=0.0005, end=0.002)
        self.assertEqual(self.presentation_times(repaired), stamps)
        self.assertEqual(self.white_frames(repaired), ([1], len(stamps)))

        reply = self.invoke("video.color.spotlight@1", "video", source, {"start": 0.0005, "end": 0.002, "strength": 1})
        self.assertIn("result", reply, reply)
        spotlight = reply["result"]["outputs"]["video"]["path"]
        self.assertEqual(self.presentation_times(spotlight), stamps)
        center = subprocess.check_output([FFMPEG, "-v", "error", "-i", spotlight, "-vf", "crop=2:2:32:32,scale=1:1",
                                          "-fps_mode:v", "passthrough", "-pix_fmt", "gray", "-f", "rawvideo", "-"])
        self.assertEqual([i for i, value in enumerate(center) if value > 128], [1])

    def frame(self, video, at):
        """One frame as (r, g, b) values."""
        raw = subprocess.check_output([FFMPEG, "-v", "error", "-ss", str(at), "-i", video, "-frames:v", "1",
                                       "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
        return list(zip(raw[0::3], raw[1::3], raw[2::3]))

    def test_the_word_being_said_lights_up(self):
        blank, vtt = os.path.join(self.tmp, "dark.mp4"), os.path.join(self.tmp, "words.vtt")
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=black:s=640x360:d=3", blank], check=True, capture_output=True)
        with open(vtt, "w", encoding="utf-8") as f:
            f.write("WEBVTT\n\n00:00:00.500 --> 00:00:02.500\nRed &amp; <00:00:01.500>{blue}\n")
        res = self.run_with("video.subtitle.burn-in@1", {"video": blank, "subtitle": vtt},
                            {"style": "highlight", "font_size": 60, "highlight_color": "#FF0000"})
        video = res["result"]["outputs"]["video"]["path"]
        self.assertLess(max(max(p) for p in self.frame(video, 0.2)), 40)            # before the words: nothing
        halves = []
        for at in (1.0, 2.0):
            lit = [i % 640 for i, (r, g, b) in enumerate(self.frame(video, at)) if r > 180 and g < 70 and b < 70]
            self.assertTrue(lit)
            halves.append(sum(lit) / len(lit))
        self.assertLess(halves[0], halves[1])                                       # the colour moves along the line
        self.assertLess(max(max(p) for p in self.frame(video, 2.8)), 40)

    def test_no_speech_leaves_the_video_alone(self):
        empty = os.path.join(self.tmp, "empty.vtt")
        with open(empty, "w", encoding="utf-8") as f:
            f.write("WEBVTT\n")
        res = self.run_with("video.subtitle.burn-in@1", {"video": self.video, "subtitle": empty})
        self.assertAlmostEqual(res["result"]["outputs"]["video"]["props"]["duration"], 2, delta=0.1)

    def test_following_needs_to_know_where_the_faces_are(self):
        for given in ({}, {"faces": self.srt}):
            error = self.run_with("video.transform.reframe@1", {"video": self.video, **given}, {"mode": "follow"})
            self.assertEqual(error["error"]["data"]["code"], "video.no-faces-given")

    def test_following_points_the_crop_at_the_face_shot_by_shot(self):
        """Left, then right, then nobody: a white square stands in for the face."""
        clip, faces = os.path.join(self.tmp, "cuts.mp4"), os.path.join(self.tmp, "faces.json")
        shot = "color={}:s=320x180:r=10:d=1,drawbox=x={}:y=80:w=20:h=20:c=white:t=fill"
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", shot.format("red", 40), "-f", "lavfi", "-i",
                        shot.format("blue", 260), "-f", "lavfi", "-i", "color=green:s=320x180:r=10:d=1",
                        "-filter_complex", "concat=n=3", "-pix_fmt", "yuv420p", clip], check=True, capture_output=True)
        with open(faces, "w", encoding="utf-16") as f:      # as PowerShell saves it
            json.dump({"width": 320, "height": 180, "duration": 3.0, "faces": [
                {"boxes": [[n / 10, 40 / 320, 80 / 180, 20 / 320, 20 / 180] for n in range(10)]},
                {"boxes": [[1 + n / 10, 260 / 320, 80 / 180, 20 / 320, 20 / 180] for n in range(10)]}]}, f)
        out = self.run_with("video.transform.reframe@1", {"video": clip, "faces": faces},
                            {"mode": "follow", "width": 180})["result"]["outputs"]["video"]["path"]
        raw = subprocess.run([FFMPEG, "-i", out, "-f", "rawvideo", "-pix_fmt", "gray", "-"], check=True,
                             capture_output=True).stdout
        frame = 180 * 320
        self.assertEqual(len(raw), 30 * frame)
        for n in list(range(20)):                                             # every frame, cuts included
            row = raw[n * frame + 160 * 180:n * frame + 161 * 180]
            lit = [x for x, v in enumerate(row) if v > 200]
            self.assertAlmostEqual((lit[0] + lit[-1]) / 2, 89, delta=4, msg=f"frame {n}")
        self.assertLess(max(raw[25 * frame:26 * frame]), 200)                 # nobody there: whole picture

    def test_a_silent_clip_gets_a_useful_answer(self):
        silent = os.path.join(self.tmp, "silent.mp4")
        subprocess.run([FFMPEG, "-y", "-i", self.video, "-an", "-c", "copy", silent], check=True, capture_output=True)
        error = self.run_with("video.audio.extract@1", {"video": silent})["error"]["data"]
        self.assertEqual(error["code"], "video.no-sound")
        self.assertIn("vertical-reel", error["fix"])

    def test_new_sound_never_changes_the_length_of_the_picture(self):
        res = self.run_with("video.audio.replace@1", {"video": self.video, "audio": self.audio})
        self.assertAlmostEqual(res["result"]["outputs"]["video"]["props"]["duration"], 2, delta=0.1)
        self.assertTrue(res["result"]["outputs"]["video"]["props"]["has_audio"])

    def test_audiogram_has_the_asked_shape_with_and_without_a_cover(self):
        cover = os.path.join(self.tmp, "cover.png")
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "testsrc2=s=300x200", "-frames:v", "1", cover], check=True, capture_output=True)
        for inputs in ({"audio": self.audio}, {"audio": self.audio, "cover": cover}):
            props = self.run_with("video.generate.audiogram@1", inputs, {"aspect": "4:5", "width": 400})["result"]["outputs"]["video"]["props"]
            self.assertEqual((props["width"], props["height"], props["has_audio"]), (400, 500, True))
            self.assertAlmostEqual(props["duration"], 2, delta=0.1)

    def test_a_cover_that_cannot_be_read_is_refused_at_once(self):
        # FFmpeg with -loop 1 retried both of these forever
        cut = cut_off_jpeg(os.path.join(self.tmp, "whole.jpg"), os.path.join(self.tmp, "cut.jpg"))
        junk = os.path.join(self.tmp, "junk.png")
        with open(junk, "w", encoding="utf-8") as f:
            f.write("not a picture")
        for cover in (cut, junk):
            error = self.run_with("video.generate.audiogram@1", {"audio": self.audio, "cover": cover})["error"]["data"]
            self.assertEqual(error["code"], "video.bad-cover")
            self.assertIn("cannot be read", error["message"])

    def test_an_audiogram_is_the_same_file_every_time(self):
        made = []
        for _ in range(2):
            path = self.run_with("video.generate.audiogram@1", {"audio": self.audio})["result"]["outputs"]["video"]["path"]
            with open(path, "rb") as f:
                made.append(f.read())
        self.assertEqual(made[0], made[1])

    def test_social_check_says_what_fails_and_how_to_fix_it(self):
        res = self.run_with("video.analyze.social-ready@1", {"video": self.video})
        with open(res["result"]["outputs"]["report"]["path"], encoding="utf-8") as f:
            report = json.load(f)
        self.assertFalse(report["ready"])
        problems = {p["check"]: p for p in report["platforms"]["youtube-shorts"]["problems"]}
        self.assertIn("reframe", problems["max_aspect"]["fix"])
        self.assertIn("min_seconds", [p["check"] for p in report["platforms"]["instagram-reels"]["problems"]])
        self.assertIn("min_side", [p["check"] for p in report["platforms"]["tiktok"]["problems"]])
        stopped = self.run_with("video.analyze.social-ready@1", {"video": self.video}, {"platform": "tiktok", "on_fail": "stop"})
        self.assertEqual(stopped["error"]["data"]["code"], "video.not-ready")
        good = os.path.join(self.tmp, "good.mp4")
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "testsrc2=s=720x1280:r=30:d=4", "-f", "lavfi", "-i", "sine=d=4:r=48000",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", good],
                       check=True, capture_output=True)
        fine = self.run_with("video.analyze.social-ready@1", {"video": good}, {"on_fail": "stop"})
        self.assertTrue(fine["result"]["outputs"]["report"]["props"]["ready"])

    def test_phone_clips_keep_their_shape_and_colour(self):
        upright, hdr = os.path.join(self.tmp, "upright.mp4"), os.path.join(self.tmp, "hdr.mp4")
        subprocess.run([FFMPEG, "-y", "-display_rotation", "90", "-i", self.video, "-c", "copy", upright], check=True, capture_output=True)
        res = self.run_with("video.subtitle.burn-in@1", {"video": upright}, {"text": "Hi"})
        props = res["result"]["outputs"]["video"]["props"]
        self.assertEqual((props["width"], props["height"]), (120, 160))
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p10le",
                        "-color_trc", "arib-std-b67", "-color_primaries", "bt2020", "-colorspace", "bt2020nc",
                        "-vf", "setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc", hdr],
                       check=True, capture_output=True)
        out = self.run_with("video.transform.reframe@1", {"video": hdr}, {"mode": "blur"})["result"]["outputs"]["video"]["path"]
        facts = subprocess.run([FFMPEG, "-i", out], capture_output=True, text=True).stderr
        self.assertIn("yuv420p", facts)
        self.assertNotIn("arib-std-b67", facts)

    def make(self, name, source, *options):
        path = os.path.join(self.tmp, name)
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", source, *options, path], check=True, capture_output=True)
        return path

    def wide_clip(self, name="wide.mp4", size="180x144", aspect="64/45", box="70:100"):
        """A white square in the middle of a black picture, as a DV or DVD file stores it: squeezed."""
        w, h = box.split(":")
        return self.make(name, f"color=black:s={size}:r=10:d=1.5",
                         "-vf", f"drawbox=x=(iw-{w})/2:y=(ih-{h})/2:w={w}:h={h}:c=white:t=fill,setsar={aspect}",
                         "-pix_fmt", "yuv420p")

    def white_box(self, path, left=0, width=None, at="0.5", *, top=0, height=None):
        """The width and height of the white area in part of one frame. The file must have square pixels."""
        facts = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True, text=True).stderr
        self.assertRegex(facts, r"SAR 1:1\b")
        found = subprocess.run([FFMPEG, "-hide_banner", "-ss", at, "-i", path, "-frames:v", "1", "-vf",
                                f"crop={width or 'iw'}:{height or 'ih'}:{left}:{top},format=gray,bbox=min_val=128", "-f", "null", "-"],
                               capture_output=True, text=True).stderr
        return tuple(int(v) for v in re.search(r" w:(\d+) h:(\d+)", found).groups())

    def assertSquare(self, box):
        self.assertGreater(box[1], 20)
        self.assertLessEqual(abs(box[0] - box[1]), max(2, 0.05 * box[1]))      # each side may round to the next pixel

    def test_joined_clips_keep_the_shape_of_non_square_pixels(self):
        wide = self.wide_clip()
        plain = self.wide_clip("plain.mp4", "256x144", "1", "100:100")
        for cap, settings in (("video.timeline.concat@1", {}), ("video.transition.crossfade@1", {"duration": 0.2})):
            for first, second in ((wide, plain), (plain, wide)):
                with self.subTest(cap=cap, first=os.path.basename(first)):
                    res = self.invoke(cap, "video", first, {**settings, "extra_videos": second})
                    out = res["result"]["outputs"]["video"]
                    self.assertEqual((out["props"]["width"], out["props"]["height"]), (256, 144))
                    self.assertSquare(self.white_box(out["path"]))
                    self.assertSquare(self.white_box(out["path"], at="2.2"))

    def test_stacked_clips_keep_the_shape_of_non_square_pixels(self):
        wide = self.wide_clip()
        plain = self.wide_clip("plain.mp4", "256x144", "1", "100:100")
        for first, second in ((wide, plain), (plain, wide)):
            with self.subTest(first=os.path.basename(first)):
                res = self.invoke("video.composite.stack@1", "video", first, {"second_video": second})
                out = res["result"]["outputs"]["video"]
                self.assertEqual((out["props"]["width"], out["props"]["height"]), (512, 144))
                self.assertSquare(self.white_box(out["path"], 0, 256))
                self.assertSquare(self.white_box(out["path"], 256, 256))

    def test_stack_fits_different_display_aspects_in_the_first_clips_cells(self):
        wide = self.wide_clip()  # 180x144 stored, 256x144 displayed
        plain = self.wide_clip("plain.mp4", "180x144", "1", "100:100")
        for first, second, width in ((wide, plain, 256), (plain, wide, 180)):
            for layout in ("horizontal", "vertical"):
                with self.subTest(first=os.path.basename(first), layout=layout):
                    settings = {"second_video": second, "layout": layout}
                    res = self.invoke("video.composite.stack@1", "video", first, settings)
                    out = res["result"]["outputs"]["video"]
                    dx, dy = (width, 0) if layout == "horizontal" else (0, 144)
                    self.assertEqual((out["props"]["width"], out["props"]["height"]), (width + dx, 144 + dy))
                    self.assertSquare(self.white_box(out["path"], width=width, height=144))
                    box = self.white_box(out["path"], left=dx, top=dy, width=width, height=144)
                    self.assertSquare(box)
                    self.assertAlmostEqual(box[1], 70 if second == wide else 100, delta=2)

    def test_reframed_clips_keep_the_shape_of_non_square_pixels(self):
        wide = self.wide_clip()
        for mode in ("crop", "pad", "blur"):
            with self.subTest(mode=mode):
                res = self.invoke("video.transform.reframe@1", "video", wide, {"mode": mode, "aspect": "16:9", "width": 256})
                self.assertSquare(self.white_box(res["result"]["outputs"]["video"]["path"]))
        faces = os.path.join(self.tmp, "wide-faces.json")
        with open(faces, "w", encoding="utf-8") as f:
            json.dump({"duration": 1.5, "faces": [{"boxes": [[n / 10, 0.4, 0.3, 0.2, 0.3] for n in range(15)]}]}, f)
        out = self.run_with("video.transform.reframe@1", {"video": wide, "faces": faces},
                            {"mode": "follow", "aspect": "1:1", "width": 144})["result"]["outputs"]["video"]["path"]
        self.assertSquare(self.white_box(out))

    def test_resized_and_cropped_clips_show_at_the_size_that_was_asked_for(self):
        plain = self.wide_clip("square-pixels.mp4", size="256x144", aspect="1", box="100:100")
        wide = self.wide_clip()          # the same picture, stored 180 across and shown 256 across
        for clip in (plain, wide):
            for cap, settings, size in (
                    ("video.transform.scale@1", {"width": 128}, (128, 72)),
                    ("video.transform.scale@1", {"width": 0, "height": 72}, (128, 72)),
                    ("video.transform.scale@1", {"width": 0, "factor": 0.5}, (128, 72)),
                    ("video.encode.compress@1", {"max_width": 200}, (200, 112)),
                    ("video.transform.crop@1", {"width": 999, "height": 120}, (256, 120)),
                    ("video.transform.crop@1", {"width": 100, "height": 120, "x": 78, "y": 12}, (100, 120))):
                with self.subTest(clip=os.path.basename(clip), cap=cap, settings=settings):
                    out = self.invoke(cap, "video", clip, settings)["result"]["outputs"]["video"]
                    self.assertEqual((out["props"]["width"], out["props"]["height"]), size)
                    self.assertSquare(self.white_box(out["path"]))
            with self.subTest(clip=os.path.basename(clip), stretched=True):
                out = self.invoke("video.transform.scale@1", "video", clip, {"width": 200, "height": 200})["result"]["outputs"]["video"]
                self.assertEqual((out["props"]["width"], out["props"]["height"]), (200, 200))
                for side, expected in zip(self.white_box(out["path"]), (78, 139)):      # 100 of 256 and 100 of 144
                    self.assertAlmostEqual(side, expected, delta=2)

    def test_an_upright_clip_with_non_square_pixels_is_measured_as_it_is_shown(self):
        turned = os.path.join(self.tmp, "wide-upright.mp4")      # shown 101x180
        subprocess.run([FFMPEG, "-y", "-display_rotation", "90", "-i", self.wide_clip(), "-c", "copy", turned],
                       check=True, capture_output=True)
        for cap, settings, size in (("video.transform.scale@1", {"width": 50}, (50, 90)),
                                    ("video.encode.compress@1", {"max_width": 80}, (80, 142)),
                                    ("video.transform.crop@1", {"width": 90, "height": 90}, (90, 90))):
            with self.subTest(cap=cap):
                out = self.invoke(cap, "video", turned, settings)["result"]["outputs"]["video"]
                self.assertEqual((out["props"]["width"], out["props"]["height"]), size)
                self.assertSquare(self.white_box(out["path"]))

    def test_sizes_follow_the_video_and_not_a_cover_image_that_comes_first(self):
        cover, last, first = (os.path.join(self.tmp, name) for name in ("small.png", "cover-last.mp4", "cover-first.mp4"))
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=red:s=64x64", "-frames:v", "1", cover], check=True, capture_output=True)
        subprocess.run([FFMPEG, "-y", "-i", self.wide_clip("shown.mp4", size="256x144", aspect="1", box="100:100"), "-i", cover, "-map", "0",
                        "-map", "1", "-c", "copy", "-disposition:v:1", "attached_pic", last], check=True, capture_output=True)
        with open(last, "rb") as f:
            data = f.read()
        tracks, tags = data.index(b"trak", data.rindex(b"moov")) - 4, data.rindex(b"udta") - 4
        with open(first, "wb") as f:        # FFmpeg writes the cover last, so move it
            f.write(data[:tracks] + data[tags:] + data[tracks:tags])
        facts = subprocess.run([FFMPEG, "-hide_banner", "-i", first], capture_output=True, text=True).stderr
        self.assertLess(facts.index("64x64"), facts.index("256x144"))
        for cap, settings, size in (("video.encode.compress@1", {"max_width": 128}, (128, 72)),
                                    ("video.transform.scale@1", {"width": 0, "factor": 0.5}, (128, 72)),
                                    ("video.transform.crop@1", {"width": 200, "height": 140}, (200, 140))):
            with self.subTest(cap=cap):
                out = self.invoke(cap, "video", first, settings)["result"]["outputs"]["video"]
                self.assertEqual((out["props"]["width"], out["props"]["height"]), size)
                self.assertSquare(self.white_box(out["path"]))

    def test_compress_explains_a_limit_smaller_than_one_pixel_pair(self):
        error = self.invoke("video.encode.compress@1", "video", self.video, {"max_width": 1})["error"]["data"]
        self.assertEqual(error["code"], "video.width-too-small")
        self.assertIn("max_width", error["fix"])

    def test_compress_adds_no_pixels_to_a_clip_that_is_narrow_enough(self):
        out = self.invoke("video.encode.compress@1", "video", self.wide_clip(), {"max_width": 256})["result"]["outputs"]["video"]
        self.assertEqual((out["props"]["width"], out["props"]["height"]), (180, 144))
        facts = subprocess.run([FFMPEG, "-hide_banner", "-i", out["path"]], capture_output=True, text=True).stderr
        self.assertRegex(facts, r"SAR 64:45\b")

    def white_shape(self, picture):
        """The width and height of the white area in the pixels of a picture, as an image viewer shows it."""
        found = subprocess.run([FFMPEG, "-hide_banner", "-i", picture, "-frames:v", "1", "-vf",
                                "format=gray,bbox=min_val=128", "-f", "null", "-"],
                               capture_output=True, text=True).stderr
        return tuple(int(v) for v in re.search(r" w:(\d+) h:(\d+)", found).groups())

    def test_pictures_taken_from_a_video_keep_the_shape_of_non_square_pixels(self):
        wide = self.wide_clip()
        turned = os.path.join(self.tmp, "upright.mp4")
        subprocess.run([FFMPEG, "-y", "-display_rotation", "90", "-i", wide, "-c", "copy", turned],
                       check=True, capture_output=True)
        for clip, size, small in ((wide, (256, 144), (128, 72)), (turned, (101, 180), (128, 228))):
            for cap, settings, expected in (
                    ("video.frames.thumbnail@1", {}, size),
                    ("video.frames.thumbnail@1", {"time": 0.5, "width": 128}, small),
                    ("video.frames.contact-sheet@1", {"columns": 1, "rows": 1, "tile_width": 128}, small),
                    ("video.format.to-animation@1", {"format": "gif", "width": 128}, small),
                    ("video.format.to-animation@1", {"format": "apng", "width": 128}, small)):
                with self.subTest(clip=os.path.basename(clip), cap=cap, settings=settings):
                    out = self.invoke(cap, "video", clip, settings)["result"]["outputs"]["image"]["path"]
                    self.assertSquare(self.white_shape(out))
                    facts = subprocess.run([FFMPEG, "-hide_banner", "-i", out], capture_output=True, text=True).stderr
                    shown = re.search(r"Video:.*?,\s*(\d+)x(\d+)", facts)
                    self.assertEqual(int(shown[1]), expected[0])
                    self.assertAlmostEqual(int(shown[2]), expected[1], delta=1)

    def test_thumbnail_uses_display_width_for_mp4_webm_and_mkv(self):
        # FFmpeg can report the pixel aspect ratio with or without square brackets.
        for ext, codec in (("mp4", "libx264"), ("webm", "libvpx-vp9"), ("mkv", "ffv1")):
            with self.subTest(ext=ext):
                clip = self.make("squeezed." + ext, "color=black:s=720x576:r=10:d=0.2",
                                 "-vf", "setsar=64/45", "-c:v", codec)
                reply = self.invoke("video.frames.thumbnail@1", "video", clip, {"time": 0})
                props = reply["result"]["outputs"]["image"]["props"]
                self.assertEqual((props["width"], props["height"]), (1024, 576))

    def test_extracted_frames_keep_the_shape_of_non_square_pixels(self):
        out = self.invoke("video.frames.extract@1", "video", self.wide_clip(), {"max_frames": 1})["result"]["outputs"]
        with zipfile.ZipFile(out["archive"]["path"]) as z:
            name = next(n for n in z.namelist() if n.endswith(".png"))
            frame = z.extract(name, self.tmp)
        self.assertSquare(self.white_shape(frame))

    def test_a_logo_keeps_its_shape_on_a_video_with_non_square_pixels(self):
        logo = self.make("logo.png", "color=white:s=64x64", "-frames:v", "1")
        dark = self.wide_clip(box="2:2")
        plain = self.make("dark.mp4", "color=black:s=256x144:r=10:d=1.5", "-pix_fmt", "yuv420p")
        wide_logo = self.wide_clip("logo.mp4")       # a clip in the corner, itself stored squeezed
        corner = {"left": 160, "width": 96, "top": 40, "height": 104}
        for video, overlay in ((dark, logo), (plain, wide_logo), (dark, wide_logo)):
            with self.subTest(video=os.path.basename(video), overlay=os.path.basename(overlay)):
                out = self.invoke("video.composite.overlay@1", "video", video,
                                  {"overlay_path": overlay, "scale": 0.35, "margin": 0})["result"]["outputs"]["video"]
                self.assertEqual((out["props"]["width"], out["props"]["height"]), (256, 144))
                self.assertSquare(self.white_box(out["path"], **corner))

    def test_words_keep_their_shape_on_a_video_with_non_square_pixels(self):
        dark = self.make("dark-wide.mp4", "color=black:s=720x576:r=10:d=1", "-vf", "setsar=64/45", "-pix_fmt", "yuv420p")
        plain = self.make("dark-plain.mp4", "color=black:s=1024x576:r=10:d=1", "-pix_fmt", "yuv420p")
        for cap, settings in (("video.composite.text-overlay@1", {"text": "HELLO", "font_size": 80, "box_color": ""}),
                              ("video.subtitle.burn-in@1", {"text": "HELLO", "font_size": 80})):
            with self.subTest(cap=cap):
                boxes = [self.white_box(self.invoke(cap, "video", clip, settings)["result"]["outputs"]["video"]["path"])
                         for clip in (dark, plain)]
                self.assertGreater(boxes[1][1], 10)
                for squeezed, right in zip(*boxes):
                    self.assertAlmostEqual(squeezed, right, delta=2)

    def test_a_turned_clip_with_non_square_pixels_keeps_its_shape(self):
        stored = self.wide_clip()
        turned = os.path.join(self.tmp, "turned.mp4")
        subprocess.run([FFMPEG, "-y", "-display_rotation", "90", "-i", stored, "-c", "copy", turned],
                       check=True, capture_output=True)
        out = self.invoke("video.timeline.concat@1", "video", turned)["result"]["outputs"]["video"]
        self.assertGreater(out["props"]["height"], out["props"]["width"])
        self.assertSquare(self.white_box(out["path"]))

    def test_a_pixel_shape_that_is_only_rounding_changes_nothing(self):
        clip = self.wide_clip("almost.mp4", "160x120", "1279/1280", "60:60")
        out = self.invoke("video.timeline.concat@1", "video", clip)["result"]["outputs"]["video"]
        self.assertEqual((out["props"]["width"], out["props"]["height"]), (160, 120))

    def pixel(self, path, x, y, decoder=()):
        """One (r, g, b, a) pixel of the first frame."""
        return tuple(subprocess.check_output([FFMPEG, "-v", "error", *decoder, "-i", path, "-vf",
                                              f"format=rgba,crop=1:1:{x}:{y}", "-frames:v", "1", "-f", "rawvideo", "-"]))

    def assertColour(self, pixel, expected):
        self.assertTrue(all(abs(a - b) <= 12 for a, b in zip(pixel, expected)), f"{pixel} is not {expected}")

    def test_hdr_clips_keep_their_colours_in_stills_and_beside_other_clips(self):
        hdr = self.make("hdr-red.mp4", "color=0xD07D4D:s=160x120:r=15:d=1,setparams=color_primaries=bt2020:"
                        "color_trc=arib-std-b67:colorspace=bt2020nc", "-c:v", "libx264", "-pix_fmt", "yuv420p10le")
        plain = self.make("plain.mp4", "color=black:s=160x120:r=15:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p")

        def output(cap, inp, settings=None):
            return next(iter(self.run_with(cap, {"video": inp}, settings)["result"]["outputs"].values()))["path"]

        want = self.pixel(output("video.transform.reframe@1", hdr), 80, 60)
        self.assertGreater(abs(want[1] - self.pixel(hdr, 80, 60)[1]), 40)  # the raw picture is visibly washed out
        for settings in ({"time": 0}, {"time": -1}):
            self.assertColour(self.pixel(output("video.frames.thumbnail@1", hdr, settings), 80, 60), want)
        for fmt in ("gif", "apng"):
            self.assertColour(self.pixel(output("video.format.to-animation@1", hdr, {"format": fmt}), 80, 60), want)
        self.assertColour(self.pixel(output("video.frames.contact-sheet@1", hdr), 80, 60), want)
        with zipfile.ZipFile(output("video.frames.extract@1", hdr)) as archive:
            frame = archive.extract("frame_0001.png", tempfile.mkdtemp(dir=self.tmp))
        self.assertColour(self.pixel(frame, 80, 60), want)
        folder = tempfile.mkdtemp(dir=self.tmp)
        with zipfile.ZipFile(output("video.encode.package-stream@1", hdr)) as archive:
            archive.extractall(folder)
        self.assertColour(self.pixel(os.path.join(folder, "master.m3u8"), 80, 60), want)
        self.assertColour(self.pixel(output("video.timeline.concat@1", hdr, {"extra_videos": plain}), 80, 60), want)
        self.assertColour(self.pixel(output("video.composite.stack@1", plain, {"second_video": hdr}), 240, 60), want)
        overlaid = output("video.composite.overlay@1", plain, {"overlay_path": hdr, "position": "center"})
        self.assertColour(self.pixel(overlaid, 80, 60), want)
        under = output("video.composite.overlay@1", hdr, {"overlay_path": plain, "position": "center"})
        self.assertColour(self.pixel(under, 10, 10), want)

    def test_hdr_clips_that_do_not_name_all_their_colours_look_the_same(self):
        seen = []
        for primaries, matrix in (("bt2020", "bt2020nc"), ("unknown", "bt2020nc"), ("bt2020", "unknown"), ("unknown", "unknown")):
            clip = self.make(f"hdr-{primaries}-{matrix}.mp4", "color=0xD07D4D:s=160x120:r=15:d=1,format=yuv420p10le,setparams="
                             f"color_primaries={primaries}:color_trc=smpte2084:colorspace={matrix}", "-c:v", "libx264")
            still = self.run_with("video.frames.thumbnail@1", {"video": clip}, {"time": 0})
            seen.append(self.pixel(still["result"]["outputs"]["image"]["path"], 80, 60))
            self.assertColour(seen[-1], seen[0])

    def test_transparent_webm_stays_transparent(self):
        plain = self.make("blue.mp4", "color=blue:s=160x120:r=15:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p")
        for codec in ("libvpx", "libvpx-vp9"):
            sticker = self.make(f"{codec}.webm", "color=red@0:s=80x80:r=15:d=1,format=rgba,"
                                "drawbox=20:20:40:40:lime@1:fill:replace=1", "-c:v", codec, "-pix_fmt", "yuva420p",
                                "-auto-alt-ref", "0")
            res = self.run_with("video.composite.overlay@1", {"video": plain},
                                {"overlay_path": sticker, "position": "center", "scale": 0.5})
            video = res["result"]["outputs"]["video"]["path"]
            self.assertColour(self.pixel(video, 44, 24), (0, 0, 255))
            self.assertColour(self.pixel(video, 80, 60), (0, 255, 0))
            for cap, settings, decoder in (("video.format.to-animation@1", {"width": 80}, ()),
                                           ("video.frames.thumbnail@1", {}, ()),
                                           ("video.format.convert@1", {"format": "webm"}, ("-c:v", "libvpx-vp9"))):
                made = next(iter(self.run_with(cap, {"video": sticker}, settings)["result"]["outputs"].values()))["path"]
                self.assertEqual([self.pixel(made, x, x, decoder)[3] for x in (4, 40)], [0, 255], (codec, cap))

    def test_a_longer_overlay_does_not_stretch_the_video(self):
        longer = self.make("longer.mp4", "testsrc2=s=160x120:r=15:d=5", "-c:v", "libx264", "-pix_fmt", "yuv420p")
        res = self.run_with("video.composite.overlay@1", {"video": self.video}, {"overlay_path": longer})
        self.assertAlmostEqual(res["result"]["outputs"]["video"]["props"]["duration"], 2, delta=0.1)

    def test_audio_analysis_and_processing(self):
        loud = self.invoke("audio.analyze.loudness@1", "audio", self.audio)
        self.assertIsInstance(loud["result"]["outputs"]["loudness"]["props"]["integrated_lufs"], float)
        quiet = os.path.join(self.tmp, "quiet.wav")
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "anullsrc", "-t", "1", quiet],
                       check=True, capture_output=True)
        quiet = self.invoke("audio.analyze.loudness@1", "audio", quiet)["result"]["outputs"]["loudness"]["props"]
        self.assertIsNone(quiet["integrated_lufs"])

        sil = self.invoke("audio.analyze.silence@1", "audio", self.audio, {"threshold_db": -40, "min_duration": 0.25})
        with open(sil["result"]["outputs"]["silences"]["path"], encoding="utf-8") as f:
            sdata = json.load(f)
        self.assertGreaterEqual(sdata["count"], 1)

        wf = self.invoke("audio.analyze.waveform@1", "audio", self.audio, {"width": 320, "height": 120, "color": "#7C5CFF"})
        self.assertEqual((wf["result"]["outputs"]["image"]["props"]["width"],
                          wf["result"]["outputs"]["image"]["props"]["height"]), (320, 120))

        mp3 = self.invoke("audio.format.convert@1", "audio", self.audio, {"format": "mp3", "bitrate": "128k"})
        self.assertEqual(mp3["result"]["outputs"]["audio"]["format"], "mp3")

        tone = self.invoke("audio.synthesize.tone@1", "spec", self.spec,
                           {"waveform": "sine", "frequency": 440, "duration": 0.5, "sample_rate": 16000})
        self.assertTrue(os.path.getsize(tone["result"]["outputs"]["audio"]["path"]) > 1000)

    def test_tone_rejects_out_of_range_spec_and_repeats_noise(self):
        spec = os.path.join(self.tmp, "noise.json")
        with open(spec, "w") as f:
            json.dump({"duration": 0.01}, f)
        bad = self.invoke("audio.synthesize.tone@1", "spec", spec)
        self.assertIn("duration", bad["error"]["message"])
        with open(spec, "w") as f:
            json.dump({"waveform": "pink", "duration": 0.1}, f)
        first, second = [self.invoke("audio.synthesize.tone@1", "spec", spec)["result"]["outputs"]["audio"]["path"]
                         for _ in range(2)]
        with open(first, "rb") as a, open(second, "rb") as b:
            self.assertEqual(a.read(), b.read())

    def clipping_report(self, frames, **settings):
        path = os.path.join(self.tmp, "peaks.wav")
        with wave.open(path, "wb") as stream:
            stream.setparams((len(frames[0]), 2, 8000, 0, "NONE", ""))
            samples = array.array("h", (v for frame in frames for v in frame))
            if sys.byteorder == "big":
                samples.byteswap()
            stream.writeframes(samples.tobytes())
        reply = self.invoke("audio.analyze.clipping@1", "audio", path, settings)
        self.assertIn("result", reply, reply)
        output = reply["result"]["outputs"]["report"]
        with open(output["path"], encoding="utf-8") as stream:
            report = json.load(stream)
        self.assertEqual(output["props"]["count"], report["count"])
        return report

    def test_clipping_at_digital_ceiling_handles_both_pcm_rails(self):
        frames = [(32767,)] * 4 + [(32766,)] * 5 + [(-32768,)] * 3
        report = self.clipping_report(frames, threshold_db=0)
        self.assertEqual([(e["start_sample"], e["samples"]) for e in report["events"]], [(0, 4), (9, 3)])
        self.assertEqual(report["channel_stats"][0]["samples"], 7)

    def test_clipping_distinguishes_adjacent_32_bit_codes(self):
        path = os.path.join(self.tmp, "rails.wav")
        with wave.open(path, "wb") as stream:
            stream.setparams((1, 4, 8000, 0, "NONE", ""))
            stream.writeframes(b"".join(v.to_bytes(4, "little", signed=True)
                                      for v in [2147483646] * 4 + [2147483647] * 4))
        reply = self.invoke("audio.analyze.clipping@1", "audio", path, {"threshold_db": 0})
        with open(reply["result"]["outputs"]["report"]["path"], encoding="utf-8") as stream:
            event, = json.load(stream)["events"]
        self.assertEqual((event["start_sample"], event["samples"]), (4, 4))

    def test_clipping_tracks_channels_across_buffers_and_at_eof(self):
        frames = [(0, 0)] * 8191 + [(32767, 0)] * 2 + [(32767, -32768)] * 3
        report = self.clipping_report(frames)
        self.assertEqual(report["count"], 2)
        self.assertFalse(report["truncated"])
        left, right = report["events"]
        self.assertEqual((left["channel"], left["start_sample"], left["samples"]), (1, 8191, 5))
        self.assertEqual((right["channel"], right["start_sample"], right["samples"]), (2, 8193, 3))
        self.assertEqual((left["polarity"], right["polarity"]), ("positive", "negative"))
        self.assertEqual([stats["longest_run"] for stats in report["channel_stats"]], [5, 3])
        self.assertEqual(right["start"], 8193 / 8000)
        self.assertEqual(right["end"], len(frames) / 8000)

    def test_clipping_rejects_short_peaks_and_sign_changes(self):
        frames = [(32767,), (-32768,), (32767,), (0,), (30000,), (30000,)]
        self.assertEqual(self.clipping_report(frames)["events"], [])
        report = self.clipping_report(frames, threshold_db=-1, min_samples=2)
        self.assertEqual(report["count"], 1)
        self.assertEqual(report["events"][0]["start_sample"], 4)

    def test_clipping_bounds_the_report_but_counts_every_run(self):
        report = self.clipping_report([(32767,), (0,)] * 10001, min_samples=1)
        self.assertTrue(report["truncated"])
        self.assertEqual(report["channel_stats"][0],
                         {"channel": 1, "runs": 10001, "samples": 10001, "longest_run": 1})
        self.assertEqual(report["count"], 10001)
        self.assertEqual(len(report["events"]), 10000)

    def test_silence_removal_preserves_short_sounds(self):
        res = self.invoke("audio.edit.remove-silence@1", "audio", self.audio, {"min_duration": 1})
        self.assertAlmostEqual(res["result"]["outputs"]["audio"]["props"]["duration"], 2, delta=0.02)

    def test_waveform_uses_the_colour_asked_for(self):
        def drawn(color):
            out = self.invoke("audio.analyze.waveform@1", "audio", self.audio, {"color": color} if color else {})
            path = out["result"]["outputs"]["image"]["path"]
            pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "rgba", "-"])
            solid = [pixels[i:i + 3] for i in range(0, len(pixels), 4) if pixels[i + 3] == 255]
            return max(set(solid), key=solid.count).hex()
        for color, rgb in (("#ff0000", "ff0000"), ("#f00", "ff0000"), ("0a8", "00aa88"), (None, "7c5cff")):
            with self.subTest(color=color):
                self.assertEqual(drawn(color), rgb)
        for color in ("red", "#ff00", ""):
            with self.subTest(color=color):
                error = self.invoke("audio.analyze.waveform@1", "audio", self.audio, {"color": color})["error"]
                self.assertIn("color must be a hex colour", error["message"])

    def test_text_overlay_knows_short_hex_colours(self):
        def pictures(color, box):
            out = self.invoke("video.composite.text-overlay@1", "video", self.video,
                              {"text": "Hi", "color": color, "box_color": box})
            self.assertIn("result", out, out)
            return subprocess.check_output([FFMPEG, "-v", "error", "-i", out["result"]["outputs"]["video"]["path"],
                                            "-map", "0:v", "-frames:v", "3", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
        self.assertEqual(pictures("#f0a", "#0c4@0.5"), pictures("#ff00aa", "#00cc44@0.5"))
        self.assertNotEqual(pictures("#f0a", ""), pictures("white", ""))

    def test_a_title_colour_setting_takes_a_colour_and_nothing_else(self):
        # FFmpeg reads the title and its colours as one line, so whatever follows a colour would be read as more of it
        def refused(name, bad, text="Hi"):
            res = self.invoke("video.composite.text-overlay@1", "video", self.video, {"text": text, name: bad})
            self.assertIn(f"{name} {bad!r} is not a colour", res.get("error", {}).get("message", ""), res)
        for name in ("color", "box_color"):
            for bad in ("white:text=Other", "white,negate", "white;negate", "white[x]", "red'", "white\\:x",
                        "white\nx", "white@ 0.5", "#f0a@0.5:x", "not a colour"):
                with self.subTest(setting=name, value=bad):
                    refused(name, bad)
            with self.subTest(setting=name, text="right to left"):
                refused(name, "white:text=Other", "\u062c HELLO")      # the check comes before the two ways of drawing

    def test_a_title_colour_is_checked_on_a_computer_without_a_font(self):
        for name in ("color", "box_color"):
            out = tempfile.mkdtemp(dir=self.tmp)
            with self.subTest(setting=name), patch.object(adapter, "_system_font", return_value=None), \
                    patch.object(adapter, "_run") as run:
                with self.assertRaisesRegex(ValueError, f"^{name} 'white:text=Other' is not a colour"):
                    adapter.video_composite_text_overlay(self.video, {"text": "Hi", name: "white:text=Other"}, out)
                run.assert_not_called()

    def test_a_long_colour_setting_is_refused_at_once(self):
        start = time.perf_counter()
        with self.assertRaises(ValueError):
            adapter._colour("white@" + "1" * 50000 + "!", "color")
        self.assertLess(time.perf_counter() - start, 1)

    def test_a_title_takes_every_kind_of_colour_ffmpeg_reads(self):
        for color, box in (("DarkSlateGray", "black@0x80"), ("0xFFD400", "#00000080"), ("ffd400", "white@.25"),
                           ("#F0A", ""), ("   ", "red@1."), ("red@+0.5", "red@1e-1"), ("red@0x8", "black@0x080")):
            with self.subTest(color=color, box_color=box):
                res = self.invoke("video.composite.text-overlay@1", "video", self.video,
                                  {"text": "Hi", "color": color, "box_color": box})
                self.assertIn("result", res, res)

    def test_scopes_luma_keeps_horizontal_position_and_channel_levels(self):
        import color_scopes as scopes
        pixels = bytes([0, 0, 0, 255, 255, 255, 255, 0, 0] * 2)
        red, green, blue, luma, chroma = scopes.distributions(pixels, 3)
        self.assertEqual(luma, {(0, 255): 2, (1, 0): 2, (2, 201): 2})
        self.assertEqual(red[2, 0], 2)
        self.assertEqual(green[2, 255], 2)
        self.assertEqual(blue[2, 255], 2)
        self.assertEqual(chroma[128, 127], 4)
        self.assertEqual(sum(chroma.values()), 6)

    def test_scopes_opposing_chroma_and_neutral_axis(self):
        import color_scopes as scopes
        for level in range(256):
            self.assertEqual(scopes.components(level, level, level), (level, 128, 128))
        self.assertEqual(scopes.components(255, 0, 0)[2], 255)
        self.assertEqual(scopes.components(0, 255, 255)[2], 0)
        self.assertEqual(scopes.components(0, 0, 255)[1], 255)
        self.assertEqual(scopes.components(255, 255, 0)[1], 0)

    def test_scopes_sample_portrait_frame_without_counting_padding(self):
        clip = self.make_edit_clip("levels", "color=black:s=64x128:r=10:d=1,"
                                   "drawbox=color=white:t=fill:enable='gte(t,0.5)'")
        for at, level in [(0, 0), (0.5, 255)]:
            reply = self.invoke("video.analyze.color-scopes@1", "video", clip, {"time": at})
            self.assertIn("result", reply, reply)
            image = reply["result"]["outputs"]["image"]
            self.assertEqual((image["props"]["width"], image["props"]["height"]), (1472, 800))
            pixels = subprocess.check_output([FFMPEG, "-v", "error", "-i", image["path"],
                                              "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
            def sample(x, y):
                return pixels[(1472*y+x)*3]
            self.assertAlmostEqual(sample(256, 200), level, delta=3)
            self.assertGreater(max(sample(518, 92+y) for y in range(256) if abs(y-(255-level)) <= 3), 160)
            self.assertLess(sample(518, 92+level), 60)

    def test_scopes_time_past_picture_reports_a_fix(self):
        reply = self.invoke("video.analyze.color-scopes@1", "video", self.video, {"time": 30})
        self.assertEqual(reply["error"]["data"]["code"], "video.no-frame")

    def test_silence_removal_never_leaves_an_empty_file(self):
        spec = os.path.join(self.tmp, "quiet.json")
        with open(spec, "w", encoding="utf-8") as f:
            json.dump({"waveform": "silence", "duration": 1}, f)
        quiet = self.invoke("audio.synthesize.tone@1", "spec", spec)["result"]["outputs"]["audio"]["path"]
        bad = self.invoke("audio.edit.remove-silence@1", "audio", quiet, {"threshold_db": -45})
        self.assertIn("louder than -45 dB", bad["error"]["message"])

    def test_silence_removal_keeps_a_five_millisecond_tone(self):
        for codec in ("pcm_s16le", "pcm_f32le"):
            with self.subTest(codec=codec):
                source = self.make(f"short-{codec}.wav", "sine=frequency=440:sample_rate=48000:duration=0.005",
                                   "-c:a", codec)
                reply = self.invoke("audio.edit.remove-silence@1", "audio", source)
                audio = reply["result"]["outputs"]["audio"]
                kept, samples = self.stored(audio["path"])
                self.assertEqual(kept, codec)
                self.assertGreater(max(samples), 0.1)
                self.assertLessEqual(len(samples), 240)
                self.assertAlmostEqual(audio["props"]["duration"], len(samples) / 48000, places=6)

    def test_spectrogram_size_includes_legend(self):
        res = self.invoke("audio.analyze.spectrogram@1", "audio", self.audio, {"width": 320, "height": 120})
        props = res["result"]["outputs"]["image"]["props"]
        self.assertEqual((props["width"], props["height"]), (320, 120))

    def test_goes_to_the_right_picture_in_files_without_a_list_of_pictures(self):
        clip = os.path.join(self.tmp, "brighter.mp4")       # every picture is a little brighter than the one before
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=black:size=64x48:rate=10:duration=40,geq=lum='20+N/2':cb=128:cr=128",
                        "-f", "lavfi", "-i", "sine=duration=40:sample_rate=16000", "-c:v", "libx264", "-preset", "ultrafast",
                        "-qp", "4", "-g", "40", "-pix_fmt", "yuv420p", "-c:a", "aac", clip], check=True, capture_output=True)

        def picture_numbers(path):
            grays = subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-an", "-vf", "scale=1:1,format=gray16le",
                                             "-f", "rawvideo", "-"])
            return [(int.from_bytes(grays[n:n + 2], "little") / 65535 * 219 + 16 - 20) * 2 for n in range(0, len(grays), 2)]

        for ext in ("mp4", "ts", "m2ts", "flv", "mkv"):
            path = os.path.join(self.tmp, f"brighter.{ext}")
            if ext != "mp4":
                subprocess.run([FFMPEG, "-y", "-i", clip, "-c", "copy", path], check=True, capture_output=True)
            for at in (0, 1.5, 6, 36.5):
                with self.subTest(ext=ext, at=at):
                    trimmed = self.invoke("video.timeline.trim@1", "video", path, {"start": at, "end": at + 2})
                    numbers = picture_numbers(trimmed["result"]["outputs"]["video"]["path"])
                    self.assertAlmostEqual(len(numbers), 20, delta=1)
                    self.assertAlmostEqual(numbers[0], at * 10, delta=3)
                    still = self.invoke("video.frames.thumbnail@1", "video", path, {"time": at})
                    self.assertAlmostEqual(picture_numbers(still["result"]["outputs"]["image"]["path"])[0], at * 10, delta=3)
                    self.assertIn("result", self.invoke("video.analyze.color-scopes@1", "video", path, {"time": at}))

    def test_trimming_a_recording_far_from_its_start_never_waits_forever(self):
        """With -t after the file, FFmpeg froze in about one of ten tries, and left out the last picture."""
        sound = ("-f", "lavfi", "-i", "sine=duration=40:sample_rate=16000")
        for name, options in (("far.ts", sound), ("far-silent.ts", ())):
            clip = self.make(name, "color=gray:size=64x48:rate=10:duration=40", *options)
            with self.subTest(name), patch.object(adapter, "_run", wraps=adapter._run) as run:
                made = adapter.video_timeline_trim(clip, {"start": 36.5, "end": 38.5}, tempfile.mkdtemp(dir=self.tmp))
                self.assertNotIn("-t", run.call_args.args[0])
                pictures = subprocess.check_output([FFMPEG, "-v", "error", "-i", made["video"]["path"], "-an",
                                                    "-vf", "scale=1:1,format=gray", "-f", "rawvideo", "-"])
                self.assertEqual(len(pictures), 20)
                self.assertAlmostEqual(made["video"]["props"]["duration"], 2, delta=0.1)

    def test_trim_rejects_reversed_times_but_zero_keeps_remainder(self):
        for cap, port, path in (("audio.edit.trim@1", "audio", self.audio), ("video.timeline.trim@1", "video", self.video)):
            bad = self.invoke(cap, port, path, {"start": 1, "end": 0.5})
            self.assertIn("end", bad["error"]["message"])
            good = self.invoke(cap, port, path, {"start": 1, "end": 0})
            self.assertAlmostEqual(good["result"]["outputs"][port]["props"]["duration"], 1, delta=0.1)

    def test_panning_a_mono_recording_keeps_it_as_loud(self):
        for codec in ("pcm_s16le", "pcm_s24le", "pcm_f32le"):
            path = os.path.join(self.tmp, f"pan-{codec}.wav")
            subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "aevalsrc=0.5*sin(2*PI*440*t):s=44100:d=1", "-c:a", codec, path],
                           check=True, capture_output=True)
            for pan, expected in ((0.01, (0.495, 0.5)), (0.5, (0.25, 0.5)), (1, (0, 0.5)), (-1, (0.5, 0))):
                with self.subTest(codec=codec, pan=pan):
                    res = self.invoke("audio.mix.volume@1", "audio", path, {"gain_db": 0, "pan": pan})
                    raw = subprocess.check_output([FFMPEG, "-v", "error", "-i", res["result"]["outputs"]["audio"]["path"],
                                                   "-f", "f32le", "-"])
                    samples = struct.unpack(f"<{len(raw) // 4}f", raw)
                    self.assertEqual(len(samples), 2 * 44100)       # a left and a right channel
                    for side, level in enumerate(expected):
                        self.assertAlmostEqual(max(map(abs, samples[side::2])), level, delta=0.002)

    def test_panning_follows_the_selected_track_layout_and_depth(self):
        path = os.path.join(self.tmp, "two-tracks.mka")
        for first, chosen in ((6, 2), (2, 6), (2, 8)):
            with self.subTest(first=first, chosen=chosen):
                subprocess.run([
                    FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i", "sine=r=44100:f=220:d=0.25",
                    "-f", "lavfi", "-i", "sine=r=48000:f=880:d=0.25", "-map", "0:a", "-map", "1:a",
                    "-c:a:0", "pcm_s16le", "-c:a:1", "pcm_s24le", "-ac:a:0", str(first), "-ac:a:1", str(chosen),
                    "-disposition:a:0", "0", "-disposition:a:1", "default", path], check=True)
                reply = self.invoke("audio.mix.volume@1", "audio", path, {"pan": 0.25, "gain_db": 0})
                info = adapter._probe(reply["result"]["outputs"]["audio"]["path"])
                self.assertEqual((info["channels"], info["sample_rate"], info["wav_codec"]), (chosen, 48000, "pcm_s24le"))

    def test_panning_surround_sound_keeps_every_speaker(self):
        for layout, left, right in (("5.1", (0, 4), (1, 5)), ("5.1(side)", (0, 4), (1, 5)), ("quad", (0, 2), (1, 3)),
                                    ("7.1", (0, 4, 6), (1, 5, 7)), ("3.0", (0,), (1,))):
            count = {"quad": 4, "7.1": 8, "3.0": 3}.get(layout, 6)
            path = os.path.join(self.tmp, "film-sound.wav")
            subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                            f"aevalsrc={'|'.join(['0.8*sin(2*PI*440*t)'] * count)}:s=48000:d=1:c={layout}", path], check=True)
            for pan in (0.25, -1):
                with self.subTest(layout=layout, pan=pan):
                    res = self.invoke("audio.mix.volume@1", "audio", path, {"gain_db": 0, "pan": pan})
                    out = res["result"]["outputs"]["audio"]["path"]
                    self.assertIn(f" Hz, {layout},", subprocess.run([FFMPEG, "-i", out], capture_output=True, text=True).stderr)
                    sound = array.array("f", subprocess.check_output([FFMPEG, "-v", "error", "-i", out, "-f", "f32le", "-"]))
                    for speaker in range(count):
                        gain = 1 - max(0, pan) if speaker in left else 1 + min(0, pan) if speaker in right else 1
                        self.assertAlmostEqual(max(sound[speaker::count]), 0.8 * gain, delta=0.002)

    def test_panning_keeps_both_low_frequency_channels(self):
        # WAV speaker masks cannot describe these layouts. Test the filter directly.
        for layout, channels, second in (("7.2.3", 12, 11), ("22.2", 24, 18)):
            with self.subTest(layout=layout):
                tones = "|".join(["0.5"] * channels)
                raw = subprocess.check_output([
                    FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"aevalsrc={tones}:s=48000:d=0.1:c={layout}",
                    "-af", adapter._pan_surround(layout, 0.5), "-f", "f32le", "-"])
                samples = array.array("f", raw)
                self.assertEqual(len(samples), channels * 4800)
                self.assertEqual((samples[0], samples[1], samples[3], samples[second]), (0.25, 0.5, 0.5, 0.5))

    def test_panning_unnamed_speakers_says_what_to_do(self):
        path = os.path.join(self.tmp, "unnamed.wav")
        with wave.open(path, "wb") as f:
            f.setparams((9, 2, 48000, 0, "NONE", ""))       # FFmpeg knows no usual places for nine speakers
            f.writeframes(bytes(9 * 2 * 4800))
        res = self.invoke("audio.mix.volume@1", "audio", path, {"gain_db": 0, "pan": 0.5})
        self.assertEqual(res["error"]["data"]["code"], "audio.unnamed-speakers")
        self.assertIn("audio.format.channels", res["error"]["data"]["fix"])

    def test_mixing_loud_tracks_does_not_cut_off_the_peaks(self):
        def tone(name, codec, pitch, level, length=2.0):
            path = os.path.join(self.tmp, name)
            subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                            f"aevalsrc={level}*sin(2*PI*{pitch}*t):s=44100:d={length}", "-c:a", codec, path], check=True)
            return path, self.stored(path)[1]

        for codec in ("pcm_s16le", "pcm_s24le", "pcm_f32le"):
            # Loud tracks fit without a flat top, quiet ones are added up as they are, and floats have room for any sum.
            for level, length in ((0.9, 2.0), (0.3, 2.0), (0.3, 0.003)):
                with self.subTest(codec=codec, level=level, length=length):
                    song, one = tone("song.wav", codec, 220, level, length)
                    beat, two = tone("beat.wav", codec, 330, level, length)
                    res = self.invoke("audio.mix.tracks@1", "audio", song, {"extra_audio": beat, "mix_volume": 1})
                    mixed = self.stored(res["result"]["outputs"]["audio"]["path"])[1]
                    self.assertEqual(len(mixed), len(one))
                    if level < 0.5 or codec == "pcm_f32le":
                        self.assertLess(max(abs(m - a - b) for m, a, b in zip(mixed, one, two)), 0.0001)
                        continue
                    flat = longest = 0
                    for value in mixed:
                        flat = flat + 1 if abs(value) > 0.9999 else 0
                        longest = max(longest, flat)
                    self.assertLess(longest, 4)             # cut off, the peaks of these tones are flat for 48 samples
                    self.assertGreater(max(mixed), 0.95)

    def test_mixing_channels_is_as_loud_at_every_bit_depth(self):
        for source, channels in (("stereo", 1), ("5.1", 1), ("5.1", 2), ("mono", 2)):
            peaks = []
            for codec in ("pcm_s16le", "pcm_s24le", "pcm_f32le"):
                path = os.path.join(self.tmp, f"mix-{codec}.wav")
                subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration=1,volume=18dB,aformat=cl={source}",
                                "-c:a", codec, path], check=True, capture_output=True)
                res = self.invoke("audio.format.channels@1", "audio", path, {"channels": channels})
                raw = subprocess.check_output([FFMPEG, "-v", "error", "-i", res["result"]["outputs"]["audio"]["path"],
                                               "-f", "f32le", "-"])
                peaks.append(max(array.array("f", raw)))
            with self.subTest(source=source, channels=channels):
                self.assertLessEqual(max(peaks), 1)
                self.assertAlmostEqual(peaks[0], peaks[1], delta=0.01)
                self.assertAlmostEqual(peaks[0], peaks[2], delta=0.01)

    def test_mono_made_stereo_is_as_loud_on_both_sides_as_it_was(self):
        for codec in ("pcm_s16le", "pcm_s24le", "pcm_f32le"):
            with self.subTest(codec=codec):
                path = os.path.join(self.tmp, f"one-{codec}.wav")
                subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1,volume=12dB",
                                "-ac", "1", "-c:a", codec, path], check=True)
                before = array.array("f", subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-f", "f32le", "-"]))
                res = self.invoke("audio.format.channels@1", "audio", path, {"channels": 2})
                out = res["result"]["outputs"]["audio"]
                after = array.array("f", subprocess.check_output([FFMPEG, "-v", "error", "-i", out["path"], "-f", "f32le", "-"]))
                left, right = after[0::2], after[1::2]
                self.assertEqual(left, right)
                self.assertEqual(len(left), len(before))
                self.assertAlmostEqual(max(left), max(before), delta=max(before) * 0.01)
                # Back to one channel it is the recording that went in.
                back = self.invoke("audio.format.channels@1", "audio", out["path"], {"channels": 1})
                again = array.array("f", subprocess.check_output(
                    [FFMPEG, "-v", "error", "-i", back["result"]["outputs"]["audio"]["path"], "-f", "f32le", "-"]))
                self.assertAlmostEqual(max(again), max(before), delta=max(before) * 0.01)

    def test_tempo_and_pitch_keep_very_short_sounds(self):
        for samples in (44, 441, 882, 2205, 4400):
            path = os.path.join(self.tmp, "click.wav")
            subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                            f"aevalsrc=0.5*cos(2*PI*1000*t):s=44100:d=1,atrim=end_sample={samples}", path], check=True)
            for cap, settings, length in (("audio.edit.tempo@1", {"factor": 0.25}, samples * 4),
                                          ("audio.edit.tempo@1", {"factor": 4}, samples / 4),
                                          ("audio.edit.pitch-shift@1", {"semitones": 12}, samples),
                                          ("audio.edit.pitch-shift@1", {"semitones": -5}, samples)):
                with self.subTest(samples=samples, cap=cap, **settings):
                    out = self.invoke(cap, "audio", path, settings)["result"]["outputs"]["audio"]["path"]
                    sound = array.array("f", subprocess.check_output([FFMPEG, "-v", "error", "-i", out, "-f", "f32le", "-"]))
                    self.assertAlmostEqual(len(sound), length, delta=1)
                    self.assertGreater(max(sound), 0.3)

    def test_tempo_and_pitch_keep_a_late_attack_in_short_sounds(self):
        for rate, samples, late in ((44100, 882, 441), (44100, 882, 0), (44100, 4400, 3000), (16000, 1760, 1200), (48000, 24000, 16000)):
            path = os.path.join(self.tmp, "late.wav")
            with wave.open(path, "wb") as f:
                f.setparams((1, 2, rate, 0, "NONE", ""))
                f.writeframes(array.array("h", [0] * late + [round(16000 * math.cos(2 * math.pi * 1000 * i / rate))
                                                             for i in range(samples - late)]).tobytes())
            for cap, settings, factor in (("audio.edit.tempo@1", {"factor": 4}, 4), ("audio.edit.tempo@1", {"factor": 0.25}, 0.25),
                                          ("audio.edit.pitch-shift@1", {"semitones": 12}, 1), ("audio.edit.pitch-shift@1", {"semitones": -5}, 1)):
                with self.subTest(rate=rate, samples=samples, late=late, **settings):
                    out = self.invoke(cap, "audio", path, settings)["result"]["outputs"]["audio"]["path"]
                    sound = array.array("f", subprocess.check_output([FFMPEG, "-v", "error", "-i", out, "-f", "f32le", "-"]))
                    self.assertAlmostEqual(len(sound), samples / factor, delta=1)
                    self.assertGreater(max(sound), 0.3)
                    start = next(i for i, value in enumerate(sound) if abs(value) > 0.1)
                    self.assertAlmostEqual(start / len(sound), late / samples, delta=0.12)

    def test_tempo_and_pitch_give_the_right_length_up_to_ten_seconds(self):
        for rate, samples in ((16000, 1760), (44100, 9000), (96000, 50000), (8000, 79000)):
            path = os.path.join(self.tmp, "steady-tone.wav")
            subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                            f"aevalsrc=0.5*cos(2*PI*1000*t):s={rate}:d=10,atrim=end_sample={samples}", path], check=True)
            for cap, settings, factor in (("audio.edit.tempo@1", {"factor": 0.25}, 0.25), ("audio.edit.tempo@1", {"factor": 1.5}, 1.5),
                                          ("audio.edit.pitch-shift@1", {"semitones": 12}, 1)):
                with self.subTest(rate=rate, samples=samples, **settings):
                    out = self.invoke(cap, "audio", path, settings)["result"]["outputs"]["audio"]["path"]
                    sound = array.array("f", subprocess.check_output([FFMPEG, "-v", "error", "-i", out, "-f", "f32le", "-"]))
                    self.assertAlmostEqual(len(sound), samples / factor, delta=1)
                    self.assertGreater(max(sound[-len(sound) // 20:]), 0.3)         # the tone plays to the end
                    turns = sum(a < 0 <= b for a, b in zip(sound, sound[1:])) * rate / len(sound)
                    asked = 2000 if "semitones" in settings else 1000
                    self.assertAlmostEqual(turns, asked, delta=0.05 * asked)

    def test_normalize_does_not_amplify_unmeasurably_quiet_noise(self):
        noise = os.path.join(self.tmp, "quiet.wav")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "aevalsrc=sin(2*PI*1000*t)/32768:s=44100:d=0.2", noise], check=True)
        result = self.invoke("audio.master.normalize@1", "audio", noise)
        path = result["result"]["outputs"]["audio"]["path"]
        made = subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-f", "s16le", "-"])
        original = subprocess.check_output([FFMPEG, "-v", "error", "-i", noise, "-f", "s16le", "-"])
        self.assertEqual(len(made), 8820 * 2)
        self.assertTrue(any(original))
        self.assertTrue(made == original, "a signal below the loudness gate must not be raised to peak level")

    def test_short_edits_follow_the_selected_track(self):
        source = os.path.join(self.tmp, "two.mka")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=r=16000:d=0.1",
                        "-f", "lavfi", "-i", "sine=r=48000:d=0.2", "-map", "0:a", "-map", "1:a",
                        "-disposition:a:0", "0", "-disposition:a:1", "default",
                        "-c:a:0", "pcm_s16le", "-c:a:1", "pcm_s24le", source], check=True)
        for cap, params, count in (("audio.edit.tempo", {"factor": 2}, 4800),
                                   ("audio.edit.pitch-shift", {"semitones": 3}, 9600),
                                   ("audio.master.normalize", {}, 9600),
                                   ("audio.restore.declick", {}, 9600),
                                   ("audio.effects.distort", {}, 9600)):
            with self.subTest(capability=cap):
                result = self.invoke(cap + "@1", "audio", source, params)
                output = result["result"]["outputs"]["audio"]["path"]
                self.assertIn(b"pcm_s24le", subprocess.run([FFMPEG, "-i", output], capture_output=True).stderr)
                samples = subprocess.check_output([FFMPEG, "-v", "error", "-i", output, "-ar", "48000", "-f", "s16le", "-"])
                self.assertEqual(len(samples), count * 2)

    def test_normalize_keeps_the_input_sample_rate(self):
        res = self.invoke("audio.master.normalize@1", "audio", self.audio)
        self.assertEqual(res["result"]["outputs"]["audio"]["props"]["sample_rate"], 16000)

    def test_normalize_makes_short_sounds_as_loud_as_long_ones(self):
        for channels in (1, 2):
            for length in (0.01, 0.1, 0.3, 0.39, 0.41, 1):
                with self.subTest(channels=channels, length=length):
                    path = os.path.join(self.tmp, "ding.wav")
                    tone = "|".join(["0.05*sin(2*PI*1000*t)"] * channels)
                    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"aevalsrc={tone}:s=44100:d={length}", path],
                                   check=True)
                    out = self.invoke("audio.master.normalize@1", "audio", path)["result"]["outputs"]["audio"]["path"]
                    sound = array.array("f", subprocess.check_output([FFMPEG, "-v", "error", "-i", out, "-f", "f32le", "-"]))
                    self.assertEqual(len(sound), round(length * 44100) * channels)
                    # A 1 kHz tone in one channel is as many LUFS as its level in dB, and 3 more in two.
                    level = 10 * math.log10(sum(value * value for value in sound) / len(sound))
                    self.assertAlmostEqual(level, -16 if channels == 1 else -19, delta=0.5)

    def test_normalize_does_not_bring_the_start_of_a_short_sound_to_its_end(self):
        for length in (441, 4410, 17639, 17640):
            with self.subTest(length=length):
                path = os.path.join(self.tmp, "click.wav")
                with wave.open(path, "wb") as f:
                    f.setparams((1, 2, 44100, 0, "NONE", ""))
                    f.writeframes(array.array("h", [29000] + [0] * (length - 1)).tobytes())
                out = self.invoke("audio.master.normalize@1", "audio", path)["result"]["outputs"]["audio"]["path"]
                sound = array.array("f", subprocess.check_output([FFMPEG, "-v", "error", "-i", out, "-f", "f32le", "-"]))
                self.assertEqual(len(sound), length)
                self.assertGreater(sound[0], 0.5)
                self.assertEqual(max(map(abs, sound[-32:])), 0)

    def test_normalize_of_a_short_sound_keeps_to_the_peak_limit_and_leaves_silence_alone(self):
        for source, peak in (("0.9*sin(2*PI*1000*t)*exp(-200*t)", 10 ** (-1.5 / 20)), ("0", 0)):
            path = os.path.join(self.tmp, "short.wav")
            subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"aevalsrc={source}:s=44100:d=0.2", path], check=True)
            out = self.invoke("audio.master.normalize@1", "audio", path, {"target_lufs": -5})["result"]["outputs"]["audio"]["path"]
            sound = array.array("f", subprocess.check_output([FFMPEG, "-v", "error", "-i", out, "-f", "f32le", "-"]))
            self.assertEqual(len(sound), 8820)
            self.assertAlmostEqual(max(map(abs, sound)), peak, delta=0.03)

    def test_extra_clips_may_have_commas_in_their_names(self):
        folder = os.path.join(self.tmp, "Rome, Italy")
        os.mkdir(folder)
        for capability, port, setting, source in (
            ("video.timeline.concat@1", "video", "extra_videos", self.video),
            ("video.transition.crossfade@1", "video", "extra_videos", self.video),
            ("audio.edit.concat@1", "audio", "extra_audio", self.audio),
            ("audio.mix.tracks@1", "audio", "extra_audio", self.audio),
        ):
            with self.subTest(capability=capability):
                ext = os.path.splitext(source)[1]
                clips = [shutil.copy(source, os.path.join(folder, name + ext)) for name in ("one", "two, three")]
                self.assertIn("result", self.invoke(capability, port, source, {setting: ", ".join(clips)}))

    def test_layered_audio_offset_delays_all_surround_channels(self):
        bed = os.path.join(self.tmp, "surround-bed.wav")
        layer = os.path.join(self.tmp, "surround-layer.wav")
        for source, path in (
            ("anullsrc=r=48000:cl=5.1:d=1.5", bed),
            ("aevalsrc=0.25*sin(2*PI*440*t)|0|0.25*sin(2*PI*440*t)|0|0|0:s=48000:d=0.25:c=5.1", layer),
        ):
            subprocess.run([FFMPEG, "-f", "lavfi", "-i", source, "-c:a", "pcm_s16le", path],
                           check=True, capture_output=True)
        result = self.invoke("audio.mix.tracks@1", "audio", bed,
                             {"extra_audio": layer, "offset_sec": 0.5, "mix_volume": 1})
        out = result["result"]["outputs"]["audio"]["path"]
        for channel in ("FL", "FC"):
            with self.subTest(channel=channel):
                samples = subprocess.check_output([
                    FFMPEG, "-v", "error", "-i", out, "-af", f"pan=mono|c0={channel}",
                    "-ar", "8000", "-f", "u8", "-",
                ])
                self.assertEqual(set(samples[:3900]), {128})
                self.assertGreater(max(samples[4100:5900]), 150)

    def recording(self, name, source, codec):
        path = os.path.join(self.tmp, name)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"aevalsrc='{source}':s=48000:d=1",
                        "-c:a", codec, path], check=True, capture_output=True)
        return path

    def stored(self, path):
        """How a file stores its samples, and the samples themselves."""
        text = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True, text=True).stderr
        samples = array.array("d", subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-f", "f64le", "-"]))
        return re.search(r"Audio: (\w+)", text).group(1), samples

    def test_echo_keeps_the_expected_gain_on_a_quiet_impulse(self):
        path = self.recording("impulse.wav", "if(eq(n\\,0)\\,0.25\\,0)", "pcm_f32le")
        reply = self.invoke("audio.effects.echo@1", "audio", path, {"delay_ms": 100, "decay": 0.5})
        output = reply["result"]["outputs"]["audio"]["path"]
        _, sound = self.stored(output)
        rate = adapter._probe(output)["sample_rate"]
        self.assertAlmostEqual(sound[0], 0.25 * 0.8 * 0.88, places=6)
        self.assertAlmostEqual(sound[rate // 10], 0.25 * 0.5 * 0.88, places=6)

    def test_echo_reverb_and_chorus_do_not_cut_off_the_peaks_of_loud_music(self):
        chord = "0.33*(sin(2*PI*220*t)+sin(2*PI*277*t)+sin(2*PI*330*t))"
        whisper = self.recording("whisper.wav", f"0.01*{chord}", "pcm_f32le")       # far too quiet to be cut off
        for name, settings in (("echo", {"decay": 0.9, "delay_ms": 100}), ("reverb", {"room": "hall", "wet": 0.8}),
                               ("modulate", {"effect": "chorus"})):
            def heard(path):
                res = self.invoke(f"audio.effects.{name}@1", "audio", path, settings)
                return self.stored(res["result"]["outputs"]["audio"]["path"])[1]

            right = heard(whisper)
            self.assertGreater(100 * max(right), 1)         # whole numbers cannot store the peaks of this one
            for codec, level in (("pcm_s16le", 1), ("pcm_s24le", 1), ("pcm_f32le", 1), ("pcm_f32le", 4), ("pcm_s16le", 0.2)):
                with self.subTest(effect=name, codec=codec, level=level):
                    made = heard(self.recording("song.wav", f"{level}*{chord}", codec))
                    self.assertEqual(len(made), len(right))
                    if codec == "pcm_f32le" or level < 1:
                        self.assertLess(max(abs(a - 100 * level * b) for a, b in zip(made, right)), 0.0002)
                        continue
                    flat = longest = 0
                    for value in made:
                        flat = flat + 1 if abs(value) > 0.9999 else 0
                        longest = max(longest, flat)
                    self.assertLess(longest, 4)
                    self.assertGreater(max(made), 0.95)

    def test_every_audio_edit_keeps_the_stored_precision(self):
        extra = {"audio.edit.concat": {"crossfade": 0.1}, "audio.edit.trim": {"start": 0, "end": 0.5},
                 "audio.format.convert": {"format": "wav"}, "audio.mix.volume": {"pan": 0.2}}
        names = ["audio.edit.concat", "audio.edit.fade", "audio.edit.pitch-shift", "audio.edit.remove-silence",
                 "audio.edit.tempo", "audio.edit.trim", "audio.effects.distort", "audio.effects.echo",
                 "audio.effects.modulate", "audio.effects.reverb", "audio.format.channels", "audio.format.convert",
                 "audio.format.resample", "audio.master.compress", "audio.master.eq", "audio.master.limit",
                 "audio.master.normalize", "audio.mix.tracks", "audio.mix.volume", "audio.restore.declick",
                 "audio.restore.dehum", "audio.restore.denoise"]
        for codec in ("pcm_s16le", "pcm_s24le", "pcm_f32le"):
            source = self.recording(f"stored-{codec}.wav", "0.2*sin(2*PI*440*t)", codec)
            # one adapter for all of them: starting it again for each would take most of the time
            results = self.call(*({"method": "invoke", "params": {
                "capability": f"{name}@1", "settings": extra.get(name, {}), "output_dir": tempfile.mkdtemp(dir=self.tmp),
                "inputs": {"audio": {"path": source, "format": "wav"}}}} for name in names))
            for name, res in zip(names, results, strict=True):
                with self.subTest(utility=name, codec=codec):
                    kept, samples = self.stored(res["result"]["outputs"]["audio"]["path"])
                    self.assertEqual(kept, codec)
                    # detail that 16 bits cannot hold shows that no filter rounded it away on the way
                    self.assertEqual(any((v * 32768) % 1 for v in samples), codec != "pcm_s16le")

    def test_joining_and_mixing_keep_every_digit_of_a_32_bit_integer(self):
        def constant(name, codec, value):
            path = os.path.join(self.tmp, name)
            form = {"pcm_s32le": "i", "pcm_f32le": "f"}[codec]
            subprocess.run([FFMPEG, "-v", "error", "-y", "-f", codec[4:], "-ar", "48000", "-ac", "1", "-i", "-",
                            "-c:a", codec, path], input=array.array(form, [value] * 4800).tobytes(), check=True)
            return path
        exact = 1073741825 / 2 ** 31        # just above a half, which a 32-bit float rounds to a half
        whole, silent = constant("whole.wav", "pcm_s32le", 1073741825), constant("silent.wav", "pcm_s32le", 0)
        loud = constant("over.wav", "pcm_f32le", 1.25)
        for capability, first, settings, expected in (
            ("audio.edit.concat", whole, {"extra_audio": loud}, ("pcm_f64le", exact, 1.25)),
            ("audio.mix.tracks", whole, {"extra_audio": silent}, ("pcm_s32le", exact, exact)),
            ("audio.mix.tracks", silent, {"extra_audio": whole, "mix_volume": 1}, ("pcm_s32le", exact, exact)),
            ("audio.mix.volume", whole, {"gain_db": 0}, ("pcm_s32le", exact, exact)),
        ):
            with self.subTest(capability=capability, first=first):
                res = self.invoke(f"{capability}@1", "audio", first, settings)
                kept, samples = self.stored(res["result"]["outputs"]["audio"]["path"])
                self.assertEqual((kept, samples[0], max(samples)), expected)
        res = self.invoke("audio.mix.duck@1", "audio", whole, {"music_volume": 0},
                          extra_inputs={"music": {"path": silent, "format": "wav"}})
        kept, samples = self.stored(res["result"]["outputs"]["audio"]["path"])
        self.assertEqual((kept, samples[0]), ("pcm_s32le", exact))

    def test_a_trim_changes_no_sample_of_a_24_bit_or_float_recording(self):
        for source, codec in (("0.0001*sin(2*PI*440*t)", "pcm_s24le"), ("0.0001*sin(2*PI*440*t)", "pcm_s32le"),
                              ("2*sin(2*PI*440*t)", "pcm_f32le"), ("2*sin(2*PI*440*t)", "pcm_f64le")):
            with self.subTest(codec=codec):
                path = self.recording(f"exact-{codec}.wav", source, codec)
                res = self.invoke("audio.edit.trim@1", "audio", path, {"start": 0, "end": 0.5})
                kept, samples = self.stored(res["result"]["outputs"]["audio"]["path"])
                self.assertEqual(kept, codec)
                self.assertEqual(samples, self.stored(path)[1][:24000])

    def test_lossless_files_become_a_wav_as_precise_as_they_are(self):
        source = self.recording("precise.wav", "0.0001*sin(2*PI*440*t)", "pcm_s24le")
        for name, codec, expected in (("deep.flac", "flac", "pcm_s24le"), ("deep.m4a", "alac", "pcm_s24le"),
                                      ("small.mp3", "libmp3lame", "pcm_s16le"), ("small.ogg", "libvorbis", "pcm_s16le")):
            with self.subTest(name=name):
                path = os.path.join(self.tmp, name)
                subprocess.run([FFMPEG, "-v", "error", "-y", "-i", source, "-c:a", codec, path], check=True)
                res = self.invoke("audio.format.convert@1", "audio", path, {"format": "wav"})
                self.assertEqual(self.stored(res["result"]["outputs"]["audio"]["path"])[0], expected)

    def test_a_mix_is_as_precise_as_its_most_precise_part(self):
        plain = self.recording("mix-16.wav", "0.2*sin(2*PI*300*t)", "pcm_s16le")
        deep = self.recording("mix-24.wav", "0.2*sin(2*PI*1000*t)", "pcm_s24le")
        for name in ("audio.edit.concat", "audio.mix.tracks"):
            for first, second in ((plain, deep), (deep, plain)):
                with self.subTest(utility=name, first=first):
                    res = self.invoke(f"{name}@1", "audio", first, {"extra_audio": second})
                    self.assertEqual(self.stored(res["result"]["outputs"]["audio"]["path"])[0], "pcm_s24le")
        res = self.call({"method": "invoke", "params": {
            "capability": "audio.mix.duck@1", "settings": {}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
            "inputs": {"audio": {"path": plain, "format": "wav"}, "music": {"path": deep, "format": "wav"}}}})[0]
        self.assertEqual(self.stored(res["result"]["outputs"]["audio"]["path"])[0], "pcm_s24le")

    def test_camera_sound_and_split_parts_keep_their_precision(self):
        source = self.recording("camera.wav", "0.0001*sin(2*PI*440*t)", "pcm_s24le")
        clip = os.path.join(self.tmp, "camera.mov")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=red:size=64x64:rate=10:duration=1",
                        "-i", source, "-c:v", "prores_ks", "-c:a", "pcm_s24le", clip], check=True)
        res = self.invoke("video.audio.extract@1", "video", clip, {"format": "wav"})
        self.assertEqual(self.stored(res["result"]["outputs"]["audio"]["path"])[0], "pcm_s24le")
        res = self.invoke("audio.edit.split@1", "audio", source, {"segment_seconds": 0.5, "format": "wav"})
        parts = tempfile.mkdtemp(dir=self.tmp)
        with zipfile.ZipFile(res["result"]["outputs"]["archive"]["path"]) as zf:
            zf.extractall(parts)
        self.assertEqual(self.stored(os.path.join(parts, "part_0000.wav"))[0], "pcm_s24le")

    def sound(self, name, source, seconds, rate=16000):
        path = os.path.join(self.tmp, name)
        if not os.path.isfile(path):
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"aevalsrc='{source}':s={rate}:d={seconds}",
                            "-c:a", "pcm_s16le", path], check=True, capture_output=True)
        return path

    def duck(self, voice, music, **settings):
        """A 300 Hz voice over 1000 Hz music, so each can be measured on its own in the mix."""
        res = self.call({"method": "invoke", "params": {
            "capability": "audio.mix.duck@1", "settings": settings, "output_dir": tempfile.mkdtemp(dir=self.tmp),
            "inputs": {"audio": {"path": voice, "format": "wav"}, "music": {"path": music, "format": "wav"}}}})[0]
        self.assertNotIn("error", res)
        with wave.open(res["result"]["outputs"]["audio"]["path"]) as f:
            samples = array.array("h", f.readframes(f.getnframes()))
            return [samples[c::f.getnchannels()] for c in range(f.getnchannels())], f.getframerate()

    def level(self, mix, frequency, start, end, channel=0):
        """Decibels of one frequency between two times."""
        samples, rate = mix[0][channel], mix[1]
        part = samples[int(start * rate):int(end * rate)]
        turn = 2j * math.pi * frequency / rate
        found = abs(sum(v * cmath.exp(-turn * n) for n, v in enumerate(part))) * 2 / len(part) / 32768
        return 20 * math.log10(max(found, 1e-6))

    VOICE = "0.3*sin(2*PI*300*t)*between(t,1,2)"
    MUSIC = "0.2*sin(2*PI*1000*t)"          # -14 dB

    def test_duck_needs_sound_in_both_tracks(self):
        silent = os.path.join(self.tmp, "duck-empty.wav")
        with open(silent, "wb") as f:
            f.write(b"")
        for audio, music in ((silent, self.audio), (self.audio, silent)):
            with self.subTest(audio=audio):
                response = self.run_with("audio.mix.duck@1", {"audio": audio, "music": music})
                self.assertIn("both tracks", response["error"]["message"])
                self.assertIn("audio", response["error"]["data"]["fix"])

    def test_duck_keeps_the_rear_music_channel_under_a_mono_voice(self):
        voice = self.sound("duck-voice.wav", self.VOICE, 3)
        quad = os.path.join(self.tmp, "duck-quad.wav")
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i",
                        "aevalsrc=0|0|0|0.2*sin(2*PI*1000*t):s=44100:d=4:c=quad", quad],
                       check=True, capture_output=True)
        mix = self.duck(voice, quad)
        self.assertEqual(len(mix[0]), 4)
        self.assertEqual(mix[1], 44100)
        self.assertAlmostEqual(self.level(mix, 1000, 0.5, 0.9, 3), -14, delta=1)
        self.assertAlmostEqual(self.level(mix, 1000, 1.3, 1.9, 3), -26, delta=1)
        self.assertLess(self.level(mix, 1000, 0.5, 0.9, 0), -70)

    def test_duck_lowers_the_music_by_the_asked_amount_only_under_the_voice(self):
        voice, music = self.sound("duck-voice.wav", self.VOICE, 3), self.sound("duck-music.wav", self.MUSIC, 4)
        for reduction in (6, 12, 24):
            with self.subTest(reduction=reduction):
                mix = self.duck(voice, music, reduction=reduction)
                self.assertAlmostEqual(self.level(mix, 1000, 0.5, 0.9), -14, delta=0.5)
                self.assertAlmostEqual(self.level(mix, 1000, 1.3, 1.9), -14 - reduction, delta=1)
                self.assertAlmostEqual(self.level(mix, 1000, 3.2, 3.8), -14, delta=0.5)
                self.assertAlmostEqual(self.level(mix, 300, 1.3, 1.9), -10.5, delta=0.5)

    def test_duck_works_the_same_for_a_quiet_recording(self):
        voice = self.sound("duck-quiet.wav", f"0.02*{self.VOICE}", 3)
        mix = self.duck(voice, self.sound("duck-music.wav", self.MUSIC, 4))
        self.assertAlmostEqual(self.level(mix, 1000, 1.3, 1.9), -26, delta=1)

    def test_duck_ignores_background_noise_between_words(self):
        voice = self.sound("duck-noisy.wav", f"{self.VOICE}+0.006*sin(2*PI*200*t)", 3)
        mix = self.duck(voice, self.sound("duck-music.wav", self.MUSIC, 4))
        self.assertAlmostEqual(self.level(mix, 1000, 0.5, 0.9), -14, delta=0.5)

    def test_duck_leaves_the_music_alone_when_nobody_speaks(self):
        mix = self.duck(self.sound("duck-silence.wav", "0", 3), self.sound("duck-music.wav", self.MUSIC, 4))
        self.assertAlmostEqual(self.level(mix, 1000, 1.3, 1.9), -14, delta=0.5)

    def test_duck_brings_the_music_back_at_the_asked_pace(self):
        voice, music = self.sound("duck-voice.wav", self.VOICE, 3), self.sound("duck-long.wav", self.MUSIC, 6)
        for seconds in (0.5, 2):
            with self.subTest(fade_back=seconds):
                mix = self.duck(voice, music, fade_back=seconds)
                early, late = 2 + seconds * 0.3, 2 + seconds * 1.3
                self.assertLess(self.level(mix, 1000, early, early + 0.05), -17)
                self.assertGreater(self.level(mix, 1000, late, late + 0.05), -15)

    def test_duck_stays_down_in_a_short_pause_between_sentences(self):
        voice = self.sound("duck-pause.wav", "0.3*sin(2*PI*300*t)*(between(t,0.5,1.5)+between(t,2,3))", 3)
        mix = self.duck(voice, self.sound("duck-music.wav", self.MUSIC, 4))
        self.assertLess(self.level(mix, 1000, 1.9, 2), -22)

    def test_duck_length_and_music_volume(self):
        voice, music = self.sound("duck-voice.wav", self.VOICE, 3), self.sound("duck-music.wav", self.MUSIC, 4)
        short = self.sound("duck-short.wav", self.MUSIC, 0.5)
        for track, length, seconds in ((music, "longest", 4), (music, "voice", 3), (short, "longest", 3), (short, "voice", 3)):
            with self.subTest(length=length, seconds=seconds):
                samples, rate = self.duck(voice, track, length=length, music_volume=0.5)
                self.assertAlmostEqual(len(samples[0]) / rate, seconds, delta=0.01)
                self.assertAlmostEqual(self.level((samples, rate), 1000, 0.1, 0.4), -20, delta=0.5)

    def test_duck_keeps_stereo_music_and_its_sample_rate_under_a_mono_voice(self):
        music = self.sound("duck-stereo.wav", f"{self.MUSIC}|0", 4, rate=44100)
        mix = self.duck(self.sound("duck-voice.wav", self.VOICE, 3), music)
        self.assertEqual((len(mix[0]), mix[1]), (2, 44100))
        self.assertAlmostEqual(self.level(mix, 1000, 0.5, 0.9, channel=0), -14, delta=0.5)
        self.assertLess(self.level(mix, 1000, 0.5, 0.9, channel=1), -60)
        for channel in (0, 1):
            self.assertAlmostEqual(self.level(mix, 300, 1.3, 1.9, channel), -10.5, delta=0.5)

    def test_duck_does_not_clip_loud_tracks(self):
        voice = self.sound("duck-loud-voice.wav", "0.95*sin(2*PI*300*t)", 2)
        music = self.sound("duck-loud-music.wav", "0.95*sin(2*PI*1000*t)", 2)
        samples = self.duck(voice, music, reduction=1)[0][0]
        clipped = sum(abs(a) >= 32767 and a == b == c for a, b, c in zip(samples, samples[1:], samples[2:]))
        self.assertEqual(clipped, 0)

    def video_with_narration(self):
        clip = os.path.join(self.tmp, "voiceover.mp4")
        if not os.path.isfile(clip):
            voice = self.sound("video-narration.wav", self.VOICE, 4)
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=160x120:rate=15:duration=4",
                            "-i", voice, "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-shortest", clip], check=True, capture_output=True)
        return clip

    def video_samples(self, path):
        raw = subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-vn",
                                       "-ac", "1", "-ar", "16000", "-f", "s16le", "-"])
        return [array.array("h", raw)], 16000

    def test_video_mix_in_ducks_music_and_keeps_the_original_picture(self):
        clip = self.video_with_narration()
        music = self.sound("video-music-long.wav", self.MUSIC, 6)
        for reduction in (0, 12):
            with self.subTest(reduction=reduction):
                res = self.run_with("video.audio.mix-in@1", {"video": clip, "audio": music},
                                    {"normalize": False, "mix_volume": 0.5, "reduction": reduction})
                self.assertNotIn("error", res)
                out = res["result"]["outputs"]["video"]
                self.assertAlmostEqual(out["props"]["duration"], 4, delta=0.12)
                self.assertTrue(out["props"]["has_audio"])
                self.assertEqual(self.frame(clip, 1), self.frame(out["path"], 1))
                mix = self.video_samples(out["path"])
                before = self.level(mix, 1000, 0.5, 0.9)
                during = self.level(mix, 1000, 1.3, 1.9)
                after = self.level(mix, 1000, 3.3, 3.8)
                self.assertAlmostEqual(before - during, reduction, delta=1.5)
                self.assertAlmostEqual(before, after, delta=1)
                self.assertGreater(self.level(mix, 300, 1.3, 1.9), -20)

    def test_video_mix_in_can_lower_the_original_under_a_voice_over(self):
        clip = self.video_with_narration()
        track = self.sound("voice-over.wav", self.MUSIC, 4)
        levels = []
        for volume in (1, 0.25):
            res = self.run_with("video.audio.mix-in@1", {"video": clip, "audio": track},
                                {"normalize": False, "original_volume": volume, "reduction": 0})
            mix = self.video_samples(res["result"]["outputs"]["video"]["path"])
            levels.append([self.level(mix, hz, 1.3, 1.9) for hz in (300, 1000)])
        self.assertAlmostEqual(levels[0][0] - levels[1][0], 12, delta=1)
        self.assertAlmostEqual(levels[0][1], levels[1][1], delta=1)

    def test_video_mix_in_keeps_the_original_sound_when_music_ends(self):
        clip = self.video_with_narration()
        music = self.sound("video-music-short.wav", self.MUSIC, 0.6)
        res = self.run_with("video.audio.mix-in@1", {"video": clip, "audio": music})
        self.assertNotIn("error", res)
        out = res["result"]["outputs"]["video"]
        self.assertAlmostEqual(out["props"]["duration"], 4, delta=0.12)
        mix = self.video_samples(out["path"])
        self.assertGreater(self.level(mix, 1000, 0.1, 0.4), -45)
        self.assertLess(self.level(mix, 1000, 1.3, 1.9), -45)
        self.assertGreater(self.level(mix, 300, 1.3, 1.9), -30)

    def picture_hash(self, path):
        return subprocess.check_output([
            FFMPEG, "-v", "error", "-i", path, "-map", "0:v:0", "-c:v", "copy", "-f", "hash", "-",
        ])

    def test_video_mix_in_keeps_the_delay_before_the_first_word(self):
        clip = os.path.join(self.tmp, "delayed.mp4")
        voice = self.sound("late-word.wav", "0.3*sin(2*PI*300*t)", 0.8, rate=48000)
        subprocess.run([FFMPEG, "-v", "error", "-i", self.video, "-itsoffset", "1", "-i", voice,
                        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", clip],
                       check=True, capture_output=True)
        res = self.run_with("video.audio.mix-in@1", {"video": clip, "audio": self.audio},
                            {"normalize": False, "mix_volume": 0})
        mix = self.video_samples(res["result"]["outputs"]["video"]["path"])
        self.assertLess(self.level(mix, 300, 0.2, 0.6), -50)
        self.assertGreater(self.level(mix, 300, 1.2, 1.6), -20)

    def test_video_mix_in_normalizes_only_the_sound_under_the_picture(self):
        clip = os.path.join(self.tmp, "long-soundtrack.mp4")
        # The picture lasts two seconds. A much louder tail must not turn down the audible mix.
        voice = self.sound("loud-tail.wav", "(0.002+0.7*gt(t,2))*sin(2*PI*700*t)", 9, rate=48000)
        subprocess.run([FFMPEG, "-v", "error", "-i", self.video, "-i", voice, "-map", "0:v:0",
                        "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", clip], check=True, capture_output=True)
        res = self.run_with("video.audio.mix-in@1", {"video": clip, "audio": self.audio},
                            {"target_lufs": -19, "mix_volume": 0})
        video = res["result"]["outputs"]["video"]
        self.assertAlmostEqual(video["props"]["duration"], 2, delta=0.1)
        measured = self.invoke("audio.analyze.loudness@1", "audio", video["path"])
        loudness = measured["result"]["outputs"]["loudness"]["props"]
        self.assertAlmostEqual(loudness["integrated_lufs"], -19, delta=1)

    def test_video_mix_in_keeps_the_rear_channel(self):
        clip = os.path.join(self.tmp, "surround.mp4")
        source = "aevalsrc=0|0|0|0|0|0.3*sin(2*PI*480*t):s=48000:d=2:c=5.1"
        subprocess.run([FFMPEG, "-v", "error", "-i", self.video, "-f", "lavfi", "-i", source,
                        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", clip],
                       check=True, capture_output=True)
        res = self.run_with("video.audio.mix-in@1", {"video": clip, "audio": self.audio})
        out = res["result"]["outputs"]["video"]["path"]
        self.assertIn("48000 Hz, 5.1,", subprocess.run([FFMPEG, "-i", out], capture_output=True, text=True).stderr)
        rear = subprocess.check_output([FFMPEG, "-v", "error", "-i", out, "-vn", "-af", "pan=mono|c0=c5",
                                        "-ar", "16000", "-f", "s16le", "-"])
        self.assertGreater(self.level(([array.array("h", rear)], 16000), 480, 0.2, 0.6), -30)

    def test_video_mix_in_copies_webm_and_prores_pictures(self):
        for fmt, video, audio in (("webm", "libvpx-vp9", "libopus"), ("mov", "prores_ks", "pcm_s16le")):
            with self.subTest(fmt=fmt):
                clip = os.path.join(self.tmp, "mix-source." + fmt)
                subprocess.run([FFMPEG, "-v", "error", "-i", self.video, "-c:v", video, "-c:a", audio, clip],
                               check=True, capture_output=True)
                inputs = {"video": clip, "audio": self.audio}
                res = self.run_with("video.audio.mix-in@1", inputs)
                output = res["result"]["outputs"]["video"]
                self.assertEqual(output["format"], fmt)
                self.assertEqual(self.picture_hash(output["path"]), self.picture_hash(clip))
                again = self.run_with("video.audio.mix-in@1", inputs)["result"]["outputs"]["video"]
                self.assertTrue(filecmp.cmp(output["path"], again["path"], shallow=False))

    def test_video_mix_in_needs_a_picture(self):
        res = self.run_with("video.audio.mix-in@1", {"video": self.audio, "audio": self.audio})
        self.assertEqual(res["error"]["data"]["code"], "video.no-picture")

    def test_video_mix_in_does_not_treat_album_art_as_a_video(self):
        cover = os.path.join(self.tmp, "album.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-i", self.audio, "-i", self.video, "-map", "0:a", "-map", "1:v",
                        "-c:a", "aac", "-c:v", "png", "-frames:v", "1", "-disposition:v:0", "attached_pic", cover],
                       check=True, capture_output=True)
        res = self.run_with("video.audio.mix-in@1", {"video": cover, "audio": self.audio})
        self.assertEqual(res["error"]["data"]["code"], "video.no-picture")

    def test_video_mix_in_requires_an_original_soundtrack(self):
        silent = os.path.join(self.tmp, "no-sound-for-mix.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-i", self.video, "-c:v", "copy", "-an", silent],
                       check=True, capture_output=True)
        res = self.run_with("video.audio.mix-in@1", {"video": silent, "audio": self.audio})
        self.assertEqual(res["error"]["data"]["code"], "video.no-sound")
        self.assertIn("video.audio.replace", res["error"]["data"]["fix"])
        res = self.run_with("video.audio.mix-in@1", {"video": self.video, "audio": silent})
        self.assertEqual(res["error"]["data"]["code"], "audio.no-sound")

    def test_ogg_from_low_sample_rate_audio(self):
        for cap, port, path in (("audio.format.convert@1", "audio", self.audio),
                                ("video.audio.extract@1", "video", self.video)):
            res = self.invoke(cap, port, path, {"format": "ogg"})
            props = res["result"]["outputs"]["audio"]["props"]
            self.assertEqual(props["sample_rate"], 16000)
            self.assertAlmostEqual(props["duration"], 2, delta=0.1)

    def test_ogg_from_high_sample_rate_audio(self):
        for rate in (48000, 50000, 50001, 88200, 96000, 192000):
            sound, film = os.path.join(self.tmp, "studio.wav"), os.path.join(self.tmp, "studio.mov")
            subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=440:r={rate}:d=1", "-f", "lavfi", "-i",
                            "color=s=64x64:d=1", "-map", "0", sound, "-map", "0", "-map", "1", "-c:a", "pcm_s16le", film], check=True)
            for cap, port, path in (("audio.format.convert@1", "audio", sound), ("video.audio.extract@1", "video", film)):
                with self.subTest(rate=rate, cap=cap):
                    res = self.invoke(cap, port, path, {"format": "ogg"})
                    self.assertIn("result", res, res)
                    props = res["result"]["outputs"]["audio"]["props"]
                    self.assertEqual(props["sample_rate"], rate if rate <= 50000 else 48000)
                    self.assertAlmostEqual(props["duration"], 1, delta=0.05)

    def test_ogg_uses_the_rate_of_the_selected_track(self):
        film = os.path.join(self.tmp, "two-tracks.mkv")
        for first, selected, expected in ((44100, 96000, 48000), (96000, 44100, 44100)):
            with self.subTest(selected=selected):
                subprocess.run([
                    FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=s=64x64:d=1",
                    "-f", "lavfi", "-i", f"sine=440:r={first}:d=1", "-f", "lavfi", "-i", f"sine=880:r={selected}:d=1",
                    "-map", "0:v", "-map", "1:a", "-map", "2:a", "-disposition:a:0", "0",
                    "-disposition:a:1", "default", "-c:a", "pcm_s16le", film], check=True)
                res = self.invoke("video.audio.extract@1", "video", film, {"format": "ogg"})
                self.assertIn("result", res, res)
                audio = res["result"]["outputs"]["audio"]
                self.assertEqual(audio["props"]["sample_rate"], expected)
                samples = self.video_samples(audio["path"])
                self.assertGreater(self.level(samples, 880, 0.1, 0.8), self.level(samples, 440, 0.1, 0.8) + 20)

    def test_denoise_keeps_the_sound_in_time(self):
        for rate in (8000, 44100, 48000):
            with self.subTest(rate=rate):
                beep = os.path.join(self.tmp, "beep.wav")
                subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                                f"sine=500:r={rate}:d=0.5,volume=6,adelay=500,apad=whole_dur=1.5", "-c:a", "pcm_s16le", beep],
                               check=True)
                out = self.invoke("audio.restore.denoise@1", "audio", beep)["result"]["outputs"]["audio"]["path"]
                with wave.open(out) as f:
                    self.assertEqual(f.getnframes(), rate * 3 // 2)
                    sound = array.array("h", f.readframes(f.getnframes()))
                start = next(i for i, value in enumerate(sound) if abs(value) > 1600)
                self.assertAlmostEqual(start / rate, 0.5, delta=0.002)

    def test_opus_from_mono_audio_at_a_high_bitrate(self):
        mono = os.path.join(self.tmp, "mono.wav")
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=duration=1", "-ac", "1", mono],
                       check=True, capture_output=True)
        res = self.invoke("audio.format.convert@1", "audio", mono, {"format": "opus", "bitrate": "320k"})
        self.assertAlmostEqual(res["result"]["outputs"]["audio"]["props"]["duration"], 1, delta=0.1)

    def test_opus_and_webm_keep_every_film_surround_channel(self):
        for layout, count, kept in (("5.1(side)", 6, "5.1"), ("quad(side)", 4, "quad"), ("stereo", 2, "stereo")):
            film = os.path.join(self.tmp, "film.mkv")
            only_last = "|".join(["0"] * (count - 1) + ["0.4*sin(2*PI*500*t)"])
            subprocess.run([FFMPEG, "-v", "error", "-y", "-i", self.video, "-f", "lavfi", "-i",
                            f"aevalsrc={only_last}:s=48000:d=1:c={layout}", "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                            "-c:a", "ac3", "-b:a", "448k", "-shortest", film], check=True)
            facts = subprocess.run([FFMPEG, "-i", film], capture_output=True, text=True).stderr
            self.assertIn(f"48000 Hz, {layout},", facts)
            for cap, port, fmt in (("audio.format.convert@1", "audio", "opus"), ("video.format.convert@1", "video", "webm")):
                with self.subTest(layout=layout, fmt=fmt):
                    out = self.invoke(cap, port, film, {"format": fmt})["result"]["outputs"][port]["path"]
                    facts = subprocess.run([FFMPEG, "-i", out], capture_output=True, text=True).stderr
                    self.assertIn(f"48000 Hz, {kept},", facts)
                    last = subprocess.check_output([FFMPEG, "-v", "error", "-i", out, "-vn", "-af", f"pan=mono|c0=c{count - 1}",
                                                    "-f", "u8", "-"])
                    self.assertGreater(max(last) - min(last), 60)

    def test_tone_spec_with_a_byte_order_mark_is_read(self):
        spec = os.path.join(self.tmp, "marked.json")
        with open(spec, "w", encoding="utf-8-sig") as f:
            json.dump({"duration": 0.5}, f)
        audio = self.invoke("audio.synthesize.tone@1", "spec", spec)["result"]["outputs"]["audio"]
        self.assertAlmostEqual(audio["props"]["duration"], 0.5, delta=0.05)

    def test_json_saved_by_windows_programs_is_read(self):
        def spec(path):
            return self.invoke("audio.synthesize.tone@1", "spec", path)["result"]["outputs"]["audio"]["props"]

        path = os.path.join(self.tmp, "saved.json")
        for read, data in (
                (spec, {"duration": 0.5}),
                (slideshow.read_beats, {"beats_sec": [0.5, 1]}),
                (animatic.read_shots, [{"seconds": 3, "dialogue": "Caf\u00e9"}]),
                (adapter._area_tracks, {"areas": [{"boxes": [[0, 0.1, 0.2, 0.3, 0.4]]}]}),
                (lambda path: adapter._transcript_words(path, 1), {"segments": [{"words": [{"text": "Caf\u00e9", "start": 0, "end": 1}]}]}),
                (sound_mix.read_blueprint, {"kind": "sound-blueprint", "loudness": {"lufs": -14}, "spectrum": {"low_db": -20}})):
            found = []
            for encoding in ("utf-8", "utf-8-sig", "utf-16"):
                with open(path, "w", encoding=encoding) as f:
                    json.dump(data, f, ensure_ascii=False)
                found.append(read(path))
            self.assertEqual(found, found[:1] * 3)

    def test_limit_keeps_the_sound_in_time(self):
        beep = os.path.join(self.tmp, "peak.wav")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "sine=500:r=48000:d=0.5,volume=8,adelay=500,apad=whole_dur=1.5", "-c:a", "pcm_s16le", beep], check=True)
        out = self.invoke("audio.master.limit@1", "audio", beep, {"ceiling_db": -6})["result"]["outputs"]["audio"]["path"]
        with wave.open(out) as f:
            self.assertEqual(f.getnframes(), 72000)
            sound = array.array("h", f.readframes(f.getnframes()))
        start = next(i for i, value in enumerate(sound) if abs(value) > 1600)
        self.assertAlmostEqual(start / 48000, 0.5, delta=0.001)
        self.assertLessEqual(max(map(abs, sound)), 16500)  # -6 dB

    def test_a_thumbnail_can_be_taken_while_the_last_picture_is_on_screen(self):
        def level(reply):
            still = subprocess.check_output([FFMPEG, "-v", "error", "-i", reply["result"]["outputs"]["image"]["path"],
                                             "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "gray", "-"])
            return round(still[0], -1)

        # Four pictures, each brighter than the one before. Every one is shown for a second, or for a thirtieth.
        for rate, name, times in ((1, "slides.mp4", (3, 3.5, 3.99)), (1, "slides.mkv", (3.5,)), (1, "slides.ts", (3.5,)),
                                  (30, "quick.mp4", (0.11, 0.125)), (0.2, "slow.mp4", (15.5, 19.9))):
            clip = os.path.join(self.tmp, name)
            subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                            f"nullsrc=s=64x64:r={rate}:d={4 / rate},geq=lum='50*(N+1)':cb=128:cr=128",
                            "-pix_fmt", "yuv420p", clip], check=True)
            for at in times:
                with self.subTest(name=name, at=at):
                    self.assertAlmostEqual(level(self.invoke("video.frames.thumbnail@1", "video", clip, {"time": at})), 200, delta=10)
            small = self.invoke("video.frames.thumbnail@1", "video", clip, {"time": times[-1], "width": 32})
            self.assertEqual(small["result"]["outputs"]["image"]["props"]["width"], 32)
            for late in (4 / rate, 4 / rate + 1):
                with self.subTest(name=name, late=late):
                    self.assertIn("no frame at", self.invoke("video.frames.thumbnail@1", "video", clip, {"time": late})["error"]["message"])

    def test_times_past_the_end_are_rejected(self):
        for cap, port, path, settings in (
                ("audio.edit.trim@1", "audio", self.audio, {"start": 5, "end": 0}),
                ("video.timeline.trim@1", "video", self.video, {"start": 5, "end": 0}),
                ("video.frames.thumbnail@1", "video", self.video, {"time": 5})):
            with self.subTest(cap=cap):
                res = self.invoke(cap, port, path, settings)
                self.assertRegex(res["error"]["message"], r"ValueError: .*2\.0")

    def test_recordings_without_a_stored_duration(self):
        clip = os.path.join(self.tmp, "recording.webm")
        voice = os.path.join(self.tmp, "voice.webm")
        sound = ["-f", "lavfi", "-i", "sine=duration=3", "-c:a", "libopus"]
        picture = ["-f", "lavfi", "-i", "testsrc=duration=3:size=160x120:rate=10", "-c:v", "libvpx"]
        for path, args in ((clip, picture[:4] + sound + picture[4:]), (voice, sound)):
            # -live writes the file the way a browser recorder does, with no duration
            subprocess.run([FFMPEG, "-v", "error", *args, "-f", "webm", "-live", "1", path],
                           check=True, capture_output=True)

        def loudness(path):
            log = subprocess.run([FFMPEG, "-hide_banner", "-ss", "1", "-t", "1", "-i", path, "-vn",
                                  "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True).stderr
            return float(log.split("mean_volume:")[1].split()[0])

        audio = self.invoke("audio.edit.fade@1", "audio", voice)["result"]["outputs"]["audio"]
        self.assertGreater(loudness(audio["path"]), -40)
        video = self.invoke("video.effects.fade@1", "video", clip)["result"]["outputs"]["video"]
        self.assertGreater(loudness(video["path"]), -40)
        frame = subprocess.run([FFMPEG, "-v", "error", "-ss", "1.5", "-i", video["path"], "-frames:v", "1",
                                "-f", "rawvideo", "-pix_fmt", "gray", "-"], check=True, capture_output=True).stdout
        self.assertGreater(sum(frame) / len(frame), 60)
        self.assertIn("result", self.invoke("video.generate.audiogram@1", "audio", voice))

    def test_subtitle_convert_and_unsupported_error(self):
        vtt = self.invoke("video.subtitle.convert@1", "subtitle", self.srt, {"format": "vtt"})
        with open(vtt["result"]["outputs"]["subtitle"]["path"], encoding="utf-8") as f:
            self.assertIn("WEBVTT", f.read())

        bad = self.invoke("video.nope@1", "video", self.video)
        self.assertEqual(bad["error"]["data"]["code"], "provider.unsupported")

    def test_subtitle_conversion_keeps_every_character(self):
        def converted(text, ext, fmt):
            path = os.path.join(self.tmp, f"plain.{ext}")
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            out = self.invoke("video.subtitle.convert@1", "subtitle", path, {"format": fmt})["result"]["outputs"]["subtitle"]["path"]
            with open(out, encoding="utf-8") as f:
                return f.read()

        shown = "C:\\new\\hat {x} A & B < C 5 > 3 <3 x --> y\n<b>bold</b>"
        srt, vtt = "1\n00:00:01,000 --> 00:00:02,000\n{}\n", "WEBVTT\n\n00:01.000 --> 00:02.000\n{}\n"
        escaped = shown.replace("&", "&amp;").replace("< C", "&lt; C").replace("<3", "&lt;3").replace("5 >", "5 &gt;").replace("-->", "--&gt;")
        ass = converted(srt.format(shown), "srt", "ass")
        self.assertIn("C:\\\u2060new\\\u2060hat \\{x\\} A & B < C 5 > 3 <3 x --> y\\N{\\b1}bold{\\b0}", ass)
        for text, ext in (srt.format(shown), "srt"), (vtt.format(escaped), "vtt"), (ass, "ass"), (ass, "ssa"):
            with self.subTest(ext=ext):
                self.assertEqual(converted(text, ext, "srt").strip(), srt.format(shown).strip())
                self.assertEqual(converted(text, ext, "vtt").strip(), vtt.format(escaped).strip())
        # A valid prefix does not make the rest of a name or number a character reference.
        names = "&notepad; &copying; &#123foo; &#x41zz; &copy; &#169; &#xA9;"
        literal = "&amp;notepad; &amp;copying; &amp;#123foo; &amp;#x41zz; © © ©"
        converted_vtt = converted(srt.format(names), "srt", "vtt")
        self.assertIn(literal, converted_vtt)
        self.assertIn(literal, converted(converted_vtt, "vtt", "srt"))
        # names of characters, voices and positions
        self.assertIn("\n'q' a\u00a0b & Hi", converted(vtt.format("&#39;q&#x27; a&nbsp;b &amp; <v Ali>Hi</v>"), "vtt", "srt"))
        self.assertIn("\n'q' &amp;lt; top", converted(vtt.format("&#39;q' &amp;lt; top"), "vtt", "vtt"))
        self.assertIn("\nA &amp; B\n", converted(srt.format("{\\an8}A &amp; B"), "srt", "vtt"))
        self.assertIn("\n{\\an8}Top", converted(srt.format("{\\an8}Top"), "srt", "srt"))
        # tags that FFmpeg knows or drops still do their work
        self.assertIn("\none\ntwo\nthree s\n", converted(srt.format("one<br>two<br/>three <strong>s</strong>{Y:i}"), "srt", "vtt"))
        self.assertIn("\nq hi\n", converted(vtt.format("<x>q</x> <v\nAli>hi</v>"), "vtt", "srt"))
        self.assertIn("\na  b \U0010ff00\n", converted(vtt.format("a&#10;&#10;b \U0010ff00"), "vtt", "srt"))
        literal = "Click &lt;b&gt;Bold&lt;/b&gt; and &lt;br&gt; &amp;lt; <i>styled</i>"
        subrip = converted(vtt.format(literal), "vtt", "srt")
        self.assertIn(literal, subrip)
        self.assertIn(literal, converted(subrip, "srt", "vtt"))

    def test_an_added_track_keeps_every_character(self):
        srt = "1\n00:00:00,000 --> 00:00:01,000\n{\\an8}C:\\new {x} a < b and c > d <i>it</i>\nR&D <3\n"
        vtt = "WEBVTT\n\n00:00.000 --> 00:01.000\nC:\\new {x} a &lt; b and c &gt; d <i>it</i>\nR&amp;D &lt;3\n"
        ass = os.path.join(self.tmp, "track.ass")
        for ext, text in ("srt", srt), ("vtt", vtt):
            with open(os.path.join(self.tmp, f"track.{ext}"), "w", encoding="utf-8") as f:
                f.write(text)
        made = self.invoke("video.subtitle.convert@1", "subtitle", os.path.join(self.tmp, "track.srt"), {"format": "ass"})
        shutil.copyfile(made["result"]["outputs"]["subtitle"]["path"], ass)
        for ext in ("srt", "vtt", "ass"):
            for fmt in ("mp4", "mkv"):
                with self.subTest(ext=ext, fmt=fmt):
                    track = os.path.join(self.tmp, f"track.{ext}")
                    res = self.run_with("video.subtitle.add-track@1", {"video": self.video, "subtitle": track}, {"format": fmt})
                    stored = subprocess.check_output([FFMPEG, "-v", "error", "-i", res["result"]["outputs"]["video"]["path"],
                                                      "-map", "0:s:0", "-c", "copy", "-f", "data", "-"]).decode("utf-8", "replace")
                    shown = re.sub("\u2060|\r|</?i>|{.an8}|{.i[01]}", "", stored).replace("\\{", "{").replace("\\}", "}").replace("\\N", "\n")
                    self.assertIn("C:\\new {x} a < b and c > d it\nR&D <3", shown)

    def test_a_track_without_captions_can_be_added(self):
        empty = os.path.join(self.tmp, "empty.vtt")
        for text in "WEBVTT\n", "WEBVTT\n\nNOTE nobody speaks\n":
            with open(empty, "w", encoding="utf-8") as f:
                f.write(text)
            for fmt in ("mp4", "mkv"):
                with self.subTest(text=text, fmt=fmt):
                    res = self.run_with("video.subtitle.add-track@1", {"video": self.video, "subtitle": empty}, {"format": fmt})
                    self.assertIn("result", res)

    def test_subtitle_conversion_never_writes_to_the_input(self):
        path = os.path.join(self.tmp, "captions.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("1\n00:00:01,000 --> 00:00:02,000\nHi\n")
        self.invoke("video.subtitle.convert@1", "subtitle", path, {"format": "vtt"})
        with open(path, encoding="utf-8") as f:
            self.assertIn("Hi", f.read())

    def test_subtitle_encodings(self):
        cues = "1\n00:00:00,000 --> 00:00:01,000\nCaf\u00e9\n\n2\n00:00:01,000 --> 00:00:02,000\nplain\n"
        ass = ("[Script Info]\nScriptType: v4.00+\n\n[Events]\n"
               "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
               "Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,Caf\u00e9\n"
               "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,plain\n")
        files = {"srt": cues, "vtt": "WEBVTT\n\n" + cues.replace(",", "."), "ass": ass}
        cases = []
        for encoding, mark in (("utf-8", ""), ("utf-8", "\ufeff"), ("utf-16-le", "\ufeff"), ("utf-16-be", "\ufeff"),
                               ("utf-16-le", ""), ("utf-16-be", ""), ("cp1252", "")):
            for ext, text in files.items():
                path = os.path.join(self.tmp, f"captions{len(cases)}.{ext}")
                with open(path, "wb") as f:
                    f.write((mark + text).replace("\n", "\r\n").encode(encoding))
                cases.append((encoding, mark, "video.subtitle.convert@1", {"subtitle": path}, {"format": "srt"}))
                both = {"video": self.video, "subtitle": path}
                cases.append((encoding, mark, "video.subtitle.add-track@1", both, {"format": "mkv"}))
                if ext != "ass":
                    cases.append((encoding, mark, "video.subtitle.burn-in@1", both, {}))
        responses = self.call(*({"method": "invoke", "params": {
            "capability": cap, "settings": settings, "output_dir": tempfile.mkdtemp(dir=self.tmp),
            "inputs": {port: {"path": path} for port, path in inputs.items()},
        }} for _, _, cap, inputs, settings in cases))
        frames = set()
        for (encoding, mark, cap, inputs, _), res in zip(cases, responses):
            with self.subTest(encoding=encoding, mark=bool(mark), cap=cap, file=os.path.basename(inputs["subtitle"])):
                if encoding == "cp1252":
                    self.assertIn("save the file as UTF-8", res["error"]["message"])
                    continue
                out, = res["result"]["outputs"].values()
                if cap == "video.subtitle.burn-in@1":
                    frames.add(tuple(self.frame(out["path"], 0.5)))
                    continue
                shown = subprocess.check_output([FFMPEG, "-v", "error", "-i", out["path"], "-map", "0:s:0",
                                                 "-f", "srt", "-"]).decode("utf-8")
                self.assertIn("Caf\u00e9", shown)
                self.assertIn("plain", shown)
        self.assertEqual(len(frames), 1)  # the same words are drawn whatever the encoding

    def test_numbered_zip_frames_keep_numeric_order(self):
        frames = os.path.join(self.tmp, "numbered.zip")
        colors = {1: "red", 2: "lime", 10: "blue"}
        with zipfile.ZipFile(frames, "w") as archive:
            for number, color in colors.items():
                frame = os.path.join(self.tmp, f"frame_{number}.png")
                subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                                f"color=c={color}:s=8x8", "-frames:v", "1", frame], check=True)
                archive.write(frame, f"frame_{number}.png")

        res = self.invoke("video.frames.assemble@1", "frames", frames, {"fps": 1})
        self.assertIn("result", res)
        raw = subprocess.check_output([FFMPEG, "-v", "error", "-i", res["result"]["outputs"]["video"]["path"],
                                       "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
        frame_size = 8 * 8 * 3
        self.assertEqual(len(raw), len(colors) * frame_size)
        for index, dominant in enumerate(range(3)):
            offset = index * frame_size + (4 * 8 + 4) * 3
            pixel = tuple(raw[offset:offset + 3])
            self.assertGreater(pixel[dominant], 200, pixel)
            self.assertLess(sum(pixel) - pixel[dominant], 80, pixel)

    def test_mute_vp8_webm_copies_video_without_audio(self):
        clip = os.path.join(self.tmp, "with audio.webm")
        subprocess.run([
            FFMPEG, "-v", "error", "-i", self.video, "-c:v", "libvpx", "-c:a", "libopus", clip,
        ], check=True, capture_output=True)

        res = self.invoke("video.audio.mute@1", "video", clip)
        self.assertIn("result", res)
        video = res["result"]["outputs"]["video"]
        self.assertEqual(video["format"], "webm")
        self.assertTrue(video["path"].endswith(".webm"))
        self.assertFalse(video["props"]["has_audio"])

        self.assertEqual(self.picture_hash(video["path"]), self.picture_hash(clip))

    def test_odd_sized_video_re_encodes_to_h264(self):
        clip = os.path.join(self.tmp, "odd.webm")
        subprocess.run([
            FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=15:duration=1",
            "-f", "lavfi", "-i", "sine=duration=1", "-vf", "scale=161:121",  # testsrc2 itself rounds to even sizes
            "-c:v", "libvpx-vp9", "-c:a", "libopus", clip,
        ], check=True, capture_output=True)

        for cap, settings in (("video.format.convert@1", {}), ("video.color.adjust@1", {}),
                              ("video.timeline.cut-out@1", {"start": 0.2, "end": 0.4})):
            res = self.invoke(cap, "video", clip, settings)
            self.assertIn("result", res, cap)
            props = res["result"]["outputs"]["video"]["props"]
            self.assertEqual((props["width"], props["height"]), (160, 120), cap)

    def test_deshake_takes_every_search_radius_of_its_contract(self):
        from unittest.mock import patch

        for rx, ry, used in ((0, 64, "rx=0:ry=64"), (1, 16, "rx=16:ry=16"), (24, 5, "rx=32:ry=16"), (63, 48, "rx=64:ry=48")):
            with self.subTest(rx=rx, ry=ry):
                reply = self.invoke("video.stabilize.deshake@1", "video", self.video, {"rx": rx, "ry": ry})
                self.assertIn("result", reply, reply)
                with patch.object(adapter, "_run", side_effect=InterruptedError) as run, self.assertRaises(InterruptedError):
                    adapter.video_stabilize_deshake(self.video, {"rx": rx, "ry": ry}, self.tmp)
                self.assertIn(f"deshake={used}", run.call_args[0][0])

    def test_cut_out_past_the_end_is_an_error(self):
        res = self.invoke("video.timeline.cut-out@1", "video", self.video, {"start": 5, "end": 6})
        self.assertIn("past the end", res["error"]["message"])

    def test_mute_prores_stays_in_mov(self):
        clip = os.path.join(self.tmp, "edit.mov")
        subprocess.run([FFMPEG, "-v", "error", "-i", self.video, "-c:v", "prores_ks", "-c:a", "pcm_s16le", clip],
                       check=True, capture_output=True)

        video = self.invoke("video.audio.mute@1", "video", clip)["result"]["outputs"]["video"]
        self.assertEqual(video["format"], "mov")
        self.assertFalse(video["props"]["has_audio"])

    def test_mute_copies_editing_formats_that_mp4_refuses(self):
        for codec, extra in (("qtrle", []), ("dnxhd", ["-profile:v", "dnxhr_sq", "-pix_fmt", "yuv422p"]), ("cfhd", [])):
            with self.subTest(codec=codec):
                clip = os.path.join(self.tmp, "editing.mov")
                subprocess.run([FFMPEG, "-v", "error", "-y", "-i", self.video, "-vf", "scale=320:176", "-c:v", codec, *extra,
                                "-c:a", "pcm_s16le", clip], check=True, capture_output=True)
                video = self.invoke("video.audio.mute@1", "video", clip)["result"]["outputs"]["video"]
                self.assertEqual((video["format"], os.path.basename(video["path"])), ("mov", "video.mov"))
                self.assertEqual(os.listdir(os.path.dirname(video["path"])), ["video.mov"])
                self.assertFalse(video["props"]["has_audio"])
                self.assertEqual(self.picture_hash(video["path"]), self.picture_hash(clip))


class HideAreasTests(unittest.TestCase):
    """The picture is a fine checkerboard, so any part of it that can still be seen has strong contrast."""
    WIDTH, HEIGHT, RATE = 320, 180, 10

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.video = os.path.join(cls.tmp, "checks.mp4")
        cls.make(cls.video)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def make(cls, path, *extra):
        checks = f"color=gray:s={cls.WIDTH}x{cls.HEIGHT}:r={cls.RATE}:d=2,format=gray,geq=lum='255*mod(floor(X/4)+floor(Y/4),2)'"
        subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", checks, "-f", "lavfi", "-i", "sine=d=2", "-crf", "10",
                        "-pix_fmt", "yuv420p", *extra, path], check=True, capture_output=True)

    def hide(self, tracks, settings=None, video=None, key="faces", brief=None):
        self.output_dir = tempfile.mkdtemp(dir=self.tmp)
        areas = os.path.join(self.output_dir, "areas.json")
        with open(areas, "w", encoding="utf-8") as f:
            data = {key: [{"boxes": boxes} for boxes in tracks]}
            if brief:
                data["brief"] = [{"boxes": brief}]
            json.dump(data, f)
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": "video.effects.hide-areas@1", "settings": settings or {}, "output_dir": os.path.dirname(areas),
            "inputs": {"video": {"path": video or self.video}, "areas": {"path": areas}}}}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=json.dumps(request) + "\n",
                             capture_output=True, text=True, encoding="utf-8").stdout
        return json.loads(out)

    def frames(self, tracks, settings=None, **more):
        result = self.hide(tracks, settings, **more)
        self.assertNotIn("error", result)
        raw = subprocess.run([FFMPEG, "-v", "error", "-i", result["result"]["outputs"]["video"]["path"], "-f", "rawvideo",
                              "-pix_fmt", "gray", "-fps_mode", "passthrough", "-"], check=True, capture_output=True).stdout
        size = self.WIDTH * self.HEIGHT
        self.assertEqual(len(raw), 2 * self.RATE * size)
        return [raw[n:n + size] for n in range(0, len(raw), size)]

    def contrast(self, frame, x, y, width, height):
        """Difference between the lightest and darkest pixel in a part of the picture, given as fractions."""
        x0, x1 = round(x * self.WIDTH), round((x + width) * self.WIDTH)
        y0, y1 = round(y * self.HEIGHT), round((y + height) * self.HEIGHT)
        part = b"".join(frame[row * self.WIDTH + x0:row * self.WIDTH + x1] for row in range(y0, y1))
        return max(part) - min(part)

    def moving(self, t):
        return 0.1 + 0.3 * t, 0.4, 0.12, 0.2

    def test_every_style_hides_a_moving_area_and_leaves_the_rest(self):
        track = [[n / 10, *self.moving(n / 10)] for n in range(20)]
        for style in ("blur", "pixelate", "cover"):
            for shape in ("box", "oval"):
                with self.subTest(style=style, shape=shape):
                    for n, frame in enumerate(self.frames([track], {"style": style, "shape": shape})):
                        self.assertLess(self.contrast(frame, *self.moving(n / 10)), 70, n)
                        self.assertGreater(self.contrast(frame, 0, 0, 1, 0.2), 180, n)
                        self.assertGreater(self.contrast(frame, 0, 0.8, 1, 0.2), 180, n)
                        self.assertGreater(self.contrast(frame, 0.85, 0.4, 0.1, 0.2), 180, n)

    def test_an_area_stays_hidden_between_two_sightings(self):
        track = [[t, *self.moving(t)] for t in (0, 0.5, 1.0, 1.5, 1.9)]
        for n, frame in enumerate(self.frames([track], {"grow": 0.1})):
            self.assertLess(self.contrast(frame, *self.moving(n / 10)), 70, n)

    def test_hiding_starts_early_ends_late_and_follows_the_movement(self):
        track = [[t / 10, *self.moving(t / 10)] for t in range(8, 13)]
        frames = self.frames([track], {"grow": 0.1, "linger": 0.3})
        for n in range(5, 16):
            self.assertLess(self.contrast(frames[n], *self.moving(n / 10)), 70, n)
        for n in (0, 3, 17, 19):
            self.assertGreater(self.contrast(frames[n], *self.moving(n / 10)), 180, n)

    def test_areas_of_very_different_sizes_are_all_hidden(self):
        small, large = (0.05, 0.05, 0.05, 0.08), (0.4, 0.2, 0.45, 0.7)
        for style in ("blur", "pixelate"):
            frames = self.frames([[[0, *small], [1.9, *small]], [[0, *large], [1.9, *large]]], {"style": style})
            for box in (small, large):
                self.assertLess(self.contrast(frames[9], *box), 70)

    def test_masks_cover_turns_inside_a_single_mask_interval(self):
        track = [(t, x, 0.4, 0.1, 0.1) for t, x in [(0, 0.05), (0.02, 0.8), (0.04, 0.05)]]
        first = next(areas.masks([track], (320, 180), 30, 0, 0, False))
        for x in (0.1, 0.55, 0.85):
            self.assertEqual(first[81 * 320 + round(x * 320)], 255)
        self.assertEqual(first[10], 0)

    def test_linger_covers_growth_before_and_after_sightings(self):
        growing = [(0, 0.45, 0.45, 0.10, 0.10), (2/30, 0.415, 0.415, 0.17, 0.17)]
        shrinking = [(2/3 - t, x, y, w, h) for t, x, y, w, h in reversed(growing)]
        for track in (growing, shrinking):
            with self.subTest(track=track):
                masks = areas.masks([track], (320, 180), 30, 0.3, 0.3, True, 1/30)
                for _ in range(11):
                    mask = next(masks)
                # At 1/3 s the projected face spans x=88..232 across the centre row.
                for x in (95, 160, 220):
                    self.assertEqual(mask[90 * 320 + x], 255)

    def test_brief_second_face_is_hidden_alongside_a_steady_face(self):
        steady, brief = (0.1, 0.2, 0.1, 0.2), (0.7, 0.2, 0.1, 0.2)
        frames = self.frames([[[0, *steady], [1.9, *steady]]], {"style": "cover"}, brief=[[1, *brief]])
        for box in (steady, brief):
            self.assertLess(self.contrast(frames[10], *box), 70)
        self.assertGreater(self.contrast(frames[0], *brief), 180)

    def test_a_valid_area_does_not_hide_an_empty_second_track(self):
        valid = [[0, 0.1, 0.2, 0.1, 0.2]]
        result = self.hide([valid, []])
        self.assertEqual(result["error"]["data"]["code"], "video.no-areas-given")

    def test_invalid_or_unusable_tracks_do_not_export_a_clean_copy(self):
        for box in ((0, 0, 0, 0, 0.2), (0, 0, 0, 0.2, -0.1), (-1, 0, 0, 0.1, 0.1),
                    (0, 1.2, 0.3, 0.1, 0.1), (0, 0.4, -0.6, 0.2, 0.2), (5, 0.1, 0.1, 0.2, 0.2)):
            with self.subTest(box=box):
                self.assertIn("error", self.hide([[box]]))

    def test_a_time_in_the_audio_tail_cannot_hide_a_picture(self):
        source = os.path.join(self.tmp, "long-audio.mp4")
        self.make(source, "-vf", "trim=duration=0.5")
        result = self.hide([[[1.4, 0.1, 0.2, 0.1, 0.2]]], video=source)
        self.assertEqual(result["error"]["data"]["code"], "video.nothing-to-hide")
        self.assertEqual(os.listdir(self.output_dir), ["areas.json"])

    def test_a_valid_mask_cannot_hide_a_second_track_in_the_audio_tail(self):
        source = os.path.join(self.tmp, "two-tracks.mp4")
        self.make(source, "-vf", "trim=duration=0.5")
        result = self.hide([[[0, 0.1, 0.2, 0.1, 0.2]], [[1.4, 0.5, 0.2, 0.1, 0.2]]], video=source)
        self.assertEqual(result.get("error", {}).get("data", {}).get("code"), "video.nothing-to-hide")
        self.assertEqual(os.listdir(self.output_dir), ["areas.json"])

    def test_hiding_a_single_moment_covers_the_picture_on_screen(self):
        area = (0.4, 0.3, 0.15, 0.2)
        frames = self.frames([[[0.58, *area]]], {"style": "cover", "linger": 0})
        self.assertLess(self.contrast(frames[5], *area), 70)
        self.assertGreater(self.contrast(frames[8], *area), 180)

    def test_non_square_pixels_keep_their_display_shape(self):
        source = os.path.join(self.tmp, "wide.mp4")
        self.make(source, "-vf", "setsar=16/15")
        result = self.hide([[[0, 0.1, 0.1, 0.2, 0.2]]], video=source)
        out = result["result"]["outputs"]["video"]["path"]
        info = subprocess.run([FFMPEG, "-hide_banner", "-i", out], capture_output=True, text=True).stderr
        self.assertIn("SAR 16:15", info)

    def test_an_area_at_the_edge_of_the_picture(self):
        for box in ((-0.05, -0.05, 0.2, 0.2), (0.9, 0.9, 0.2, 0.2)):
            frame = self.frames([[[0, *box], [1.9, *box]]])[9]
            x, y = max(0, box[0]), max(0, box[1])
            self.assertLess(self.contrast(frame, x, y, min(1, box[0] + 0.2) - x, min(1, box[1] + 0.2) - y), 70)

    def test_a_file_whose_clock_does_not_start_at_zero(self):
        late = os.path.join(self.tmp, "late.mkv")
        self.make(late, "-output_ts_offset", "1.5")
        track = [[n / 10, *self.moving(n / 10)] for n in range(20)]
        for n, frame in enumerate(self.frames([track], {"linger": 0, "grow": 0.1}, video=late)):
            self.assertLess(self.contrast(frame, *self.moving(n / 10)), 70, n)

    def test_sound_and_length_are_kept(self):
        props = self.hide([[[0, 0.1, 0.1, 0.2, 0.2]]], key="areas")["result"]["outputs"]["video"]["props"]
        self.assertTrue(props["has_audio"])
        self.assertEqual((props["width"], props["height"]), (self.WIDTH, self.HEIGHT))
        self.assertAlmostEqual(props["duration"], 2, delta=0.1)

    def test_nothing_to_hide_is_an_error_not_an_untouched_copy(self):
        for tracks in ([], [[]]):
            self.assertEqual(self.hide(tracks)["error"]["data"]["code"], "video.nothing-to-hide")
        for tracks in ([[[0, 0.1]]], [[["x", 0, 0, 1, 1]]]):
            self.assertEqual(self.hide(tracks)["error"]["data"]["code"], "video.no-areas-given")
        self.assertEqual(self.hide([], key="other")["error"]["data"]["code"], "video.no-areas-given")


class ColorLookTests(unittest.TestCase):
    """A reference look is reverse-engineered into a LUT and blueprint, and matched onto other footage."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.gray = os.path.join(cls.tmp, "gray.mp4")
        cls.reference = os.path.join(cls.tmp, "reference.mp4")
        cls.neutral = os.path.join(cls.tmp, "neutral.mp4")
        cls.raw = os.path.join(cls.tmp, "raw.mp4")
        run = lambda args: subprocess.run([FFMPEG, "-v", "error", "-y", *args], check=True, capture_output=True)
        run(["-f", "lavfi", "-i", "nullsrc=s=320x240:r=12:d=3,geq=lum='16+219*X/W':cb=128:cr=128",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.gray])
        grade = "colorbalance=rs=-0.3:bs=0.35:rh=0.35:bh=-0.3,eq=contrast=1.2"
        run(["-i", cls.gray, "-vf", grade, "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.reference])
        run(["-f", "lavfi", "-i", "testsrc2=s=320x240:r=12:d=3", "-f", "lavfi", "-i", "sine=d=3",
             "-vf", "eq=saturation=0.35", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
             cls.neutral])
        run(["-i", cls.neutral, "-vf", grade, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "copy", cls.raw])
        cls.reference_color = os.path.join(cls.tmp, "reference-color.mp4")
        os.replace(cls.raw, cls.reference_color)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, capability, inputs, settings=None):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": capability, "settings": settings or {},
            "inputs": {name: {"path": path} for name, path in inputs.items()},
            "output_dir": out_dir,
        }}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=json.dumps(request) + "\n",
                             capture_output=True, text=True, encoding="utf-8").stdout
        return json.loads(out.splitlines()[0])

    def blueprint(self, video, settings=None):
        reply = self.call("video.analyze.color-look-blueprint@1", {"video": video}, settings)
        self.assertIn("result", reply, reply)
        path = reply["result"]["outputs"]["blueprint"]["path"]
        with zipfile.ZipFile(path) as zf:
            names = sorted(zf.namelist())
            data = json.loads(zf.read("color-look.json"))
            cube = zf.read("color-look.cube").decode("utf-8")
        return path, names, data, cube

    def chroma(self, video):
        text = subprocess.run([FFMPEG, "-v", "error", "-i", video, "-vf", "signalstats,metadata=print:file=-",
                               "-f", "null", "-"], check=True, capture_output=True, text=True).stdout
        u = [float(v) for v in re.findall(r"signalstats\.UAVG=([\d.]+)", text)]
        v = [float(v) for v in re.findall(r"signalstats\.VAVG=([\d.]+)", text)]
        return sum(u) / len(u), sum(v) / len(v)

    def apply_cube(self, video, cube_text, name):
        lut = os.path.join(self.tmp, name + ".cube")
        with open(lut, "w", encoding="utf-8") as f:
            f.write(cube_text)
        out = os.path.join(self.tmp, name + ".mp4")
        # Keep the drive letter and other filter syntax in the directory out of the filtergraph.
        subprocess.run([FFMPEG, "-v", "error", "-y", "-i", video, "-vf", f"lut3d=file={os.path.basename(lut)}",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", out], cwd=self.tmp, check=True, capture_output=True)
        return out

    def distance(self, a, b):
        return math.hypot(a[0] - b[0], a[1] - b[1])

    def test_blueprint_zip_holds_a_valid_cube_and_the_look(self):
        _, names, data, cube = self.blueprint(self.reference, {"lut_size": 17})
        self.assertEqual(names, ["color-look.cube", "color-look.json"])
        self.assertEqual(data["kind"], "color-look-blueprint")
        self.assertEqual(data["version"], 1)
        lines = cube.strip().splitlines()
        self.assertIn("LUT_3D_SIZE 17", lines)
        rows = [line for line in lines if re.match(r"^-?[\d.]+ ", line)]
        self.assertEqual(len(rows), 17 ** 3)
        for row in rows:
            values = [float(v) for v in row.split()]
            self.assertEqual(len(values), 3)
            self.assertTrue(all(0.0 <= v <= 1.0 for v in values), row)
        look = data["look"]
        for key in ("tone", "zones", "saturation", "temperature", "tint", "key_palette", "luma"):
            self.assertIn(key, look)
        for zone in ("shadows", "midtones", "highlights"):
            self.assertIn("cast_rgb", look["zones"][zone])
        for key in ("black_point", "white_point", "gamma"):
            self.assertIn(key, look["tone"])
        self.assertGreater(look["temperature"], 0.1)
        shadows = look["zones"]["shadows"]["cast_rgb"]
        highlights = look["zones"]["highlights"]["cast_rgb"]
        self.assertGreater(shadows[2], shadows[0])
        self.assertGreater(highlights[0], highlights[2])

    def test_extracted_lut_gives_neutral_footage_the_reference_look(self):
        _, _, _, cube = self.blueprint(self.reference)
        graded = self.apply_cube(self.gray, cube, "gray-look")
        before, after, want = self.chroma(self.gray), self.chroma(graded), self.chroma(self.reference)
        self.assertLess(self.distance(after, want), 0.5 * self.distance(before, want))
        self.assertLess(after[0], before[0] - 5)
        self.assertGreater(after[1], before[1] + 5)

    def test_match_moves_a_target_toward_the_reference_look(self):
        reply = self.call("video.color.match-look@1", {"video": self.neutral, "reference": self.reference_color})
        self.assertIn("result", reply, reply)
        out = reply["result"]["outputs"]["video"]
        self.assertTrue(out["props"]["has_audio"])
        self.assertAlmostEqual(out["props"]["duration"], 3.0, delta=0.2)
        before, after, want = self.chroma(self.neutral), self.chroma(out["path"]), self.chroma(self.reference_color)
        self.assertLess(self.distance(after, want), 0.6 * self.distance(before, want))

    def test_match_accepts_the_blueprint_zip_as_the_reference(self):
        path, _, _, _ = self.blueprint(self.reference_color)
        reply = self.call("video.color.match-look@1", {"video": self.neutral, "reference": path})
        self.assertIn("result", reply, reply)
        after = self.chroma(reply["result"]["outputs"]["video"]["path"])
        want = self.chroma(self.reference_color)
        self.assertLess(self.distance(after, want), self.distance(self.chroma(self.neutral), want))

    def test_a_look_saved_by_windows_programs_is_read(self):
        _, _, data, _ = self.blueprint(self.reference_color)
        path, found = os.path.join(self.tmp, "look.json"), []
        for encoding in ("utf-8", "utf-8-sig", "utf-16"):
            with open(path, "w", encoding=encoding) as f:
                json.dump(data, f)
            found.append(adapter._read_look_blueprint(path))
        self.assertEqual(found, found[:1] * 3)

    def test_zero_strength_keeps_the_target_colors(self):
        reply = self.call("video.color.match-look@1", {"video": self.neutral, "reference": self.reference_color},
                          {"strength": 0})
        self.assertIn("result", reply, reply)
        before = self.chroma(self.neutral)
        after = self.chroma(reply["result"]["outputs"]["video"]["path"])
        self.assertLess(self.distance(before, after), 2.0)

    def test_blueprint_and_match_are_repeatable(self):
        first, _, _, cube_a = self.blueprint(self.reference)
        second, _, _, cube_b = self.blueprint(self.reference)
        self.assertEqual(cube_a, cube_b)
        self.assertTrue(filecmp.cmp(first, second, shallow=False))
        a = self.call("video.color.match-look@1", {"video": self.neutral, "reference": self.reference_color})
        b = self.call("video.color.match-look@1", {"video": self.neutral, "reference": self.reference_color})
        self.assertTrue(filecmp.cmp(a["result"]["outputs"]["video"]["path"],
                                    b["result"]["outputs"]["video"]["path"], shallow=False))

    def test_a_reference_that_is_not_video_or_blueprint_is_refused(self):
        bad = os.path.join(self.tmp, "bad.mp4")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("not a video")
        reply = self.call("video.color.match-look@1", {"video": self.neutral, "reference": bad})
        self.assertIn("error", reply, reply)
        self.assertEqual(reply["error"]["data"]["code"], "video.color-look-reference")


class PackageStreamTests(unittest.TestCase):
    """Adaptive streaming bundles from a short clip."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.clip = os.path.join(cls.tmp, "clip.mp4")
        cls.silent = os.path.join(cls.tmp, "silent.mp4")
        cls.wide = os.path.join(cls.tmp, "wide.mp4")
        cls.odd = os.path.join(cls.tmp, "odd.mkv")
        cls.audio = os.path.join(cls.tmp, "tone.wav")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=15:duration=3",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=3",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", cls.clip],
                       check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=15:duration=3",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.silent], check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=960x540:rate=15:duration=1",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.wide], check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=321x241:rate=15:duration=2",
                        "-c:v", "mpeg4", cls.odd], check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", cls.audio],
                       check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, path, settings=None):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": "video.encode.package-stream@1", "settings": settings or {},
            "inputs": {"video": {"path": path, "format": os.path.splitext(path)[1].lstrip(".")}},
            "output_dir": out_dir,
        }}
        env = {**os.environ, "PYTHONUTF8": "1"}
        proc = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=json.dumps(request) + "\n",
                              capture_output=True, text=True, encoding="utf-8", env=env)
        return json.loads(proc.stdout.splitlines()[0])

    def render(self, path=None, **settings):
        reply = self.call(path or self.clip, settings)
        self.assertIn("result", reply, reply)
        return reply["result"]["outputs"]["archive"]

    def error_code(self, path, **settings):
        reply = self.call(path, settings)
        self.assertIn("error", reply, reply)
        return reply["error"]["data"]["code"]

    def unpack(self, archive):
        dest = tempfile.mkdtemp(dir=self.tmp)
        with zipfile.ZipFile(archive["path"]) as zf:
            names = zf.namelist()
            zf.extractall(dest)
        return dest, names

    def manifest(self, dest):
        with open(os.path.join(dest, "manifest.json"), encoding="utf-8") as stream:
            return json.load(stream)

    def decode(self, path, fmt, audio=False):
        if fmt == "dash" and not DASH_READER:
            return self.decode_pieces(path, audio)
        maps = ["-map", "0:v"]
        if audio:
            maps += ["-map", "0:a"]
        return subprocess.run([FFMPEG, "-v", "error", "-xerror", "-f", fmt, "-i", path,
                               *maps, "-f", "null", "-"], capture_output=True, check=True)

    def decode_pieces(self, manifest, audio):
        """Join the pieces that the manifest lists for each version, as a player does, and decode them."""
        folder, kinds = os.path.dirname(manifest), set()
        for group in ET.parse(manifest).findall(".//{*}AdaptationSet"):
            for version in group.findall("{*}Representation"):
                names = version.find("{*}SegmentTemplate")
                count = sum(1 + int(run.get("r", 0)) for run in names.findall(".//{*}S"))
                first = int(names.attrib["startNumber"])
                pieces = [names.attrib["initialization"]] + [
                    names.attrib["media"].replace("$Number%05d$", f"{number:05d}") for number in range(first, first + count)]
                joined = b""
                for piece in pieces:
                    with open(os.path.join(folder, piece.replace("$RepresentationID$", version.attrib["id"])), "rb") as stream:
                        joined += stream.read()
                subprocess.run([FFMPEG, "-v", "error", "-xerror", "-f", "mp4", "-i", "-", "-f", "null", "-"],
                               input=joined, capture_output=True, check=True)
                kinds.add(group.attrib["contentType"])
        self.assertEqual(kinds, {"video", "audio"} if audio else {"video"})

    def test_hls_zip_has_master_playlist_and_segments(self):
        archive = self.render(format="hls")
        self.assertEqual(archive["format"], "zip")
        dest, names = self.unpack(archive)
        self.assertIn("master.m3u8", names)
        self.assertIn("v0/index.m3u8", names)
        self.assertTrue(any(name.endswith(".ts") for name in names))
        self.assertIn("manifest.json", names)
        with open(os.path.join(dest, "master.m3u8"), encoding="utf-8") as stream:
            master = stream.read()
        self.assertIn("#EXT-X-STREAM-INF", master)
        self.assertIn("RESOLUTION=320x240", master)
        self.decode(os.path.join(dest, "master.m3u8"), "hls", audio=True)

    def test_hls_segments_follow_segment_duration(self):
        dest, names = self.unpack(self.render(format="hls", segment_duration=1))
        with open(os.path.join(dest, "v0", "index.m3u8"), encoding="utf-8") as stream:
            playlist = stream.read()
        lengths = [float(line.split(":")[1].split(",")[0]) for line in playlist.splitlines() if line.startswith("#EXTINF")]
        self.assertGreaterEqual(len(lengths), 2)
        self.assertTrue(all(length <= 1.2 for length in lengths[:-1]))
        self.assertEqual(sum(1 for name in names if name.endswith(".ts")), len(lengths))

    def test_short_hls_master_is_playable_or_rejected(self):
        clip = os.path.join(self.tmp, "short.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=320x240:rate=25:duration=0.2",
                        "-pix_fmt", "yuv420p", clip], check=True)
        reply = self.call(clip)
        if "error" in reply:
            self.assertEqual(reply["error"]["data"]["code"], "video.package-failed")
            self.assertIn("longer", reply["error"]["data"]["fix"])
            return
        dest, _ = self.unpack(reply["result"]["outputs"]["archive"])
        master = os.path.join(dest, "master.m3u8")
        with open(master, encoding="utf-8") as stream:
            self.assertIn("#EXT-X-STREAM-INF", stream.read())
        self.decode(master, "hls")

    def test_dash_zip_has_manifest_and_segments(self):
        dest, names = self.unpack(self.render(format="dash", segment_duration=1))
        self.assertIn("manifest.mpd", names)
        self.assertTrue(any(name.startswith("init-") and name.endswith(".m4s") for name in names))
        self.assertTrue(any(name.startswith("chunk-") and name.endswith(".m4s") for name in names))
        self.decode(os.path.join(dest, "manifest.mpd"), "dash", audio=True)

    def test_dash_default_ladder_preserves_16_by_9(self):
        dest, _ = self.unpack(self.render(self.wide, format="dash"))
        manifest = os.path.join(dest, "manifest.mpd")
        video_sets = ET.parse(manifest).findall(".//{*}AdaptationSet[@contentType='video']")
        self.assertEqual(len(video_sets), 1)
        self.assertEqual(video_sets[0].attrib["par"], "16:9")
        renditions = video_sets[0].findall("{*}Representation")
        self.assertEqual([int(item.attrib["height"]) for item in renditions], [540, 480])
        self.decode(manifest, "dash")

    def test_ladder_writes_each_requested_height(self):
        dest, names = self.unpack(self.render(ladder=["240p", "120p"]))
        summary = self.manifest(dest)
        heights = [item["height"] for item in summary["renditions"]]
        self.assertEqual(heights, [240, 120])
        with open(os.path.join(dest, "master.m3u8"), encoding="utf-8") as stream:
            master = stream.read()
        self.assertIn("RESOLUTION=320x240", master)
        self.assertIn("RESOLUTION=160x120", master)
        self.assertIn("v1/index.m3u8", names)
        uris = [line for line in master.splitlines() if line and not line.startswith("#")]
        self.assertEqual(uris, ["v0/index.m3u8", "v1/index.m3u8"])
        self.decode(os.path.join(dest, "master.m3u8"), "hls", audio=True)

    def test_ladder_accepts_objects_and_json_text(self):
        listed = self.manifest(self.unpack(self.render(ladder=[{"height": 120, "video_bitrate": 400}]))[0])
        text = self.manifest(self.unpack(self.render(ladder=json.dumps([{"height": 120, "video_bitrate": 400}])))[0])
        self.assertEqual(listed["renditions"][0]["height"], 120)
        self.assertEqual(listed["renditions"][0]["video_bitrate"], 400)
        self.assertEqual(text["renditions"], listed["renditions"])

    def test_hls_checks_every_rendition_before_packing(self):
        dest, _ = self.unpack(self.render(ladder=[240, 120]))
        with self.assertRaisesRegex(adapter.Stop, "missing a rendition"):
            adapter._check_hls(dest, 3)
        with open(os.path.join(dest, "v1", "seg_000.ts"), "wb") as segment:
            segment.write(b"invalid transport stream")
        with self.assertRaisesRegex(adapter.Stop, "playable segment"):
            adapter._check_hls(dest, 2)

    def test_heights_above_the_source_are_lowered_and_deduplicated(self):
        summary = self.manifest(self.unpack(self.render(ladder=["1080p", "720p", "480p"]))[0])
        self.assertEqual([item["height"] for item in summary["renditions"]], [240])

    def test_silent_video_packages_without_audio(self):
        dest, names = self.unpack(self.render(self.silent, format="hls"))
        summary = self.manifest(dest)
        self.assertFalse(summary["has_audio"])
        with open(os.path.join(dest, "master.m3u8"), encoding="utf-8") as stream:
            master = stream.read()
        self.assertNotIn("mp4a", master)
        self.decode(os.path.join(dest, "master.m3u8"), "hls")
        dash_dest, dash_names = self.unpack(self.render(self.silent, format="dash"))
        self.assertIn("manifest.mpd", dash_names)
        self.assertFalse(self.manifest(dash_dest)["has_audio"])
        self.decode(os.path.join(dash_dest, "manifest.mpd"), "dash")

    def test_odd_dimensions_become_even(self):
        summary = self.manifest(self.unpack(self.render(self.odd, ladder=[240]))[0])
        rendition = summary["renditions"][0]
        self.assertEqual(rendition["width"] % 2, 0)
        self.assertEqual(rendition["height"] % 2, 0)
        self.assertEqual((rendition["width"], rendition["height"]), (320, 240))

    def test_invalid_settings_return_clear_errors(self):
        self.assertEqual(self.error_code(self.clip, ladder=[]), "video.package-ladder")
        self.assertEqual(self.error_code(self.clip, ladder=["huge"]), "video.package-ladder")
        self.assertEqual(self.error_code(self.clip, ladder=[{"height": 120, "audio_bitrate": 8}]), "video.package-ladder")
        self.assertEqual(self.error_code(self.audio), "video.missing-picture")

    def test_contract_describes_archive_output(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(ADAPTER))))
        spec = os.path.join(root, "spec", "capabilities", "video", "encode", "package-stream.yaml")
        with open(spec, encoding="utf-8") as stream:
            text = stream.read()
        self.assertIn("type: Archive", text)
        for setting in ("format", "ladder", "segment_duration", "audio_bitrate"):
            self.assertIn(setting + ":", text)
        self.assertIn("default: [1080, 720, 480]", text)


class SpriteSheetTests(unittest.TestCase):
    """Sprite sheets and atlas coordinates sampled from a short clip."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.clip = os.path.join(cls.tmp, "clip.mp4")
        cls.silent = os.path.join(cls.tmp, "silent.mp4")
        cls.odd = os.path.join(cls.tmp, "odd.mkv")
        cls.short = os.path.join(cls.tmp, "short.mp4")
        cls.vfr = os.path.join(cls.tmp, "vfr.mp4")
        cls.audio = os.path.join(cls.tmp, "tone.wav")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=15:duration=3",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=3",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", cls.clip],
                       check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=15:duration=3",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.silent], check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=321x241:rate=15:duration=2",
                        "-c:v", "mpeg4", cls.odd], check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=24",
                        "-frames:v", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.short],
                       check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=size=32x32:rate=10:d=0.7",
                        "-vf", "geq=lum='16+N*25':cb=128:cr=128,select='not(eq(n,1)+eq(n,3))'",
                        "-fps_mode", "passthrough", "-c:v", "libx264", "-crf", "0", cls.vfr],
                       check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", cls.audio],
                       check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, path, settings=None):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": "video.frames.to-sprite-sheet@1", "settings": settings or {},
            "inputs": {"video": {"path": path, "format": os.path.splitext(path)[1].lstrip(".")}},
            "output_dir": out_dir,
        }}
        env = {**os.environ, "PYTHONUTF8": "1"}
        proc = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=json.dumps(request) + "\n",
                              capture_output=True, text=True, encoding="utf-8", env=env)
        return json.loads(proc.stdout.splitlines()[0])

    def render(self, path=None, **settings):
        reply = self.call(path or self.clip, settings)
        self.assertIn("result", reply, reply)
        return reply["result"]["outputs"]["archive"]

    def error_code(self, path, **settings):
        reply = self.call(path, settings)
        self.assertIn("error", reply, reply)
        return reply["error"]["data"]["code"]

    def unpack(self, archive):
        dest = tempfile.mkdtemp(dir=self.tmp)
        with zipfile.ZipFile(archive["path"]) as zf:
            names = zf.namelist()
            zf.extractall(dest)
        with open(os.path.join(dest, "atlas.json"), encoding="utf-8") as stream:
            atlas = json.load(stream)
        return dest, names, atlas

    def png_size(self, path):
        with open(path, "rb") as stream:
            head = stream.read(26)
        width = int.from_bytes(head[16:20], "big")
        height = int.from_bytes(head[20:24], "big")
        return width, height, head[25]

    def test_default_zip_has_sheet_and_atlas(self):
        archive = self.render()
        self.assertEqual(archive["format"], "zip")
        dest, names, atlas = self.unpack(archive)
        self.assertIn("sprite-001.png", names)
        self.assertIn("atlas.json", names)
        self.assertEqual(atlas["count"], 12)
        self.assertEqual(len(atlas["frames"]), 12)
        width, height, color = self.png_size(os.path.join(dest, "sprite-001.png"))
        self.assertEqual((width, height), (atlas["sheets"][0]["width"], atlas["sheets"][0]["height"]))
        self.assertEqual(color, 6)
        times = [frame["time"] for frame in atlas["frames"]]
        self.assertEqual(times, sorted(times))
        self.assertGreaterEqual(times[0], 0)
        self.assertLess(times[-1], atlas["duration"] + 0.05)

    def test_columns_and_padding_place_each_tile(self):
        dest, names, atlas = self.unpack(self.render(frames=6, columns=3, padding=4, tile_width=160))
        self.assertEqual(atlas["sheets"][0]["columns"], 3)
        self.assertEqual(atlas["sheets"][0]["rows"], 2)
        self.assertEqual(atlas["tile_width"], 160)
        self.assertEqual(atlas["tile_height"], 120)
        first = atlas["frames"][0]
        second = atlas["frames"][1]
        fourth = atlas["frames"][3]
        self.assertEqual((first["x"], first["y"], first["w"], first["h"]), (4, 4, 160, 120))
        self.assertEqual((second["x"], second["y"]), (168, 4))
        self.assertEqual((fourth["x"], fourth["y"]), (4, 128))
        width, height, _ = self.png_size(os.path.join(dest, "sprite-001.png"))
        self.assertEqual((width, height), (496, 252))
        for frame in atlas["frames"]:
            self.assertEqual(frame["sheet"], "sprite-001.png")
            self.assertLessEqual(frame["x"] + frame["w"], width)
            self.assertLessEqual(frame["y"] + frame["h"], height)

    def test_extra_frames_continue_on_the_next_sheet(self):
        dest, names, atlas = self.unpack(self.render(frames=6, columns=2, max_rows=1, tile_width=80))
        self.assertIn("sprite-001.png", names)
        self.assertIn("sprite-002.png", names)
        self.assertIn("sprite-003.png", names)
        self.assertEqual(len(atlas["sheets"]), 3)
        self.assertEqual([sheet["count"] for sheet in atlas["sheets"]], [2, 2, 2])
        self.assertEqual(atlas["frames"][2]["sheet"], "sprite-002.png")
        self.assertEqual(atlas["frames"][2]["index"], 2)
        self.assertEqual(atlas["frames"][0]["sheet"], "sprite-001.png")

    def test_silent_video_still_makes_a_sheet(self):
        dest, names, atlas = self.unpack(self.render(self.silent, frames=4, columns=2))
        self.assertIn("sprite-001.png", names)
        self.assertEqual(atlas["count"], 4)
        self.assertTrue(os.path.isfile(os.path.join(dest, "sprite-001.png")))

    def test_odd_dimensions_keep_the_tile_shape(self):
        dest, names, atlas = self.unpack(self.render(self.odd, frames=4, columns=2, tile_width=160))
        self.assertEqual(atlas["count"], 4)
        self.assertEqual(atlas["tile_width"], 160)
        self.assertGreater(atlas["tile_height"], 0)
        width, height, color = self.png_size(os.path.join(dest, "sprite-001.png"))
        self.assertEqual(color, 6)
        self.assertEqual(width, atlas["sheets"][0]["width"])
        self.assertEqual(height, atlas["sheets"][0]["height"])
        self.assertEqual(atlas["frames"][1]["x"], atlas["frames"][0]["x"] + atlas["tile_width"] + atlas["padding"])

    def test_short_video_does_not_invent_extra_frames(self):
        _, _, atlas = self.unpack(self.render(self.short, frames=40, columns=4))
        self.assertEqual(atlas["count"], 2)
        self.assertEqual([frame["time"] for frame in atlas["frames"]], [0.0, 0.041667])

    def test_sparse_video_records_the_timestamp_of_each_sampled_picture(self):
        dest, _, atlas = self.unpack(self.render(self.vfr, frames=3, columns=3, tile_width=32))
        video = subprocess.check_output([FFMPEG, "-v", "error", "-i", self.vfr, "-pix_fmt", "gray",
                                         "-fps_mode", "passthrough", "-f", "rawvideo", "-"])
        sheet = subprocess.check_output([FFMPEG, "-v", "error", "-i", os.path.join(dest, "sprite-001.png"),
                                         "-pix_fmt", "gray", "-f", "rawvideo", "-"])
        source_times = [0.0, 0.2, 0.4, 0.5, 0.6]
        self.assertEqual([frame["time"] for frame in atlas["frames"]], [0.2, 0.4, 0.6])
        for frame in atlas["frames"]:
            index = source_times.index(frame["time"])
            self.assertAlmostEqual(sheet[frame["x"]], video[index * 32 * 32], delta=2)

    def test_archives_are_byte_identical_with_fixed_entry_times(self):
        first = self.render(frames=3)["path"]
        second = self.render(frames=3)["path"]
        self.assertTrue(filecmp.cmp(first, second, shallow=False))
        with zipfile.ZipFile(first) as archive:
            self.assertEqual({item.date_time for item in archive.infolist()}, {(2020, 1, 1, 0, 0, 0)})

    def test_each_sheet_has_a_self_contained_list_of_frame_rectangles(self):
        _, _, atlas = self.unpack(self.render(frames=120, columns=12, tile_width=32, padding=16, max_rows=1))
        self.assertEqual([sheet["count"] for sheet in atlas["sheets"]], [12, 12, 12, 9])
        for sheet in atlas["sheets"]:
            frames = [frame for frame in atlas["frames"] if frame["sheet"] == sheet["name"]]
            self.assertEqual(len(frames), sheet["count"])
            self.assertEqual(len({frame["name"] for frame in frames}), sheet["count"])
            self.assertEqual((frames[0]["x"], frames[0]["y"]), (16, 16))
            for frame in frames:
                self.assertLessEqual(frame["x"] + frame["w"], sheet["width"])
                self.assertLessEqual(frame["y"] + frame["h"], sheet["height"])

    def test_audio_only_input_has_no_picture_to_sample(self):
        self.assertEqual(self.error_code(self.audio), "video.missing-picture")

    def test_contract_describes_archive_output(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(ADAPTER))))
        spec = os.path.join(root, "spec", "capabilities", "video", "frames", "to-sprite-sheet.yaml")
        with open(spec, encoding="utf-8") as stream:
            text = stream.read()
        self.assertIn("type: Archive", text)
        for setting in ("frames", "columns", "tile_width", "padding", "max_rows"):
            self.assertIn(setting + ":", text)

class SpeedRampTests(unittest.TestCase):
    """Speed ramps on a two-second clip with a 440 Hz tone."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.tone = os.path.join(cls.tmp, "tone.mp4")
        cls.silent = os.path.join(cls.tmp, "silent.mp4")
        cls.odd = os.path.join(cls.tmp, "odd.mkv")
        cls.vfr = os.path.join(cls.tmp, "vfr.mp4")
        cls.short = os.path.join(cls.tmp, "short.mp4")
        cls.still = os.path.join(cls.tmp, "still.png")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=2",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=2",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", cls.tone],
                       check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=2",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.silent], check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=321x241:rate=15:duration=1",
                        "-c:v", "mpeg4", cls.odd], check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=2",
                        "-vf", "select='if(lt(t,1),1,not(mod(n,3)))'", "-fps_mode", "vfr",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.vfr], check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=30:duration=0.05",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.short], check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=white:size=64x64", "-frames:v", "1", cls.still],
                       check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, path, settings=None):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": "video.timeline.speed-ramp@1", "settings": settings or {},
            "inputs": {"video": {"path": path, "format": os.path.splitext(path)[1].lstrip(".")}},
            "output_dir": out_dir,
        }}
        env = {**os.environ, "PYTHONUTF8": "1"}
        proc = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=json.dumps(request) + "\n",
                              capture_output=True, text=True, encoding="utf-8", env=env)
        return json.loads(proc.stdout.splitlines()[0])

    def render(self, path=None, **settings):
        reply = self.call(path or self.tone, settings)
        self.assertIn("result", reply, reply)
        return reply["result"]["outputs"]["video"]

    def error_code(self, path, **settings):
        reply = self.call(path, settings)
        self.assertIn("error", reply, reply)
        return reply["error"]["data"]["code"]

    def video_duration(self, path):
        progress = subprocess.check_output([
            FFMPEG, "-v", "error", "-i", path, "-map", "0:v:0", "-progress", "pipe:1", "-f", "null", "-",
        ], text=True)
        return int(re.findall(r"^out_time_us=(\d+)$", progress, re.MULTILINE)[-1]) / 1_000_000

    def samples(self, path):
        data = array.array("h", subprocess.check_output([
            FFMPEG, "-v", "error", "-i", path, "-map", "0:a:0", "-ac", "1", "-ar", "44100", "-f", "s16le", "-",
        ]))
        if sys.byteorder == "big":
            data.byteswap()
        return data

    def pitch(self, segment):
        crossings = sum(1 for i in range(1, len(segment)) if (segment[i - 1] < 0) != (segment[i] < 0))
        return crossings * 44100 / (2 * len(segment))

    def test_bullet_time_makes_the_clip_longer(self):
        video = self.render(preset="bullet-time", strength=0.8)
        self.assertGreater(video["props"]["duration"], 2.3)
        self.assertTrue(video["props"]["has_audio"])

    def test_ramp_up_makes_the_clip_shorter(self):
        video = self.render(preset="ramp-up", strength=0.8)
        self.assertLess(video["props"]["duration"], 1.8)

    def test_ramp_down_makes_the_clip_longer(self):
        video = self.render(preset="ramp-down", strength=0.8)
        self.assertGreater(video["props"]["duration"], 2.2)

    def test_impact_and_flashes_change_the_length(self):
        impact = self.render(preset="impact", strength=1)
        flash_in = self.render(preset="flash-in", strength=1)
        flash_out = self.render(preset="flash-out", strength=1)
        self.assertLess(impact["props"]["duration"], 1.9)
        self.assertLess(flash_in["props"]["duration"], 1.9)
        self.assertAlmostEqual(flash_in["props"]["duration"], flash_out["props"]["duration"], delta=0.2)

    def test_focus_moves_the_slow_moment(self):
        early = self.render(preset="bullet-time", strength=1, focus=0.2)
        late = self.render(preset="bullet-time", strength=1, focus=0.8)
        self.assertGreater(early["props"]["duration"], 2.2)
        self.assertGreater(late["props"]["duration"], 2.2)

    def test_focus_at_either_endpoint_retains_the_slow_key(self):
        for focus in (0, 1):
            for preset, speed in (("bullet-time", 0.15), ("impact", 0.25)):
                with self.subTest(preset=preset, focus=focus):
                    points, easing = speed_ramp.curve(preset, 1, focus, 4, None)
                    self.assertAlmostEqual(speed_ramp.speed_at(points, easing, 4 * focus), speed)
            video = self.render(self.silent, preset="bullet-time", strength=1, focus=focus)
            self.assertGreater(self.video_duration(video["path"]), 2.3)

    def test_zero_strength_preserves_normal_speed(self):
        for preset in speed_ramp.PRESETS:
            if preset != "custom":
                with self.subTest(preset=preset):
                    points, _ = speed_ramp.curve(preset, 0, 0.5, 4, None)
                    self.assertTrue(all(speed == 1 for _, speed in points), points)
        for preset in ("bullet-time", "ramp-down"):
            video = self.render(self.silent, preset=preset, strength=0)
            self.assertAlmostEqual(self.video_duration(video["path"]), 2, delta=0.04)

    def test_custom_half_speed_doubles_the_length_from_a_list_or_json(self):
        keys = [{"t": 0, "speed": 0.5}, {"t": 2, "speed": 0.5}]
        listed = self.render(preset="custom", keyframes=keys)
        text = self.render(preset="custom", keyframes=json.dumps(keys))
        self.assertAlmostEqual(listed["props"]["duration"], 4.0, delta=0.2)
        self.assertAlmostEqual(text["props"]["duration"], listed["props"]["duration"], delta=0.08)

    def test_audio_stays_in_sync_and_keeps_its_pitch(self):
        video = self.render(preset="custom", keyframes=[{"t": 0, "speed": 0.5}, {"t": 2, "speed": 0.5}])
        path = video["path"]
        samples = self.samples(path)
        self.assertAlmostEqual(self.video_duration(path), len(samples) / 44100, delta=0.08)
        self.assertAlmostEqual(self.pitch(samples[35280:101430]), 440, delta=25)

    def test_short_and_extreme_ramps_keep_audible_sound_through_the_tail(self):
        short = os.path.join(self.tmp, "tone-short.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-i", self.tone, "-t", "0.3", "-c:v", "libx264",
                        "-c:a", "aac", short], check=True, capture_output=True)
        for path, duration, speed in [(short, 0.3, 1), (self.tone, 2, 8), (self.tone, 2, 0.1)]:
            with self.subTest(duration=duration, speed=speed):
                result = self.render(path, preset="custom", keyframes=[{"t": 0, "speed": speed},
                                                                        {"t": duration, "speed": speed}])
                samples = self.samples(result["path"])
                self.assertAlmostEqual(len(samples) / 44100, duration / speed, delta=0.05)
                self.assertGreater(max(abs(sample) for sample in samples[-1323:-441]), 1600)
        ramped = self.samples(self.render(short, preset="ramp-up")["path"])
        self.assertGreater(max(abs(sample) for sample in ramped[-1323:-441]), 1600)

    def test_ramp_ends_at_the_picture_when_the_audio_is_longer(self):
        long_audio = os.path.join(self.tmp, "long-audio.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-i", self.silent, "-f", "lavfi", "-i",
                        "sine=frequency=440:sample_rate=44100:duration=4", "-c:v", "copy", "-c:a", "aac",
                        long_audio], check=True, capture_output=True)
        result = self.render(long_audio, preset="ramp-up")
        path = result["path"]
        video_duration = self.video_duration(path)
        self.assertAlmostEqual(video_duration, len(self.samples(path)) / 44100, delta=0.08)
        self.assertLess(video_duration, 2.0)

    def test_silent_video_stays_silent(self):
        video = self.render(self.silent, preset="bullet-time")
        self.assertFalse(video["props"]["has_audio"])
        self.assertGreater(video["props"]["duration"], 2.1)

    def test_preserve_audio_false_drops_sound(self):
        kept = self.render(preset="ramp-up")
        dropped = self.render(preset="ramp-up", preserve_audio=False)
        self.assertTrue(kept["props"]["has_audio"])
        self.assertFalse(dropped["props"]["has_audio"])

    def test_odd_dimensions_become_even(self):
        video = self.render(self.odd, preset="ramp-up")
        self.assertEqual((video["props"]["width"], video["props"]["height"]), (320, 240))

    def test_variable_frame_rate_can_be_evened_out(self):
        video = self.render(self.vfr, preset="bullet-time", fps=30)
        text = subprocess.run([FFMPEG, "-hide_banner", "-i", video["path"]], capture_output=True, text=True).stderr
        self.assertIn("30 fps", text)
        self.assertGreater(video["props"]["duration"], 1.8)

    def test_short_clip_and_still_picture_are_rejected(self):
        self.assertEqual(self.error_code(self.short, preset="impact"), "video.too-short")
        self.assertEqual(self.error_code(self.still, preset="impact"), "video.not-a-video")

    def test_bad_keyframes_and_settings_are_rejected(self):
        self.assertEqual(self.error_code(self.tone, preset="custom"), "video.speed-ramp-keyframes")
        self.assertEqual(self.error_code(self.tone, preset="custom", keyframes=[]), "video.speed-ramp-keyframes")
        self.assertEqual(self.error_code(self.tone, preset="custom",
                                         keyframes=[{"t": 1, "speed": 1}, {"t": 0.2, "speed": 1}]),
                         "video.speed-ramp-keyframes")
        self.assertEqual(self.error_code(self.tone, preset="custom",
                                         keyframes=[{"t": 0, "speed": 20}, {"t": 1, "speed": 1}]),
                         "video.speed-ramp-keyframes")
        self.assertEqual(self.error_code(self.tone, preset="ramp-up",
                                         keyframes=[{"t": 0, "speed": 1}, {"t": 1, "speed": 1}]),
                         "video.speed-ramp-keyframes")
        self.assertEqual(self.error_code(self.tone, preset="custom",
                                         keyframes=[{"t": 0, "speed": True}, {"t": 1, "speed": 1}]),
                         "video.speed-ramp-keyframes")

    def test_contract_lists_presets_and_settings(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(ADAPTER))))
        spec = os.path.join(root, "spec", "capabilities", "video", "timeline", "speed-ramp.yaml")
        with open(spec, encoding="utf-8") as stream:
            text = stream.read()
        for preset in speed_ramp.PRESETS:
            self.assertIn(preset, text)
        for setting in ("strength", "focus", "easing", "keyframes", "fps", "preserve_audio"):
            self.assertIn(setting + ":", text)

class SoundBlueprintTests(unittest.TestCase):
    """A reference video's sound is reverse-engineered into a blueprint, and matched onto another video's mix."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        run = lambda args: subprocess.run([FFMPEG, "-v", "error", "-y", *args], check=True, capture_output=True)
        picture = ["-f", "lavfi", "-i", "testsrc2=s=320x240:r=12:d=6"]
        # louder and warmer: strong low tone, some mids, little highs, short pauses
        warm = "0.55*sin(2*PI*90*t)+0.25*sin(2*PI*700*t)+0.04*sin(2*PI*9000*t)"
        # quieter and brighter: little lows, strong highs
        bright = "0.03*sin(2*PI*90*t)+0.08*sin(2*PI*700*t)+0.22*sin(2*PI*9000*t)"
        gate = "*if(between(t,2.0,2.6)+between(t,4.2,4.7),0,1)"
        cls.reference = os.path.join(cls.tmp, "reference.mp4")
        cls.source = os.path.join(cls.tmp, "source.mp4")
        cls.mono = os.path.join(cls.tmp, "mono.mp4")
        cls.stereo = os.path.join(cls.tmp, "stereo.mp4")
        cls.silent = os.path.join(cls.tmp, "silent.mp4")
        run([*picture, "-f", "lavfi", "-i", f"aevalsrc='({warm}){gate}':s=48000:d=6", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-shortest", cls.reference])
        run([*picture, "-f", "lavfi", "-i", f"aevalsrc='({bright}){gate}':s=48000:d=6", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-shortest", cls.source])
        run([*picture, "-f", "lavfi", "-i", "sine=f=440:d=6", "-af", "volume=0.4", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "1", "-shortest", cls.mono])
        run([*picture, "-f", "lavfi", "-i", "anoisesrc=d=6:c=pink:a=0.4:seed=3", "-f", "lavfi",
             "-i", "anoisesrc=d=6:c=pink:a=0.4:seed=4", "-filter_complex",
             "[1:a][2:a]join=inputs=2:channel_layout=stereo[a]", "-map", "0:v", "-map", "[a]",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", cls.stereo])
        run([*picture, "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.silent])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, capability, inputs, settings=None):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": capability, "settings": settings or {},
            "inputs": {name: {"path": path} for name, path in inputs.items()},
            "output_dir": out_dir,
        }}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=json.dumps(request) + "\n",
                             capture_output=True, text=True, encoding="utf-8").stdout
        return json.loads(out.splitlines()[0])

    def blueprint(self, video):
        reply = self.call("video.analyze.sound-blueprint@1", {"video": video})
        self.assertIn("result", reply, reply)
        path = reply["result"]["outputs"]["blueprint"]["path"]
        with open(path, encoding="utf-8") as stream:
            return path, json.load(stream)

    def matched(self, inputs, settings=None):
        reply = self.call("video.audio.match-mix@1", inputs, settings)
        self.assertIn("result", reply, reply)
        return reply["result"]["outputs"]["video"]

    def probe(self, video):
        text = subprocess.run([FFMPEG, "-hide_banner", "-i", video], capture_output=True, text=True).stderr
        duration = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
        size = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", text)
        seconds = int(duration.group(1)) * 3600 + int(duration.group(2)) * 60 + float(duration.group(3))
        audio = re.search(r"Audio:.*?(\d+) Hz,\s*([^,]+)", text)
        return {"duration": seconds, "width": int(size.group(1)), "height": int(size.group(2)),
                "layout": audio.group(2).strip() if audio else None, "has_audio": audio is not None}

    def video_hash(self, video):
        return subprocess.run([FFMPEG, "-v", "error", "-i", video, "-map", "0:v:0", "-c", "copy", "-f", "md5", "-"],
                              check=True, capture_output=True, text=True).stdout.strip()

    def test_pacing_ignores_silence_markers_in_metadata(self):
        import sound_mix

        for source, expected in (("sine=d=1", 0), ("anullsrc=d=1", 1)):
            with self.subTest(source=source):
                path = os.path.join(self.tmp, "tagged.wav")
                subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", source,
                                "-metadata", "comment=silence_start: 0", path], check=True)
                pace = sound_mix.pacing(FFMPEG, path, 1, None)
                self.assertEqual(pace["silence_segments"], expected)
                self.assertEqual(pace["silence_ratio"], expected)

    def test_blueprint_has_the_expected_schema_and_sane_ranges(self):
        path, data = self.blueprint(self.reference)
        self.assertEqual(os.path.basename(path), "sound-blueprint.json")
        self.assertEqual(data["kind"], "sound-blueprint")
        self.assertEqual(data["version"], 1)
        loud = data["loudness"]
        for key in ("lufs", "true_peak_db", "lra", "rms_db", "crest_db"):
            self.assertIn(key, loud)
            self.assertIsInstance(loud[key], (int, float), key)
        self.assertTrue(-70 < loud["lufs"] < 0, loud)
        self.assertTrue(-70 < loud["rms_db"] < 0, loud)
        self.assertLessEqual(loud["true_peak_db"], 3)
        self.assertGreaterEqual(loud["crest_db"], 0)
        self.assertGreaterEqual(loud["lra"], 0)
        spec = data["spectrum"]
        for key in ("low_db", "mid_db", "high_db", "tilt_db"):
            self.assertTrue(-121 <= spec[key] <= 6, (key, spec[key]))
        self.assertAlmostEqual(spec["tilt_db"], spec["high_db"] - spec["low_db"], places=2)
        pace = data["pacing"]
        self.assertGreater(pace["silence_segments"], 0)
        self.assertTrue(0 < pace["silence_ratio"] < 1)
        self.assertAlmostEqual(pace["silence_ratio"] + pace["active_ratio"], 1.0, places=3)
        self.assertGreater(pace["average_pause_seconds"], 0.2)
        self.assertIn(pace["style"], ("continuous", "steady", "paced", "sparse"))
        self.assertEqual(data["stereo"]["channels"], 1)
        self.assertEqual(data["stereo"]["layout"], "mono")
        for key in ("loudness_class", "tone", "dynamics", "pacing"):
            self.assertIsInstance(data["profile"][key], str)

    def test_blueprint_tells_a_warm_loud_mix_from_a_bright_quiet_one(self):
        _, warm = self.blueprint(self.reference)
        _, bright = self.blueprint(self.source)
        self.assertGreater(warm["loudness"]["lufs"], bright["loudness"]["lufs"] + 3)
        self.assertGreater(warm["spectrum"]["low_db"] - warm["spectrum"]["high_db"],
                           bright["spectrum"]["low_db"] - bright["spectrum"]["high_db"] + 6)
        self.assertEqual(warm["profile"]["tone"], "warm")
        self.assertEqual(bright["profile"]["tone"], "bright")

    def test_match_moves_loudness_and_tone_toward_the_reference(self):
        _, before = self.blueprint(self.source)
        _, want = self.blueprint(self.reference)
        out = self.matched({"video": self.source, "reference": self.reference})
        _, after = self.blueprint(out["path"])
        self.assertLess(abs(after["loudness"]["lufs"] - want["loudness"]["lufs"]),
                        0.5 * abs(before["loudness"]["lufs"] - want["loudness"]["lufs"]))
        gap = lambda d: (d["spectrum"]["low_db"] - d["spectrum"]["high_db"])
        self.assertLess(abs(gap(after) - gap(want)), abs(gap(before) - gap(want)) - 6)
        self.assertLessEqual(after["loudness"]["true_peak_db"], 0.0)

    def test_strength_scales_how_far_the_mix_moves(self):
        _, before = self.blueprint(self.source)
        _, want = self.blueprint(self.reference)
        zero = self.matched({"video": self.source, "reference": self.reference}, {"strength": 0})
        full = self.matched({"video": self.source, "reference": self.reference}, {"strength": 1})
        _, unchanged = self.blueprint(zero["path"])
        _, moved = self.blueprint(full["path"])
        self.assertLess(abs(unchanged["loudness"]["lufs"] - before["loudness"]["lufs"]), 0.2)
        self.assertLess(abs(unchanged["spectrum"]["tilt_db"] - before["spectrum"]["tilt_db"]), 0.2)
        self.assertLess(abs(moved["loudness"]["lufs"] - want["loudness"]["lufs"]),
                        abs(before["loudness"]["lufs"] - want["loudness"]["lufs"]) * 0.4)

    def test_match_accepts_a_saved_blueprint(self):
        path, _ = self.blueprint(self.reference)
        by_video = self.matched({"video": self.source, "reference": self.reference})
        by_input = self.matched({"video": self.source, "blueprint": path})
        by_reference = self.matched({"video": self.source, "reference": path})
        _, a = self.blueprint(by_video["path"])
        for other in (by_input, by_reference):
            _, b = self.blueprint(other["path"])
            self.assertAlmostEqual(a["loudness"]["lufs"], b["loudness"]["lufs"], delta=0.2)
            self.assertAlmostEqual(a["spectrum"]["tilt_db"], b["spectrum"]["tilt_db"], delta=0.3)

    def test_match_keeps_the_picture_duration_and_size(self):
        out = self.matched({"video": self.source, "reference": self.reference})
        before, after = self.probe(self.source), self.probe(out["path"])
        self.assertEqual((before["width"], before["height"]), (after["width"], after["height"]))
        self.assertAlmostEqual(before["duration"], after["duration"], delta=0.1)
        self.assertEqual(self.video_hash(self.source), self.video_hash(out["path"]))
        self.assertTrue(after["has_audio"])
        self.assertAlmostEqual(out["props"]["duration"], before["duration"], delta=0.1)

    def test_missing_audio_is_reported_clearly(self):
        for capability, inputs in (
            ("video.analyze.sound-blueprint@1", {"video": self.silent}),
            ("video.audio.match-mix@1", {"video": self.silent, "reference": self.reference}),
            ("video.audio.match-mix@1", {"video": self.source, "reference": self.silent}),
        ):
            reply = self.call(capability, inputs)
            self.assertIn("error", reply, reply)
            self.assertEqual(reply["error"]["data"]["code"], "video.sound-no-audio", reply)
            self.assertIn("no audio stream", reply["error"]["message"])
        reply = self.call("video.audio.match-mix@1", {"video": self.source})
        self.assertEqual(reply["error"]["data"]["code"], "video.sound-reference-missing", reply)

    def test_mono_and_stereo_inputs_keep_their_layout(self):
        _, mono = self.blueprint(self.mono)
        _, stereo = self.blueprint(self.stereo)
        self.assertEqual(mono["stereo"]["layout"], "mono")
        self.assertIsNone(mono["stereo"]["correlation"])
        self.assertEqual(stereo["stereo"]["layout"], "stereo")
        self.assertEqual(stereo["stereo"]["channels"], 2)
        self.assertTrue(-1 <= stereo["stereo"]["correlation"] <= 1)
        self.assertLess(stereo["stereo"]["correlation"], 0.5)
        self.assertIsNotNone(stereo["stereo"]["side_to_mid_db"])
        for video in (self.mono, self.stereo):
            out = self.matched({"video": video, "reference": self.reference})
            self.assertEqual(self.probe(out["path"])["layout"], self.probe(video)["layout"])

    def test_blueprint_is_repeatable(self):
        first, _ = self.blueprint(self.stereo)
        second, _ = self.blueprint(self.stereo)
        self.assertTrue(filecmp.cmp(first, second, shallow=False))

class CameraMoveTests(unittest.TestCase):
    """Directed camera moves on a black clip with one white square in the middle."""

    WIDTH, HEIGHT = 320, 240

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.marker = os.path.join(cls.tmp, "marker.mp4")
        cls.silent = os.path.join(cls.tmp, "silent.mp4")
        cls.still = os.path.join(cls.tmp, "still.png")
        cls.odd = os.path.join(cls.tmp, "odd.mkv")
        cls.small = os.path.join(cls.tmp, "small.mp4")
        cls.vfr = os.path.join(cls.tmp, "vfr.mp4")
        draw = "drawbox=x=140:y=100:w=40:h=40:color=white:t=fill"
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"color=black:size={cls.WIDTH}x{cls.HEIGHT}:rate=15:duration=2",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-vf", draw,
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", cls.marker],
                       check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"color=black:size={cls.WIDTH}x{cls.HEIGHT}:rate=15:duration=2", "-vf", draw,
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.silent], check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"color=black:size={cls.WIDTH}x{cls.HEIGHT}", "-vf", draw, "-frames:v", "1", cls.still],
                       check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:size=321x241:rate=15:duration=1",
                        "-vf", draw, "-c:v", "mpeg4", cls.odd], check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=white:size=24x24:rate=10:duration=1",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.small], check=True, capture_output=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=2",
                        "-vf", "select='if(lt(t,1),1,not(mod(n,3)))'", "-fps_mode", "vfr",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.vfr], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, path, settings=None, port="video"):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": f"{port}.effects.camera-move@1", "settings": settings or {},
            "inputs": {port: {"path": path, "format": os.path.splitext(path)[1].lstrip(".")}},
            "output_dir": out_dir,
        }}
        env = {**os.environ, "PYTHONUTF8": "1"}
        proc = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=json.dumps(request) + "\n",
                              capture_output=True, text=True, encoding="utf-8", env=env)
        return json.loads(proc.stdout.splitlines()[0])

    def render(self, path=None, *, port="video", **settings):
        reply = self.call(path or self.marker, settings, port=port)
        self.assertIn("result", reply, reply)
        return reply["result"]["outputs"]["video"]

    def error_code(self, path, **settings):
        reply = self.call(path, settings)
        self.assertIn("error", reply, reply)
        return reply["error"]["data"]["code"]

    def frames(self, path, width=None, height=None):
        width = width or self.WIDTH
        height = height or self.HEIGHT
        raw = subprocess.check_output([FFMPEG, "-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        size = width * height
        return [raw[i * size:(i + 1) * size] for i in range(len(raw) // size)]

    def blob(self, frame, width=None, height=None):
        width = width or self.WIDTH
        height = height or self.HEIGHT
        xs, ys = [], []
        for y in range(height):
            row = frame[y * width:(y + 1) * width]
            for x in range(width):
                if row[x] > 180:
                    xs.append(x)
                    ys.append(y)
        if not xs:
            return None
        return {
            "w": max(xs) - min(xs) + 1,
            "h": max(ys) - min(ys) + 1,
            "cx": (min(xs) + max(xs)) / 2,
            "cy": (min(ys) + max(ys)) / 2,
        }

    def streams(self, path):
        text = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True, text=True).stderr
        return text

    def test_crash_zoom_in_enlarges_the_middle_and_stays_centred(self):
        video = self.render(preset="crash-zoom-in", strength=1)
        frames = self.frames(video["path"])
        first, last = self.blob(frames[0]), self.blob(frames[-1])
        self.assertAlmostEqual(first["w"], 40, delta=4)
        self.assertGreater(last["w"], first["w"] * 1.6)
        self.assertAlmostEqual(last["cx"], self.WIDTH / 2, delta=4)
        self.assertAlmostEqual(last["cy"], self.HEIGHT / 2, delta=4)
        self.assertEqual((video["props"]["width"], video["props"]["height"]), (self.WIDTH, self.HEIGHT))

    def test_crash_zoom_out_starts_close_and_ends_wide(self):
        frames = self.frames(self.render(preset="crash-zoom-out", strength=1)["path"])
        first, last = self.blob(frames[0]), self.blob(frames[-1])
        self.assertGreater(first["w"], last["w"] * 1.6)
        self.assertAlmostEqual(last["w"], 40, delta=4)

    def test_dolly_in_is_gentler_than_crash_zoom(self):
        dolly = self.frames(self.render(preset="dolly-in", strength=1)["path"])
        crash = self.frames(self.render(preset="crash-zoom-in", strength=1)["path"])
        self.assertGreater(self.blob(dolly[-1])["w"], self.blob(dolly[0])["w"] + 8)
        self.assertLess(self.blob(dolly[-1])["w"], self.blob(crash[-1])["w"])

    def test_punch_in_reaches_its_zoom_early_and_holds(self):
        frames = self.frames(self.render(preset="punch-in", strength=1)["path"])
        mid, last = self.blob(frames[len(frames) // 2]), self.blob(frames[-1])
        self.assertGreater(mid["w"], 52)
        self.assertAlmostEqual(mid["w"], last["w"], delta=3)

    def test_whip_and_pan_move_the_view_sideways(self):
        right = self.frames(self.render(preset="whip-pan-right", strength=1)["path"])
        left = self.frames(self.render(preset="pan-left", strength=1)["path"])
        self.assertGreater(self.blob(right[0])["cx"], self.blob(right[-1])["cx"] + 40)
        self.assertLess(self.blob(left[0])["cx"], self.blob(left[-1])["cx"] - 30)
        self.assertAlmostEqual(self.blob(right[0])["cy"], self.blob(right[-1])["cy"], delta=3)

    def test_tilt_moves_the_view_vertically(self):
        up = self.frames(self.render(preset="tilt-up", strength=1)["path"])
        down = self.frames(self.render(preset="tilt-down", strength=1)["path"])
        self.assertLess(self.blob(up[0])["cy"], self.blob(up[-1])["cy"] - 25)
        self.assertGreater(self.blob(down[0])["cy"], self.blob(down[-1])["cy"] + 25)

    def test_handheld_drifts_without_leaving_the_picture(self):
        frames = self.frames(self.render(preset="handheld", strength=1)["path"])
        centres = [self.blob(frame) for frame in frames]
        self.assertTrue(all(centres))
        xs = [c["cx"] for c in centres]
        ys = [c["cy"] for c in centres]
        self.assertGreater(max(xs) - min(xs), 3)
        self.assertGreater(max(ys) - min(ys), 3)
        self.assertLess(max(xs) - min(xs), 40)

    def test_dutch_angle_rotates_the_square_and_keeps_corners_filled(self):
        frames = self.frames(self.render(preset="dutch-angle", strength=1)["path"])
        first, last = self.blob(frames[0]), self.blob(frames[-1])
        self.assertAlmostEqual(first["w"], first["h"], delta=3)
        self.assertGreater(last["w"], first["w"] + 6)
        # a rotated square has dark corners inside its bounding box
        width, height = self.WIDTH, self.HEIGHT
        frame = frames[-1]
        xs, ys = [], []
        for y in range(height):
            for x in range(width):
                if frame[y * width + x] > 180:
                    xs.append(x); ys.append(y)
        corner = frame[min(ys) * width + min(xs)]
        self.assertLess(corner, 80)

    def test_fisheye_changes_the_picture_and_fills_the_frame(self):
        plain = self.frames(self.marker)
        fish = self.frames(self.render(preset="fisheye", strength=1)["path"])
        self.assertGreater(self.blob(fish[0])["w"], self.blob(plain[0])["w"] + 4)
        for width, height in [(160, 90), (90, 160)]:
            with self.subTest(width=width, height=height):
                bright = os.path.join(self.tmp, f"white-{width}.mp4")
                subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                                f"color=white:size={width}x{height}:rate=10:duration=0.5",
                                "-c:v", "libx264", bright], check=True, capture_output=True)
                frame = self.frames(self.render(bright, preset="fisheye", strength=1)["path"], width, height)[-1]
                self.assertGreater(min(frame), 240)

    def test_fisheye_easing_changes_when_the_picture_bends(self):
        # An off-centre marker moves inward as the lens distortion increases.
        still = os.path.join(self.tmp, "off-centre.png")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=black:size=320x240,drawbox=x=245:y=110:w=16:h=20:color=white:t=fill",
                        "-frames:v", "1", still], check=True)
        centres = {}
        for easing in ("ease-in", "ease-out"):
            video = self.render(still, port="image", preset="fisheye", strength=0.8, duration=1, fps=10, easing=easing)
            centres[easing] = [self.blob(frame)["cx"] for frame in self.frames(video["path"])]
        self.assertAlmostEqual(centres["ease-in"][0], centres["ease-out"][0], delta=1)
        self.assertGreater(centres["ease-in"][5], centres["ease-out"][5] + 2)
        self.assertGreater(centres["ease-in"][0], centres["ease-in"][-1] + 4)

    def test_full_camera_path_fits_the_windows_command_line(self):
        from unittest.mock import patch
        import adapter

        keys = [{"t": 2 * i / 63, "x": 0.48 + i / 1400, "y": 0.46 + i / 1100,
                 "zoom": 1.1 + i / 100, "rotation": 7 * i / 63} for i in range(64)]
        settings = {"preset": "custom-path", "keyframes": keys, "fps": 10}
        with patch.object(adapter, "_run", wraps=adapter._run) as run:
            video = adapter.video_effects_camera_move(self.silent, settings, self.tmp)["video"]
        command = subprocess.list2cmdline([FFMPEG, "-hide_banner", "-y", "-nostdin", *run.call_args.args[0]])
        self.assertLess(len(command), 32767)
        frames = self.frames(video["path"])
        self.assertEqual(len(frames), 20)
        self.assertGreater(self.blob(frames[-1])["w"], self.blob(frames[0])["w"] + 12)

    def test_custom_path_follows_zoom_and_look_at_keyframes(self):
        keys = [{"t": 0, "zoom": 1, "x": 0.5}, {"t": 2, "zoom": 2, "x": 0.7}]
        frames = self.frames(self.render(preset="custom-path", keyframes=keys, easing="linear")["path"])
        first, last = self.blob(frames[0]), self.blob(frames[-1])
        self.assertAlmostEqual(first["w"], 40, delta=4)
        self.assertGreater(last["w"], 65)
        self.assertLess(last["cx"], first["cx"] - 40)
        as_text = self.frames(self.render(preset="custom-path", keyframes=json.dumps(keys), easing="linear")["path"])
        self.assertEqual(len(as_text), len(frames))

    def test_still_picture_becomes_a_clip_of_the_requested_length(self):
        video = self.render(self.still, port="image", preset="dolly-in", duration=2, fps=24)
        self.assertAlmostEqual(video["props"]["duration"], 2, delta=0.15)
        self.assertFalse(video["props"]["has_audio"])
        frames = self.frames(video["path"])
        self.assertGreater(len(frames), 40)
        self.assertGreater(self.blob(frames[-1])["w"], self.blob(frames[0])["w"] + 4)

    def test_single_frame_gif_and_avif_are_held_at_the_requested_rate(self):
        for fmt, codec in [("gif", "gif"), ("avif", "libaom-av1")]:
            with self.subTest(format=fmt):
                still = os.path.join(self.tmp, f"single.{fmt}")
                subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=white:size=80x64",
                                "-frames:v", "1", "-c:v", codec, still], check=True, capture_output=True)
                video = self.render(still, port="image", duration=0.75, fps=20)
                self.assertAlmostEqual(video["props"]["duration"], 0.75, delta=0.03)
                self.assertEqual(len(self.frames(video["path"], 80, 64)), 15)

    def test_animated_gif_keeps_its_own_length(self):
        animated = os.path.join(self.tmp, "animated.gif")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=80x64:r=10:d=0.5",
                        animated], check=True, capture_output=True)
        video = self.render(animated, port="image", duration=2, fps=10)
        self.assertEqual(len(self.frames(video["path"], 80, 64)), 5)

    def test_silent_video_stays_silent_and_audio_can_be_dropped(self):
        silent = self.render(self.silent, preset="dolly-in")
        self.assertFalse(silent["props"]["has_audio"])
        kept = self.render(preset="dolly-in")
        self.assertTrue(kept["props"]["has_audio"])
        dropped = self.render(preset="dolly-in", preserve_audio=False)
        self.assertFalse(dropped["props"]["has_audio"])

    def test_odd_dimensions_become_even(self):
        video = self.render(self.odd, preset="dolly-in")
        self.assertEqual(video["props"]["width"] % 2, 0)
        self.assertEqual(video["props"]["height"] % 2, 0)
        self.assertEqual((video["props"]["width"], video["props"]["height"]), (320, 240))

    def test_variable_frame_rate_is_evened_out(self):
        video = self.render(self.vfr, preset="dolly-in", fps=30)
        text = self.streams(video["path"])
        self.assertIn("30 fps", text)
        self.assertAlmostEqual(video["props"]["duration"], 1.8, delta=0.25)

    def test_invalid_settings_return_clear_errors(self):
        self.assertEqual(self.error_code(self.marker, preset="custom-path"), "video.camera-keyframes")
        self.assertEqual(self.error_code(self.marker, preset="custom-path", keyframes=[]), "video.camera-keyframes")
        self.assertEqual(self.error_code(self.marker, preset="custom-path",
                                         keyframes=[{"t": 2}, {"t": 1}]), "video.camera-keyframes")
        self.assertEqual(self.error_code(self.marker, preset="dolly-in",
                                         keyframes=[{"t": 0}, {"t": 1}]), "video.camera-keyframes")
        self.assertEqual(self.error_code(self.small, preset="dolly-in"), "video.picture-too-small")
        audio = os.path.join(self.tmp, "tone.wav")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", audio],
                       check=True, capture_output=True)
        self.assertEqual(self.error_code(audio), "video.missing-picture")

    def test_contract_lists_every_preset_and_setting(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(ADAPTER))))
        for port in ("video", "image"):
            spec = os.path.join(root, "spec", "capabilities", port, "effects", "camera-move.yaml")
            with open(spec, encoding="utf-8") as stream:
                text = stream.read()
            self.assertIn(f"type: {port.title()}", text)
            for preset in camera_move.PRESETS:
                self.assertIn(preset, text)
            for setting in ("strength", "easing", "fps", "keyframes"):
                self.assertIn(setting + ":", text)


class AssDrawingTests(unittest.TestCase):
    def test_the_shapes_drawn_in_an_ass_file_are_not_shown_as_words(self):
        line = "Dialogue: 0,0:00:0{0}.00,0:00:0{0}.90,Default,,0,0,0,,{1}\n"
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "signs.ass")
            with open(path, "w", encoding="utf-8") as f:
                f.write("[Script Info]\nScriptType: v4.00+\n\n[Events]\n"
                        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                        + line.format(1, "{\\p1}m 0 0 l 100 0 100 40 0 40{\\p0}")
                        + line.format(2, "{\\an8\\pos(10,10)\\p4}m 0 0 l 9 9{\\p0}Shop, open")
                        + line.format(3, "Plain, with commas"))
            for fmt in ("srt", "vtt"):
                made = adapter.video_subtitle_convert(path, {"format": fmt}, tempfile.mkdtemp(dir=folder))["subtitle"]
                with open(made["path"], encoding="utf-8") as f:
                    text = f.read()
                self.assertNotIn("m 0 0", text, fmt)
                self.assertEqual(text.count("-->"), 2, text)        # the line that was only a drawing is gone
                self.assertIn("Shop, open", text)
                self.assertIn("Plain, with commas", text)
            made = adapter.video_subtitle_convert(path, {"format": "ass"}, tempfile.mkdtemp(dir=folder))["subtitle"]
            with open(made["path"], encoding="utf-8") as f:
                self.assertEqual(f.read().count("m 0 0"), 2)        # ASS can draw them, so they stay


class SubtitleClockTests(unittest.TestCase):
    def test_shift_preserves_indentation_and_byte_order_mark(self):
        for prefix in ["\u00a0", "\u2003", " \ufeff", "\ufeff  ", "\t"]:
            with self.subTest(prefix=prefix):
                line = prefix + "00:01.500 --> 00:02.500"
                self.assertEqual(subtitle_sync.read_cues(line), [(1.5, 2.5)])
                self.assertEqual(subtitle_sync.shift_text(line, 1, 2), prefix + "00:03.500 --> 00:04.500")

    def test_timing_example_in_caption_is_not_a_cue(self):
        caption = "Example: 00:10.000 --> 00:20.000"
        text = "WEBVTT\n\n00:01.000 --> 00:02.000 align:start\n" + caption
        self.assertEqual(subtitle_sync.read_cues(text), [(1, 2)])
        self.assertEqual(subtitle_sync.shift_text(text, 1, 2),
                         "WEBVTT\n\n00:03.000 --> 00:04.000 align:start\n" + caption)

    def test_ass_dialogue_with_an_arrow_moves_only_its_event_times(self):
        line = "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,10:00.000 --> 20:00.000"
        self.assertEqual(subtitle_sync.read_cues(line), [(1, 2)])
        self.assertEqual(subtitle_sync.shift_text(line, 1, 1),
                         line.replace("01.00,0:00:02.00", "02.00,0:00:03.00"))


class SubtitleSyncTests(unittest.TestCase):
    """Captions that arrive late, early, or drift are put back on the speech."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.talk = os.path.join(cls.tmp, "talk.mp4")
        gate = "if(between(t,1,2.5)+between(t,3.5,5)+between(t,6,7.5),1,0)"
        subprocess.run([
            FFMPEG, "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=160x120:r=15:d=9",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=9",
            "-filter_complex", f"[1:a]volume='{gate}':eval=frame[a]",
            "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", cls.talk,
        ], check=True, capture_output=True)
        cls.silent = os.path.join(cls.tmp, "silent.mp4")
        subprocess.run([
            FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=160x120:r=15:d=2",
            "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.silent,
        ], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True, text=True,
                             encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def sync(self, subtitle, settings=None, video=None):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        video = video or self.talk
        return self.call({"method": "invoke", "params": {
            "capability": "video.subtitle.sync@1",
            "settings": settings or {},
            "inputs": {
                "subtitle": {"path": subtitle, "format": os.path.splitext(subtitle)[1].lstrip(".")},
                "video": {"path": video, "format": "mp4"},
            },
            "output_dir": out_dir,
        }})[0]

    def write(self, name, text):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return path

    def cues(self, path):
        with open(path, encoding="utf-8") as f:
            return subtitle_sync.read_cues(f.read())

    def result_path(self, reply):
        self.assertIn("result", reply, reply)
        return reply["result"]["outputs"]["subtitle"]["path"]

    def test_late_audio_does_not_lose_leading_silence(self):
        late = os.path.join(self.tmp, "delayed-speech.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-i", self.talk, "-itsoffset", "1", "-i", self.talk,
                        "-map", "0:v", "-map", "1:a", "-c", "copy", late], check=True, capture_output=True)
        text = self.write("exact.srt", "1\n00:00:02,000 --> 00:00:03,500\nOne\n\n"
                         "2\n00:00:04,500 --> 00:00:06,000\nTwo\n\n"
                         "3\n00:00:07,000 --> 00:00:08,500\nThree\n")
        got = self.cues(self.result_path(self.sync(text, video=late)))
        self.assertAlmostEqual(got[0][0], 2, delta=0.15)

    def test_late_captions_move_back_onto_the_speech(self):
        srt = self.write("late.srt", (
            "1\n00:00:02,200 --> 00:00:03,700\nHello <i>there</i>\n\n"
            "2\n00:00:04,700 --> 00:00:06,200\nSecond line\n\n"
            "3\n00:00:07,200 --> 00:00:08,700\nThird line\n"
        ))
        path = self.result_path(self.sync(srt))
        got = self.cues(path)
        expected = [(1.0, 2.5), (3.5, 5.0), (6.0, 7.5)]
        self.assertEqual(len(got), 3)
        for (start, end), (want_start, want_end) in zip(got, expected):
            self.assertAlmostEqual(start, want_start, delta=0.12)
            self.assertAlmostEqual(end, want_end, delta=0.12)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("Hello <i>there</i>", text)
        self.assertIn("Third line", text)

    def test_early_captions_move_forward_onto_the_speech(self):
        srt = self.write("early.srt", (
            "1\n00:00:00,200 --> 00:00:01,700\nOne\n\n"
            "2\n00:00:02,700 --> 00:00:04,200\nTwo\n\n"
            "3\n00:00:05,200 --> 00:00:06,700\nThree\n"
        ))
        got = self.cues(self.result_path(self.sync(srt)))
        expected = [(1.0, 2.5), (3.5, 5.0), (6.0, 7.5)]
        for (start, end), (want_start, want_end) in zip(got, expected):
            self.assertAlmostEqual(start, want_start, delta=0.12)
            self.assertAlmostEqual(end, want_end, delta=0.12)

    def test_captions_already_on_the_speech_stay_put(self):
        original = (
            "1\n00:00:01,000 --> 00:00:02,500\nOne\n\n"
            "2\n00:00:03,500 --> 00:00:05,000\nTwo\n\n"
            "3\n00:00:06,000 --> 00:00:07,500\nThree\n"
        )
        srt = self.write("aligned.srt", original)
        path = self.result_path(self.sync(srt))
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), original)

    def test_frame_rate_drift_is_corrected(self):
        scale = 25 / 24
        def stamp(seconds):
            millis = int(round(seconds * 1000))
            hours, millis = divmod(millis, 3600000)
            minutes, millis = divmod(millis, 60000)
            secs, millis = divmod(millis, 1000)
            return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"
        spans = [(1.0, 2.5), (3.5, 5.0), (6.0, 7.5)]
        body = []
        for i, (start, end) in enumerate(spans, 1):
            body.append(f"{i}\n{stamp(start * scale)} --> {stamp(end * scale)}\nLine {i}\n")
        srt = self.write("drift.srt", "\n".join(body))
        got = self.cues(self.result_path(self.sync(srt)))
        for (start, end), (want_start, want_end) in zip(got, spans):
            self.assertAlmostEqual(start, want_start, delta=0.15)
            self.assertAlmostEqual(end, want_end, delta=0.15)

    def test_webvtt_keeps_its_header_and_dot_timestamps(self):
        vtt = self.write("late.vtt", (
            "WEBVTT\n\n"
            "00:00:02.200 --> 00:00:03.700\nHello\n\n"
            "00:00:04.700 --> 00:00:06.200\nAgain\n\n"
            "00:00:07.200 --> 00:00:08.700\nLast\n"
        ))
        path = self.result_path(self.sync(vtt))
        self.assertTrue(path.endswith(".vtt"))
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertTrue(text.startswith("WEBVTT"))
        self.assertIn(".", text.split("-->")[0])
        self.assertNotIn(",", text)
        got = self.cues(path)
        self.assertAlmostEqual(got[0][0], 1.0, delta=0.12)

    def test_two_runs_write_the_same_bytes(self):
        srt = self.write("same.srt", (
            "1\n00:00:02,200 --> 00:00:03,700\nHello\n\n"
            "2\n00:00:04,700 --> 00:00:06,200\nAgain\n\n"
            "3\n00:00:07,200 --> 00:00:08,700\nLast\n"
        ))
        first = self.result_path(self.sync(srt))
        second = self.result_path(self.sync(srt))
        self.assertTrue(filecmp.cmp(first, second, shallow=False))

    def test_a_video_without_sound_is_refused(self):
        srt = self.write("any.srt", "1\n00:00:00,000 --> 00:00:01,000\nHi\n")
        reply = self.sync(srt, video=self.silent)
        self.assertIn("error", reply, reply)
        self.assertIn("no sound", reply["error"]["message"])

    def test_a_subtitle_file_without_captions_is_refused(self):
        srt = self.write("empty.srt", "\n")
        reply = self.sync(srt)
        self.assertIn("error", reply, reply)
        self.assertIn("no captions", reply["error"]["message"])



class AutoClipTests(unittest.TestCase):
    """Long spoken videos are scanned for the best clip windows, and raw footage is edited into a tight clip."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        run = lambda args: subprocess.run([FFMPEG, "-v", "error", "-y", *args], check=True, capture_output=True)
        picture = ["-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=60"]
        # three spoken stretches: loud (2 to 20), quiet (23 to 41), medium (44 to 57), with pauses between
        voice = ("0.5*sin(2*PI*300*t)*if(between(t,2,20),1,0)"
                 "+0.08*sin(2*PI*300*t)*if(between(t,23,41),1,0)"
                 "+0.3*sin(2*PI*300*t)*if(between(t,44,57),1,0)")
        cls.talk = os.path.join(cls.tmp, "talk.mp4")
        cls.no_audio = os.path.join(cls.tmp, "no-audio.mp4")
        cls.silent = os.path.join(cls.tmp, "silent.mp4")
        run([*picture, "-f", "lavfi", "-i", f"aevalsrc='{voice}':s=48000:d=60", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-shortest", cls.talk])
        run(["-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=20", "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.no_audio])
        run(["-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=10", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
             "-t", "10", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", cls.silent])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, capability, video, settings=None):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        request = {"jsonrpc": "2.0", "id": 1, "method": "invoke", "params": {
            "capability": capability, "settings": settings or {},
            "inputs": {"video": {"path": video}},
            "output_dir": out_dir,
        }}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=json.dumps(request) + "\n",
                             capture_output=True, text=True, encoding="utf-8").stdout
        return json.loads(out.splitlines()[0])

    def found(self, settings=None):
        reply = self.call("video.analyze.find-clips@1", self.talk, settings)
        self.assertIn("result", reply, reply)
        path = reply["result"]["outputs"]["clips"]["path"]
        with open(path, encoding="utf-8") as stream:
            return path, json.load(stream)

    def edited(self, video, settings=None):
        reply = self.call("video.timeline.auto-clip@1", video, settings)
        self.assertIn("result", reply, reply)
        return reply["result"]["outputs"]["video"]

    def probe(self, video):
        text = subprocess.run([FFMPEG, "-hide_banner", "-i", video], capture_output=True, text=True).stderr
        duration = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
        size = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", text)
        seconds = int(duration.group(1)) * 3600 + int(duration.group(2)) * 60 + float(duration.group(3))
        return {"duration": seconds, "width": int(size.group(1)), "height": int(size.group(2)),
                "has_video": "Video:" in text, "has_audio": "Audio:" in text}

    def loudness(self, video):
        text = subprocess.run([FFMPEG, "-hide_banner", "-nostats", "-i", video, "-af", "ebur128=peak=true",
                               "-f", "null", "-"], capture_output=True, text=True).stderr
        summary = text[text.rfind("Summary:"):]
        integrated = float(re.search(r"I:\s*(-?[\d.]+)", summary).group(1))
        peak = float(re.search(r"Peak:\s*(-?[\d.]+)", summary).group(1))
        return integrated, peak

    def test_find_clips_ranks_the_louder_burst_first_and_snaps_to_pauses(self):
        path, data = self.found({"min_duration": 10})
        self.assertEqual(os.path.basename(path), "clips.json")
        self.assertAlmostEqual(data["source_duration"], 60.0, delta=0.1)
        self.assertGreaterEqual(data["silence"]["pause_count"], 3)
        self.assertTrue(0 < data["speech"]["speech_ratio"] < 1)
        clips = data["clips"]
        self.assertGreaterEqual(len(clips), 3)
        self.assertEqual([c["rank"] for c in clips], list(range(1, len(clips) + 1)))
        for clip in clips:
            for key in ("rank", "start", "end", "duration", "score", "peak_db", "speech_ratio", "reason"):
                self.assertIn(key, clip)
            self.assertTrue(0 <= clip["score"] <= 100)
            self.assertAlmostEqual(clip["duration"], clip["end"] - clip["start"], delta=0.01)
            self.assertGreaterEqual(clip["duration"], 10 - 0.05)
            self.assertLessEqual(clip["duration"], 60 + 0.05)
        scores = [c["score"] for c in clips]
        self.assertEqual(scores, sorted(scores, reverse=True))
        loud = [c for c in clips if c["start"] < 10]
        quiet = [c for c in clips if 21 < c["start"] < 30]
        self.assertTrue(loud and quiet, clips)
        self.assertLess(loud[0]["rank"], quiet[0]["rank"])
        self.assertGreater(loud[0]["peak_db"], quiet[0]["peak_db"] + 6)
        # edges land inside the pauses around the loud stretch (0 to 2, and 20 to 23)
        self.assertTrue(0.0 <= loud[0]["start"] <= 2.0, loud[0])
        self.assertTrue(20.0 <= loud[0]["end"] <= 23.0, loud[0])
        self.assertTrue(20.0 <= quiet[0]["start"] <= 23.0, quiet[0])
        self.assertTrue(41.0 <= quiet[0]["end"] <= 44.0, quiet[0])

    def test_auto_clip_keeps_the_shape_of_widescreen_tape(self):
        """HDV and DV store a wide picture in fewer or more pixels than players show."""
        for stored, pixels in (("1280x360", "1/2"), ("480x360", "4/3")):
            tape = os.path.join(self.tmp, stored + ".mp4")
            subprocess.run([FFMPEG, "-v", "error", "-y", "-i", self.talk, "-t", "26", "-vf", f"scale={stored.replace('x', ':')},setsar={pixels}",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "copy", tape], check=True, capture_output=True)
            for aspect, shape in (("keep", (640, 360)), ("1:1", (360, 360)), ("9:16", (198, 352))):
                with self.subTest(stored=stored, aspect=aspect):
                    made = self.edited(tape, {"aspect_ratio": aspect})
                    seen = self.probe(made["path"])
                    self.assertEqual((seen["width"], seen["height"]), shape)
                    facts = subprocess.run([FFMPEG, "-hide_banner", "-i", made["path"]], capture_output=True, text=True).stderr
                    self.assertIn("SAR 1:1", facts)
                    straight = self.edited(self.talk, {"aspect_ratio": aspect, "end": 26})
                    compared = subprocess.run([FFMPEG, "-hide_banner", "-i", made["path"], "-i", straight["path"], "-lavfi", "ssim", "-f", "null", "-"],
                                              capture_output=True, text=True).stderr
                    self.assertGreater(float(re.search(r"All:([\d.]+)", compared).group(1)), 0.85)

    def test_find_clips_respects_length_limits_and_count(self):
        _, data = self.found({"min_duration": 15, "max_duration": 20, "max_clips": 2})
        self.assertLessEqual(len(data["clips"]), 2)
        ordered = sorted(data["clips"], key=lambda clip: clip["start"])
        for first, second in zip(ordered, ordered[1:]):
            self.assertLessEqual(first["end"], second["start"])
        for clip in data["clips"]:
            self.assertGreaterEqual(clip["duration"], 15 - 0.05)
            self.assertLessEqual(clip["duration"], 20 + 0.05)

    def test_auto_clip_removes_long_pauses_and_shortens_the_video(self):
        out = self.edited(self.talk)
        info = self.probe(out["path"])
        self.assertTrue(info["has_video"] and info["has_audio"])
        # about 11 seconds of pauses, minus a short breath kept around each cut
        self.assertLess(info["duration"], 53.0)
        self.assertGreater(info["duration"], 47.0)
        self.assertEqual(out["props"]["segments"], 3)
        self.assertGreater(out["props"]["removed_seconds"], 8.0)
        loud, peak = self.loudness(out["path"])
        self.assertAlmostEqual(loud, -14.0, delta=1.5)
        self.assertLessEqual(peak, -1.0)

    def test_keeping_pauses_preserves_duration_while_reframing(self):
        out = self.edited(self.talk, {"remove_silence": False, "aspect_ratio": "1:1"})
        info = self.probe(out["path"])
        self.assertAlmostEqual(info["duration"], 60.0, delta=0.15)
        self.assertEqual(info["width"], info["height"])
        self.assertEqual(out["props"]["segments"], 1)

    def test_vertical_aspect_ratio_is_exact_9_by_16(self):
        out = self.edited(self.talk, {"aspect_ratio": "9:16"})
        info = self.probe(out["path"])
        self.assertLess(info["width"], info["height"])
        self.assertEqual(info["width"] * 16, info["height"] * 9)
        self.assertEqual(info["width"] % 2 + info["height"] % 2, 0)

    def test_punch_in_across_segments_renders_cleanly(self):
        out = self.edited(self.talk, {"punch_in": True, "aspect_ratio": "4:5"})
        info = self.probe(out["path"])
        self.assertTrue(info["has_video"] and info["has_audio"])
        self.assertGreaterEqual(out["props"]["segments"], 2)
        self.assertEqual(info["width"] * 5, info["height"] * 4)
        self.assertEqual((info["width"], info["height"]), (out["props"]["width"], out["props"]["height"]))

    def test_start_and_end_limit_the_edited_window(self):
        out = self.edited(self.talk, {"start": 23, "end": 41, "remove_silence": False})
        info = self.probe(out["path"])
        self.assertAlmostEqual(info["duration"], 18.0, delta=0.15)
        self.assertEqual(out["props"]["window_start"], 23.0)
        self.assertEqual(out["props"]["window_end"], 41.0)
        tail = self.edited(self.talk, {"start": 44, "remove_silence": False})
        self.assertAlmostEqual(self.probe(tail["path"])["duration"], 16.0, delta=0.15)

    def test_missing_silent_and_invalid_ranges_are_reported_clearly(self):
        reply = self.call("video.analyze.find-clips@1", self.no_audio)
        self.assertEqual(reply["error"]["data"]["code"], "video.clip-no-audio", reply)
        reply = self.call("video.timeline.auto-clip@1", self.no_audio)
        self.assertEqual(reply["error"]["data"]["code"], "video.clip-no-audio", reply)
        for capability in ("video.analyze.find-clips@1", "video.timeline.auto-clip@1"):
            reply = self.call(capability, self.silent)
            self.assertEqual(reply["error"]["data"]["code"], "video.clip-silent", reply)
        for settings in ({"start": 30, "end": 20}, {"start": 10, "end": 10}):
            reply = self.call("video.timeline.auto-clip@1", self.talk, settings)
            self.assertEqual(reply["error"]["data"]["code"], "video.invalid-range", reply)
        kept = self.edited(self.no_audio, {"remove_silence": False, "aspect_ratio": "9:16"})
        self.assertFalse(self.probe(kept["path"])["has_audio"])


class VideoFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def clip(self, name, *args):
        path = os.path.join(self.dir, name)
        subprocess.run([FFMPEG, "-v", "error", "-y", *args, path], check=True)
        return path

    def pixels(self, path, wide, high, *before):
        """Every picture of the video as rows of (red, green, blue, alpha)."""
        data = subprocess.run([FFMPEG, "-v", "error", *before, "-i", path, "-vf", f"scale={wide}:{high}:flags=area,format=rgba",
                               "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
        size = wide * high * 4
        return [[tuple(data[at + n:at + n + 4]) for n in range(0, size, 4)] for at in range(0, len(data), size)]


class TrackTests(VideoFixture):
    """A recording can hold several sound tracks and subtitles. A tool that changes the picture keeps them."""
    KEEP_ALL = {
        "video.color.adjust": {"brightness": 0.05}, "video.color.apply-lut": {}, "video.color.spotlight": {},
        "video.composite.overlay": {}, "video.composite.text-overlay": {"text": "Hi"}, "video.effects.fade": {},
        "video.encode.change-frame-rate": {}, "video.encode.compress": {}, "video.format.convert": {},
        "video.restore.clean-up": {}, "video.stabilize.deshake": {}, "video.timeline.trim": {"start": 0.5, "end": 2},
        "video.transform.crop": {}, "video.transform.flatten-360": {"size": 320}, "video.transform.reframe": {},
        "video.transform.rotate": {}, "video.transform.scale": {},
    }

    def captions(self, name="words.srt", text="1\n00:00:00,200 --> 00:00:01,200\nEarly\n\n2\n00:00:01,400 --> 00:00:02,800\nLate\n"):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def recording(self, name="two.mkv", *extra, codec="srt"):
        """Three seconds with a low English and a high Urdu sound track, and Urdu subtitles that are off."""
        return self.clip(name, "-f", "lavfi", "-i", "testsrc2=s=320x160:r=15:d=3", "-f", "lavfi", "-i", "sine=300:d=3",
                         "-f", "lavfi", "-i", "sine=2000:d=3", "-i", self.captions(), "-map", "0", "-map", "1", "-map", "2",
                         "-map", "3", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
                         "-c:s", codec, "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=urd",
                         "-metadata:s:s:0", "language=urd", "-disposition:a:0", "default", "-disposition:s:0", "0", *extra)

    def make(self, capability, path, settings=None, **more):
        folder = tempfile.mkdtemp(dir=self.dir)
        inputs = {"video": {"path": path}, **{port: {"path": other} for port, other in more.items()}}
        output = adapter.invoke({"capability": capability, "inputs": inputs, "settings": settings or {},
                                 "output_dir": folder})["outputs"]["video"]
        return output["path"], output["props"].get("warnings", [])

    def languages(self, path):
        tracks = adapter._tracks(path)
        return [track["language"] for track in tracks["sound"]], [track["language"] for track in tracks["subtitles"]]

    def pitch(self, path, track):
        """How often the sound of a track crosses zero in a second, which is twice its frequency."""
        data = array.array("h", subprocess.run([FFMPEG, "-v", "error", "-i", path, "-map", f"0:a:{track}", "-ac", "1",
                                                "-ar", "16000", "-f", "s16le", "-"], capture_output=True, check=True).stdout)
        middle = data[8000:16000]
        return sum((a < 0) != (b < 0) for a, b in zip(middle, middle[1:]))

    def test_changing_the_picture_keeps_every_track(self):
        source = self.recording()
        for capability, settings in self.KEEP_ALL.items():
            with self.subTest(capability):
                path, warnings = self.make(capability, source, settings)
                self.assertEqual((self.languages(path), warnings), ((["eng", "urd"], ["urd"]), []))
                self.assertAlmostEqual(self.pitch(path, 0), 300, delta=30)
                self.assertAlmostEqual(self.pitch(path, 1), 2000, delta=60)

    def test_every_way_to_reframe_keeps_every_track(self):
        source = self.recording()
        faces = os.path.join(self.dir, "faces.json")
        with open(faces, "w", encoding="utf-8") as f:
            json.dump({"duration": 3, "faces": [{"boxes": [[0, .4, .3, .5, .6], [2.9, .4, .3, .5, .6]]}]}, f)
        for mode in ("pad", "blur", "crop", "follow"):
            with self.subTest(mode):
                path, _ = self.make("video.transform.reframe", source, {"mode": mode}, **({"faces": faces} if mode == "follow" else {}))
                self.assertEqual(self.languages(path), (["eng", "urd"], ["urd"]))

    def test_converting_keeps_every_track_in_each_format(self):
        source = self.recording()
        for fmt, codec in (("mp4", "mov_text"), ("mov", "mov_text"), ("mkv", "subrip"), ("webm", "webvtt")):
            with self.subTest(fmt):
                path, warnings = self.make("video.format.convert", source, {"format": fmt})
                self.assertEqual((self.languages(path), warnings), ((["eng", "urd"], ["urd"]), []))
                self.assertEqual(adapter._tracks(path)["subtitles"][0]["codec"], codec)
                if fmt in ("mkv", "webm"):      # MP4 always marks one track of each kind
                    self.assertNotIn("default", adapter._tracks(path)["subtitles"][0]["flags"])
                    self.assertIn("default", adapter._tracks(path)["sound"][0]["flags"])
        path, _ = self.make("video.format.convert", self.recording("tx3g.mp4", codec="mov_text"), {"format": "mkv"})
        self.assertEqual(adapter._tracks(path)["subtitles"][0]["codec"], "subrip")

    def test_styled_subtitles_stay_styled_in_mkv(self):
        path, _ = self.make("video.format.convert", self.recording(codec="ass"), {"format": "mkv"})
        self.assertEqual(adapter._tracks(path)["subtitles"][0]["codec"], "ass")

    def cues(self, path):
        text = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-map", "0:s:0", "-f", "srt", "-"],
                              capture_output=True, check=True, encoding="utf-8").stdout
        copy = self.captions("read.srt", text)
        return [(round(start, 1), round(end, 1), words) for start, end, words in adapter._parse_subtitles(copy)]

    def test_trimmed_subtitles_stay_in_time_and_end_with_the_clip(self):
        source = self.recording()
        path, _ = self.make("video.timeline.trim", source, {"start": 0.5, "end": 2})
        self.assertEqual(self.cues(path), [(0.0, 0.7, "Early"), (0.9, 1.5, "Late")])
        self.assertAlmostEqual(adapter._probe(path)["duration"], 1.5, delta=0.1)
        path, _ = self.make("video.timeline.trim", source, {"start": 1.3, "end": 0})
        self.assertEqual(self.cues(path), [(0.1, 1.5, "Late")])
        path, warnings = self.make("video.timeline.trim", source, {"start": 2.85, "end": 0})     # nobody speaks there
        self.assertEqual(self.languages(path), (["eng", "urd"], []))
        self.assertEqual(warnings, ["The result has 0 of the 1 subtitle track."])

    def test_subtitles_are_not_cut_out_of_time_when_ffmpeg_cannot_go_to_a_time(self):
        real = adapter._probe
        with unittest.mock.patch.object(adapter, "_probe", lambda *a, **k: {**real(*a, **k), "exact_seek": False}):
            path, warnings = self.make("video.timeline.trim", self.recording(), {"start": 0.5, "end": 2})
        self.assertEqual(self.languages(path), (["eng", "urd"], []))
        self.assertEqual(warnings, ["The result has 0 of the 1 subtitle track."])

    def test_a_track_that_cannot_be_read_is_left_out_with_a_warning(self):
        # Newer iPhones save a spatial track in a format that FFmpeg cannot read, after the ordinary one.
        with open(self.recording("phone.mp4", "-sn"), "rb") as f:
            data = bytearray(f.read())
        entry = data.rfind(b"mp4a")
        setup = data.find(b"esds", entry)
        data[entry:entry + 4], data[setup:setup + 4] = b"apac", b"free"
        phone = os.path.join(self.dir, "iphone.mp4")
        with open(phone, "wb") as f:
            f.write(data)
        self.assertNotIn(adapter._tracks(phone)["sound"][1]["codec"], adapter._readable_codecs())
        for capability in ("video.encode.compress", "video.effects.fade", "video.timeline.trim"):
            with self.subTest(capability):
                path, warnings = self.make(capability, phone)
                self.assertEqual(self.languages(path)[0], ["eng"])
                self.assertEqual(warnings, ["The result has 1 of the 2 sound tracks."])

    def test_a_second_sound_track_with_nothing_in_it_is_no_obstacle(self):
        source = self.recording("empty.mkv", "-filter:a:1", "atrim=end=0")
        self.assertEqual(len(adapter._tracks(source)["sound"]), 2)
        for capability in ("video.effects.fade", "video.encode.compress", "video.timeline.trim"):
            with self.subTest(capability):
                path, _ = self.make(capability, source)
                self.assertAlmostEqual(self.pitch(path, 0) if capability != "video.timeline.trim" else 300, 300, delta=30)

    def test_another_channel_of_a_tv_recording_stays_out(self):
        tv = self.clip("tv.ts", "-f", "lavfi", "-i", "testsrc2=s=160x120:d=1", "-f", "lavfi", "-i", "sine=300:d=1",
                       "-f", "lavfi", "-i", "testsrc2=s=160x120:d=1", "-f", "lavfi", "-i", "sine=2000:d=1",
                       "-map", "0", "-map", "1", "-map", "2", "-map", "3", "-c:v", "libx264", "-c:a", "aac",
                       "-program", "title=One:st=0:st=1", "-program", "title=Two:st=2:st=3")
        path, warnings = self.make("video.encode.compress", tv)
        self.assertEqual((len(adapter._tracks(path)["sound"]), warnings), (1, []))

    def test_picture_subtitles_stay_only_where_they_fit(self):
        source = self.recording()
        with unittest.mock.patch.object(adapter, "PICTURE_SUBTITLES", ("subrip",)):      # no tool here draws real ones
            kept = adapter._keep_tracks(source, "mkv")
            left = adapter._keep_tracks(source, "mp4")
        self.assertEqual(kept[kept.index("-c:s:0") + 1], "copy")
        self.assertNotIn("-c:s:0", left)

    def test_tools_that_still_take_one_sound_track_say_so(self):
        path, warnings = self.make("video.timeline.change-speed", self.recording(), {"factor": 2})
        self.assertEqual(warnings[0], "The result has 1 of the 2 sound tracks.")
        _, warnings = self.make("video.audio.mute", self.recording("plain.mp4", "-sn"))
        self.assertEqual(warnings, [])

    def test_a_burned_in_caption_is_not_shown_twice(self):
        path, warnings = self.make("video.subtitle.burn-in", self.recording(), subtitle=self.captions())
        self.assertEqual(self.languages(path), (["eng", "urd"], []))
        self.assertEqual(warnings, ["The result has 0 of the 1 subtitle track."])


class ReverseTests(VideoFixture):
    """Every picture is one flat shade that grows with time, so the order can be read back."""

    def shades(self, video):
        return [picture[0][0] for picture in self.pixels(video["path"], 1, 1)]

    def counting(self, sound=True):
        return self.clip("count.mp4", "-f", "lavfi", "-i", "color=black:s=64x48:d=2:r=10,geq=lum=30+10*N:cb=128:cr=128",
                         *(["-f", "lavfi", "-i", "aevalsrc=0.5*sin(2*PI*440*t)*gte(t\\,1.5):d=2"] if sound else []), "-pix_fmt", "yuv420p")

    def play(self, path, **settings):
        return adapter.video_timeline_reverse(path, settings, tempfile.mkdtemp(dir=self.dir))["video"]

    def loud(self, path):
        """Which tenths of a second hold sound."""
        data = array.array("h", subprocess.run([FFMPEG, "-v", "error", "-i", path, "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                                               capture_output=True, check=True).stdout)
        return [n / 8000 for n in range(0, len(data) - 799, 800) if max(map(abs, data[n:n + 800])) > 3000]

    def test_backwards_in_one_piece_and_in_many(self):
        path = self.counting()
        forward = self.shades({"path": path})
        self.assertEqual(len(forward), 20)
        for budget in (adapter.REVERSE_BYTES, 64 * 48 * 3 // 2 * 8):      # the second one needs three pieces
            with patch.object(adapter, "REVERSE_BYTES", budget):
                video = self.play(path)
            shades = self.shades(video)
            self.assertEqual(len(shades), 20)
            self.assertTrue(all(abs(a - b) < 5 for a, b in zip(shades, reversed(forward))), shades)
            self.assertAlmostEqual(video["props"]["duration"], 2, delta=0.1)

    def test_the_sound_turns_with_the_picture(self):
        for seconds in (0.35, adapter.REVERSE_AUDIO_SECONDS):
            with patch.object(adapter, "REVERSE_AUDIO_SECONDS", seconds):
                loud = self.loud(self.play(self.counting())["path"])
            self.assertEqual(loud, [0, 0.1, 0.2, 0.3, 0.4])

    def test_boomerang_turns_without_showing_a_picture_twice(self):
        path = self.counting()
        forward = self.shades({"path": path})
        video = self.play(path, mode="boomerang")
        shades = self.shades(video)
        self.assertEqual(len(shades), 38)
        self.assertTrue(all(abs(a - b) < 5 for a, b in zip(shades, forward + forward[-2:0:-1])), shades)
        self.assertTrue(video["props"]["has_audio"])

    def test_repeat_and_mute(self):
        video = self.play(self.counting(), mode="boomerang", repeat=3, sound="mute")
        self.assertEqual(len(self.shades(video)), 114)
        self.assertFalse(video["props"]["has_audio"])

    def test_a_video_without_sound(self):
        self.assertFalse(self.play(self.counting(sound=False))["props"]["has_audio"])


class CubemapTests(VideoFixture):
    def test_faces_and_edges(self):
        # The fixture encodes the direction of each ray as red (right), green (up), blue (front).
        source = os.path.join(os.path.dirname(__file__), "..", "..", "..", "conformance", "fixtures", "image", "sphere.png")
        size = 65
        archive = adapter.image_convert_cubemap(source, {"size": size}, self.dir)["archive"]
        centers = {"front": (128, 128, 255), "back": (128, 128, 0), "right": (255, 128, 128),
                   "left": (0, 128, 128), "up": (128, 255, 128), "down": (128, 0, 128)}
        faces = {}
        with zipfile.ZipFile(archive["path"]) as zf:
            self.assertCountEqual(zf.namelist(), [name + ".png" for name in centers])
            for name, center in centers.items():
                path = zf.extract(name + ".png", self.dir)
                self.assertEqual(adapter._png_props(path)["width"], size)
                self.assertEqual(adapter._png_props(path)["height"], size)
                faces[name] = self.pixels(path, size, size)[0]
                for actual, expected in zip(faces[name][size * size // 2], center):
                    self.assertAlmostEqual(actual, expected, delta=4)
        for first, second in (("front", "right"), ("right", "back"), ("back", "left"), ("left", "front")):
            for a, b in zip(faces[first][size - 1::size], faces[second][::size]):
                self.assertLessEqual(max(abs(x - y) for x, y in zip(a, b)), 5)
        for a, b in ((faces["front"][:size], faces["up"][-size:]), (faces["front"][-size:], faces["down"][:size])):
            for top, bottom in zip(a, b):
                self.assertLessEqual(max(abs(x - y) for x, y in zip(top, bottom)), 5)

    def test_rejects_an_ordinary_photo(self):
        path = self.clip("photo.png", "-f", "lavfi", "-i", "color=red:s=320x180", "-frames:v", "1")
        with self.assertRaisesRegex(adapter.Stop, "twice as wide"):
            adapter.image_convert_cubemap(path, {"size": 64}, self.dir)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "cubemap.zip")))


class Flatten360Tests(VideoFixture):
    """The scene is red ahead, green to the right, blue behind, yellow to the left, white above and black below."""

    COLORS = {"red": (255, 0, 0), "green": (0, 128, 0), "blue": (0, 0, 255), "yellow": (255, 255, 0),
              "white": (255, 255, 255), "black": (0, 0, 0)}

    def scene(self):
        boxes = [("blue", 0, 45), ("yellow", 45, 90), ("red", 135, 90), ("green", 225, 90), ("blue", 315, 45)]
        draw = ",".join(f"drawbox=x={x}:y=0:w={w}:h=180:c={color}:t=fill" for color, x, w in boxes)
        return self.clip("scene.mp4", "-f", "lavfi", "-i", f"color=black:s=360x180:d=1:r=10,{draw},"
                         "drawbox=y=0:h=35:c=white:t=fill,drawbox=y=145:h=35:c=black:t=fill", "-f", "lavfi", "-i", "sine=d=1",
                         "-pix_fmt", "yuv444p")

    def look(self, **settings):
        return adapter.video_transform_flatten_360(self.path, {"size": 240, **settings}, tempfile.mkdtemp(dir=self.dir))["video"]

    def seen(self, color):
        return min(self.COLORS, key=lambda name: sum((a - b) ** 2 for a, b in zip(color, self.COLORS[name])))

    def middle(self, video, picture=0):
        return self.seen(self.pixels(video["path"], 9, 9)[picture][40])

    def test_the_camera_looks_where_it_is_told(self):
        self.path = self.scene()
        for settings, color in (({}, "red"), ({"pan": 90}, "green"), ({"pan": -90}, "yellow"), ({"pan": 180}, "blue"),
                                ({"tilt": 90}, "white"), ({"tilt": -90}, "black")):
            with self.subTest(settings):
                self.assertEqual(self.middle(self.look(**settings)), color)

    def test_turning_during_the_video(self):
        self.path = self.scene()
        video = self.look(turn=180)
        self.assertEqual([self.middle(video, n) for n in (0, 5, -1)], ["red", "green", "blue"])
        self.assertEqual(os.listdir(os.path.dirname(video["path"])), ["video.mp4"])

    def test_shape_size_and_sound(self):
        self.path = self.scene()
        for aspect, size in (("16:9", (240, 134)), ("9:16", (134, 240)), ("1:1", (240, 240))):
            props = self.look(aspect=aspect)["props"]
            self.assertEqual((props["width"], props["height"], props["has_audio"]), (*size, True))

    def test_little_planet_has_the_ground_in_the_middle_and_the_sky_around(self):
        self.path = self.scene()
        picture = self.pixels(self.look(look="little-planet", view=140, aspect="1:1")["path"], 9, 9)[0]
        self.assertEqual(self.seen(picture[40]), "black")
        self.assertNotEqual(self.seen(picture[4]), "black")

    def test_an_ordinary_video_is_refused(self):
        self.path = self.clip("flat.mp4", "-f", "lavfi", "-i", "color=red:s=320x180:d=0.3", "-pix_fmt", "yuv420p")
        with self.assertRaisesRegex(adapter.Stop, "twice as wide"):
            self.look()


class FreezeFrameTests(VideoFixture):
    """Every picture is one flat shade that grows with time, so the hold can be read back."""

    def counting(self):
        return self.clip("count.mp4", "-f", "lavfi", "-i", "color=black:s=64x48:d=2:r=10,geq=lum=30+10*N:cb=90:cr=160",
                         "-f", "lavfi", "-i", "sine=f=440:d=2", "-pix_fmt", "yuv420p")

    def freeze(self, path, **settings):
        return adapter.video_timeline_freeze_frame(path, settings, tempfile.mkdtemp(dir=self.dir))["video"]

    def shades(self, path):
        return [picture[0][1] for picture in self.pixels(path, 1, 1)]

    def test_the_picture_stands_and_the_video_goes_on_without_a_jump(self):
        path = self.counting()
        plain = self.shades(path)
        self.assertEqual(len(plain), 20)
        for at, still in ((0.5, 5), (0, 0), (0.1, 1), (-1, 19), (1.95, 19)):
            with self.subTest(at=at):
                made = self.freeze(path, at=at, hold=1)
                shades = self.shades(made["path"])
                wanted = plain[:still] + [plain[still]] * 11 + plain[still + 1:]
                self.assertEqual(len(shades), 30)
                self.assertLessEqual(max(abs(a - b) for a, b in zip(shades, wanted)), 4)
                self.assertEqual(made["props"]["held_at"], still / 10)

    def test_the_sound_pauses_with_the_picture(self):
        made = self.freeze(self.counting(), at=0.5, hold=1)
        data = array.array("h", subprocess.run([FFMPEG, "-v", "error", "-i", made["path"], "-ac", "1", "-ar", "8000",
                                                "-f", "s16le", "-"], capture_output=True, check=True).stdout)
        loud = [n / 10 for n in range(len(data) // 800) if max(map(abs, data[n * 800:n * 800 + 800])) > 1500]
        self.assertAlmostEqual(len(data) / 8000, 3, delta=0.04)
        self.assertTrue({0.1, 0.3, 1.7, 2.2, 2.9} <= set(loud), loud)
        self.assertFalse({0.7, 0.9, 1.1, 1.3} & set(loud), loud)

    def test_zoom_and_gray_only_change_the_hold(self):
        path = self.clip("marks.mp4", "-f", "lavfi", "-i", "color=0x2040c0:s=160x120:d=1:r=10", "-vf",
                         "drawbox=x=60:y=40:w=40:h=40:color=0xe0a020:t=fill", "-pix_fmt", "yuv420p")
        made = self.freeze(path, at=0.5, hold=1, zoom=2, gray=True)
        pictures = self.pixels(made["path"], 16, 12)
        self.assertEqual(len(pictures), 20)

        def inside(picture):
            return sum(pixel[0] > 110 for pixel in picture)
        self.assertGreater(inside(pictures[14]), 2.5 * inside(pictures[5]))
        self.assertLess(max(max(p[:3]) - min(p[:3]) for p in pictures[10]), 12)
        self.assertGreater(max(pictures[17][0][:3]) - min(pictures[17][0][:3]), 100)

    def test_a_silent_video_and_a_time_after_the_end(self):
        path = self.clip("silent.mp4", "-f", "lavfi", "-i", "color=red:s=64x48:d=1:r=10", "-pix_fmt", "yuv420p")
        self.assertFalse(self.freeze(path)["props"]["has_audio"])
        with self.assertRaisesRegex(adapter.Stop, "ends at 1.00 s"):
            self.freeze(path, at=3)


class CleanUpTests(VideoFixture):

    def clean(self, path, **settings):
        return adapter.video_restore_clean_up(path, settings, tempfile.mkdtemp(dir=self.dir))["video"]

    def gray(self, path, wide=160, high=120):
        data = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                              capture_output=True, check=True).stdout
        size = wide * high
        return [data[at:at + size] for at in range(0, len(data), size)]

    def test_grain_goes_and_edges_stay(self):
        source = "color=0x606060:s=160x120:d=1:r=10,drawbox=x=80:w=80:h=120:color=0xc0c0c0:t=fill"
        noisy = self.clip("noisy.mp4", "-f", "lavfi", "-i", source + ",noise=alls=16:allf=t+u", "-f", "lavfi", "-i",
                          "sine=d=1", "-crf", "8", "-pix_fmt", "yuv420p")

        def grain(path):
            area = [picture[y * 160 + x] for picture in self.gray(path)[5:] for y in range(20, 100) for x in range(10, 60)]
            middle = sum(area) / len(area)
            return (sum((v - middle) ** 2 for v in area) / len(area)) ** 0.5

        def step(path):
            picture = self.gray(path)[-1]
            return sum(picture[y * 160 + 84] - picture[y * 160 + 75] for y in range(120)) / 120
        before, light, strong = grain(noisy), grain(self.clean(noisy)["path"]), self.clean(noisy, noise=1)
        self.assertLess(light, 0.75 * before)
        self.assertLess(grain(strong["path"]), 0.4 * before)
        self.assertGreater(step(strong["path"]), 0.85 * step(noisy))
        self.assertEqual((strong["props"]["width"], strong["props"]["has_audio"]), (160, True))

    def test_comb_lines_are_found_and_removed(self):
        moving = "color=0x303030:s=160x120:d=1:r=50[b];color=0xe0e0e0:s=30x60:d=1:r=50[w];[b][w]overlay=x=n*2.5:y=30:eval=frame"
        whole = self.clip("whole.mkv", "-filter_complex", moving + ",format=yuv420p", "-c:v", "ffv1")
        woven = self.clip("woven.mkv", "-i", whole, "-vf", "interlace=lowpass=off", "-c:v", "ffv1")

        def stripes(path):
            return sum(abs(2 * p[y * 160 + x] - p[(y - 1) * 160 + x] - p[(y + 1) * 160 + x]) > 150
                       for p in self.gray(path)[3:-3] for y in range(35, 85) for x in range(160))
        self.assertGreater(stripes(woven), 500)
        made = self.clean(woven, noise=0)
        self.assertTrue(made["props"]["comb_lines_removed"])
        self.assertLess(stripes(made["path"]), 0.1 * stripes(woven))
        self.assertEqual(len(self.gray(made["path"])), 25)
        self.assertAlmostEqual(len(self.gray(self.clean(woven, noise=0, smooth_motion=True)["path"])), 50, delta=1)
        self.assertFalse(self.clean(whole)["props"]["comb_lines_removed"])
        with self.assertRaisesRegex(adapter.Stop, "turned off"):
            self.clean(whole, noise=0)

    def test_a_short_woven_section_can_cross_a_second_boundary(self):
        from unittest.mock import patch

        for length in (12, 18):
            for first in range(25, 50):
                with self.subTest(length=length, first=first):
                    frames = [(i / 25, "tff" if first <= i < first + length else "progressive")
                              for i in range(100)]
                    with patch.object(adapter, "_frame_kinds", return_value=frames):
                        spans = adapter._comb_lines("clip")
                    if length == 12:
                        self.assertIsNone(spans)
                    else:
                        self.assertIsNotNone(spans)
                        self.assertTrue(any(a <= first / 25 and b >= (first + length) / 25 for a, b in spans))

    def test_comb_lines_that_start_late_are_removed_only_where_they_are(self):
        def moving(seconds, rate):
            return (f"color=0x303030:s=160x120:d={seconds}:r={rate}[b];color=0xe0e0e0:s=30x60:d={seconds}:r={rate}[w];"
                    "[b][w]overlay=x=mod(n*2.5\\,130):y=30:eval=frame,format=yuv420p")

        self.clip("first.mkv", "-filter_complex", moving(16, 25), "-c:v", "ffv1")        # 400 whole pictures
        self.clip("then.mkv", "-filter_complex", moving(6, 50) + ",interlace=lowpass=off", "-c:v", "ffv1")
        listing = os.path.join(self.dir, "parts.txt")
        with open(listing, "w") as f:
            f.write("file 'first.mkv'\nfile 'then.mkv'\n")
        mixed = self.clip("mixed.mkv", "-f", "concat", "-safe", "0", "-i", listing, "-c", "copy")

        def stripes(frames):
            return sum(abs(2 * p[y * 160 + x] - p[(y - 1) * 160 + x] - p[(y + 1) * 160 + x]) > 150
                       for p in frames for y in range(35, 85) for x in range(160))

        before = self.gray(mixed)
        made = self.clean(mixed, noise=0)
        after = self.gray(made["path"])
        self.assertTrue(made["props"]["comb_lines_removed"])
        self.assertEqual(len(after), len(before))
        self.assertLess(stripes(after[405:]), 0.1 * stripes(before[405:]))
        untouched = self.gray(self.clean(mixed, noise=0.01, comb_lines="keep")["path"])
        changed = sum(abs(a - b) > 40 for one, two in zip(after[:350], untouched[:350]) for a, b in zip(one, two))
        self.assertEqual(changed, 0)                    # the whole pictures before are not deinterlaced

        self.clip("short.mkv", "-filter_complex", moving(6, 25), "-c:v", "ffv1")        # 150 whole pictures
        self.clip("long.mkv", "-filter_complex", moving(16, 50) + ",interlace=lowpass=off", "-c:v", "ffv1")
        with open(listing, "w") as f:
            f.write("file 'short.mkv'\nfile 'long.mkv'\n")
        mostly = self.clip("mostly.mkv", "-f", "concat", "-safe", "0", "-i", listing, "-c", "copy")
        before = self.gray(mostly)
        after = self.gray(self.clean(mostly, noise=0)["path"])
        untouched = self.gray(self.clean(mostly, noise=0.01, comb_lines="keep")["path"])
        self.assertEqual(len(after), len(before))
        self.assertLess(stripes(after[155:]), 0.1 * stripes(before[155:]))
        changed = sum(abs(a - b) > 40 for one, two in zip(after[:120], untouched[:120]) for a, b in zip(one, two))
        self.assertEqual(changed, 0)                    # nor when most of the video is woven

    def test_flicker_is_evened_out(self):
        path = self.clip("flicker.mp4", "-f", "lavfi", "-i", "color=gray:s=160x120:d=2:r=10,geq=lum=110+30*mod(N\\,2):cb=128:cr=128",
                         "-pix_fmt", "yuv420p")

        def jump(path):
            shades = [sum(picture) / len(picture) for picture in self.gray(path)][5:-5]
            return max(abs(a - b) for a, b in zip(shades, shades[1:]))
        self.assertGreater(jump(path), 25)
        self.assertLess(jump(self.clean(path, noise=0, flicker=True)["path"]), 8)


class ChapterTests(VideoFixture):

    def setUp(self):
        super().setUp()
        self.video = self.clip("talk.mp4", "-f", "lavfi", "-i", "color=navy:s=64x48:d=45:r=5", "-f", "lavfi", "-i",
                               "sine=d=45", "-pix_fmt", "yuv420p")

    def add(self, text, path=None, encoding="utf-8"):
        listing = os.path.join(self.dir, "chapters.txt")
        with open(listing, "w", encoding=encoding) as f:
            f.write(text)
        return adapter.video_timeline_chapters(path or self.video, {}, tempfile.mkdtemp(dir=self.dir), listing)["video"]

    def read(self, path):
        """[(start, end, title)] as another program finds them in the file."""
        text = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-f", "ffmetadata", "-"], capture_output=True, check=True
                              ).stdout.decode("utf-8")
        found = []
        for block in text.split("[CHAPTER]")[1:]:
            values = dict(line.split("=", 1) for line in block.strip().splitlines())
            top, bottom = map(int, values["TIMEBASE"].split("/"))
            found.append((int(values["START"]) * top / bottom, int(values["END"]) * top / bottom,
                          re.sub(r"\\(.)", r"\1", values["title"])))
        return found

    def test_a_youtube_description_becomes_chapters(self):
        text = ("My trip, filmed in 4K!\n\n0:00 Intro\n00:12 - Größe = 5; #1\n[0:00:25.5] Straße\n\nMusic: 3 songs\n")
        for encoding in ("utf-8-sig", "utf-16"):
            made = self.add(text, encoding=encoding)
            self.assertEqual(self.read(made["path"]), [(0, 12, "Intro"), (12, 25.5, "Größe = 5; #1"), (25.5, 45, "Straße")])
        self.assertEqual((made["props"]["chapters"], made["props"]["works_on_youtube"]), (3, True))

    def test_picture_and_sound_are_copied(self):
        def tracks(path):
            return subprocess.run([FFMPEG, "-v", "error", "-i", path, "-map", "0:v", "-map", "0:a", "-c", "copy", "-f",
                                   "streamhash", "-"], capture_output=True, check=True).stdout
        made = self.add("0:00 One\n0:20 Two\n")
        self.assertEqual(tracks(made["path"]), tracks(self.video))
        self.assertFalse(made["props"]["works_on_youtube"])
        again = self.add("0:00 New\n0:30 List\n", made["path"])        # a second list replaces the first
        self.assertEqual([title for *_, title in self.read(again["path"])], ["New", "List"])

    def test_a_late_first_chapter_and_other_files(self):
        late = self.add("0:10 Talk\n0:30 End\n")
        self.assertEqual(self.read(late["path"])[0], (0, 10, "Start"))
        self.assertFalse(late["props"]["works_on_youtube"])
        old = self.clip("old.avi", "-i", self.video, "-c:v", "mpeg4", "-c:a", "mp3")
        made = self.add("0:00 One\n0:20 Two\n", old)
        self.assertEqual((made["format"], len(self.read(made["path"]))), ("mkv", 2))

    def test_lists_that_do_not_fit_are_refused(self):
        for text, why in (("0:60 Bad", "invalid time"), ("1:75:00 Bad", "invalid time"),
                          ("0:00 A\n0:00.0001 B", "does not start after"), ("just words", "no line that starts with a time"), ("0:20 B\n0:10 A", "does not start after"),
                          ("0:00 A\n1:30 B", "after the end")):
            with self.subTest(text=text), self.assertRaisesRegex(adapter.Stop, why):
                self.add(text)


class SlowMotionTests(VideoFixture):
    """A bright box that moves by the same step in every picture, so its place tells the time."""

    def moving(self, name="move.mp4", rate=10, step=6):
        return self.clip(name, "-f", "lavfi", "-i", f"color=0x202020:s=160x64:d=2:r={rate}", "-f", "lavfi", "-i",
                         f"testsrc2=s=32x32:r={rate},trim=end_frame=1,loop=-1:1,trim=duration=2,lutyuv=y=clipval/2+110", "-f", "lavfi", "-i", "sine=f=440:d=2", "-filter_complex",
                         f"[0][1]overlay=x=4+n*{step}:y=16:eval=frame,format=yuv420p", "-map", "2:a", "-crf", "10")

    def slow(self, path, **settings):
        return adapter.video_timeline_slow_motion(path, settings, tempfile.mkdtemp(dir=self.dir))["video"]

    def places(self, path):
        """The middle of the box in every picture."""
        found = []
        for picture in self.pixels(path, 160, 1):
            light = [max(0, pixel[1] - 45) for pixel in picture]
            found.append(sum(x * v for x, v in enumerate(light)) / max(1, sum(light)))
        return found

    def test_half_speed_moves_evenly_and_repeating_does_not(self):
        path = self.moving()
        smooth, repeat = (self.places(self.slow(path, method=method)["path"]) for method in ("smooth", "repeat"))
        self.assertEqual((len(smooth), len(repeat)), (40, 40))

        def uneven(places):
            steps = [b - a for a, b in zip(places[4:32], places[5:33])]
            return max(steps) - min(steps)
        self.assertGreater(uneven(repeat), 5)
        self.assertLess(uneven(smooth), 3)
        self.assertAlmostEqual(smooth[30] - smooth[10], 60, delta=3)

    def test_length_sound_and_picture_rate(self):
        path = self.moving()
        made = self.slow(path, method="blend", speed=0.25, fps=20)
        self.assertAlmostEqual(made["props"]["duration"], 8, delta=0.15)
        self.assertEqual((made["props"]["fps"], made["props"]["has_audio"], made["props"]["new_pictures"]), (20, True, True))
        self.assertFalse(self.slow(path, method="repeat", sound="mute")["props"]["has_audio"])

    def test_a_fast_camera_needs_no_drawn_pictures(self):
        path = self.moving("fast.mp4", rate=100, step=0.5)
        made = self.slow(path, speed=0.25, fps=25)
        self.assertFalse(made["props"]["new_pictures"])
        places = self.places(made["path"])
        self.assertEqual(len(places), 200)
        self.assertAlmostEqual(places[150] - places[50], 50, delta=2)

    def test_a_long_video_is_refused_only_when_it_would_take_hours(self):
        path = self.clip("long.mp4", "-f", "lavfi", "-i", "color=red:s=32x32:d=70:r=2", "-pix_fmt", "yuv420p")
        with self.assertRaisesRegex(adapter.Stop, "would last 140 s"):
            self.slow(path)
        repeated = self.slow(path, method="repeat")["props"]
        self.assertAlmostEqual(repeated["duration"], 140, delta=1)
        self.assertFalse(repeated["new_pictures"])
        camera = self.slow(path, fps=1)["props"]
        self.assertAlmostEqual(camera["duration"], 140, delta=1)
        self.assertFalse(camera["new_pictures"])


class GreenScreenTests(VideoFixture):
    """An orange figure in front of a screen that is a little darker towards the corners."""

    def filmed(self, screen="0x2ca04a", size="320x180"):
        return self.clip(f"{screen}.mp4", "-f", "lavfi", "-i", f"color={screen}:s={size}:d=1:r=10", "-f", "lavfi", "-i",
                         "color=0xd9a07a:s=80x120:d=1:r=10", "-f", "lavfi", "-i", "sine=d=1", "-filter_complex",
                         "[0]vignette=a=0.4[b];[b][1]overlay=x=(W-w)/2:y=H-h", "-map", "2:a", "-pix_fmt", "yuv420p")

    def key(self, path, settings=None, **others):
        out = tempfile.mkdtemp(dir=self.dir)
        return adapter.video_composite_green_screen(path, settings or {}, out, **others)["video"]

    def near(self, color, wanted, reach=26):
        self.assertTrue(all(abs(a - b) <= reach for a, b in zip(color, wanted)), (color, wanted))

    def test_green_and_blue_screens_become_a_new_background(self):
        scene = self.clip("scene.png", "-f", "lavfi", "-i", "color=0x802060:s=100x100", "-frames:v", "1")
        for screen in ("0x2ca04a", "0x1030d0"):
            video = self.key(self.filmed(screen), background=scene)
            self.assertEqual((video["props"]["width"], video["props"]["height"], video["props"]["has_audio"]), (320, 180, True))
            self.assertAlmostEqual(video["props"]["duration"], 1, delta=0.15)
            for picture in self.pixels(video["path"], 16, 9):
                self.near(picture[0], (0x80, 0x20, 0x60))
                self.near(picture[15], (0x80, 0x20, 0x60))
                self.near(picture[5 * 16 + 8], (0xd9, 0xa0, 0x7a))

    def test_a_background_picture_that_cannot_be_read_is_refused_at_once(self):
        # its size can still be read, so only decoding it finds the damage
        cut = cut_off_jpeg(os.path.join(self.dir, "whole.jpg"), os.path.join(self.dir, "cut.jpg"))
        with self.assertRaisesRegex(adapter.Stop, "cannot be read"):
            self.key(self.filmed(), background=cut)

    def test_without_a_background_it_is_transparent(self):
        video = self.key(self.filmed())
        self.assertEqual(video["format"], "webm")
        picture = self.pixels(video["path"], 16, 9, "-c:v", "libvpx-vp9")[5]
        self.assertLess(picture[0][3], 12)
        self.assertGreater(picture[5 * 16 + 8][3], 243)

    def test_a_short_moving_background_starts_again(self):
        scene = self.clip("scene.mp4", "-f", "lavfi", "-i", "color=0x4040c0:s=64x64:d=0.4:r=25", "-pix_fmt", "yuv420p")
        video = self.key(self.filmed(), background=scene)
        self.assertAlmostEqual(video["props"]["duration"], 1, delta=0.15)
        self.near(self.pixels(video["path"], 16, 9)[-1][0], (0x40, 0x40, 0xc0))

    def test_subsecond_videos_are_detected_and_looped(self):
        short = self.clip("short.mp4", "-f", "lavfi", "-i", "color=0x2ca04a:s=160x90:d=0.12:r=25")
        self.assertEqual(len(self.pixels(self.key(short)["path"], 1, 1)), 3)
        scene = self.clip("tiny.mp4", "-f", "lavfi", "-i", "color=0x4040c0:s=64x64:d=0.12:r=25")
        frames = self.pixels(self.key(self.filmed(), background=scene)["path"], 16, 9)
        self.assertEqual(len(frames), 10)
        self.near(frames[-1][0], (0x40, 0x40, 0xc0))

    def test_a_given_colour_works_in_hd_too(self):
        scene = self.clip("scene.png", "-f", "lavfi", "-i", "color=0x802060:s=100x100", "-frames:v", "1")
        video = self.key(self.filmed(size="1280x720"), {"color": "#2ca04a"}, background=scene)
        self.near(self.pixels(video["path"], 16, 9)[3][0], (0x80, 0x20, 0x60))

    def test_no_screen_and_gray_are_refused(self):
        plain = self.clip("plain.mp4", "-f", "lavfi", "-i", "color=0xa08070:s=160x90:d=0.5", "-pix_fmt", "yuv420p")
        with self.assertRaisesRegex(adapter.Stop, "no even green or blue screen"):
            self.key(plain)
        with self.assertRaisesRegex(adapter.Stop, "close to gray"):
            self.key(plain, {"color": "#808080"})

    def test_a_background_video_with_no_decodable_frame_is_refused_quickly(self):
        scene = self.clip("faststart.mp4", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=3",
                          "-pix_fmt", "yuv420p", "-movflags", "+faststart")
        broken = os.path.join(self.dir, "broken.mp4")
        with open(scene, "rb") as source, open(broken, "wb") as target:
            target.write(source.read(3000))
        self.assertTrue(adapter._probe(broken)["has_video"])     # the header looks fine
        start = time.time()
        with self.assertRaises(adapter.Stop) as caught:
            self.key(self.filmed(), background=broken)
        self.assertEqual(caught.exception.code, "video.no-background")
        self.assertIn("no picture can be decoded", str(caught.exception))
        self.assertTrue(caught.exception.fix)
        self.assertLess(time.time() - start, 15)

    def test_a_background_that_cannot_be_probed_in_time_is_refused(self):
        scene = self.clip("slow.mp4", "-f", "lavfi", "-i", "color=0x4040c0:s=64x64:d=0.4:r=25")
        with patch.object(adapter.subprocess, "run", side_effect=subprocess.TimeoutExpired("ffmpeg", 30)):
            with self.assertRaises(adapter.Stop) as caught:
                adapter._loopable_background(scene)
        self.assertEqual(caught.exception.code, "video.no-background")
        self.assertIn("no picture can be decoded", str(caught.exception))

    def test_the_last_progress_count_is_the_decoded_frame_count(self):
        self.assertEqual(adapter._progress_frame_count(""), 0)
        self.assertEqual(adapter._progress_frame_count("frame=0\nprogress=end\n"), 0)
        progress = ("frame=0\nfps=0.0\nprogress=continue\n"
                    "frame=1\nfps=25.0\nprogress=continue\n"
                    "frame=1\nprogress=end\n")
        self.assertEqual(adapter._progress_frame_count(progress), 1)
        self.assertEqual(adapter._progress_frame_count("frame=  12 \n"), 12)

    def test_stderr_text_and_an_early_zero_do_not_decide_the_background(self):
        # A title or an intermediate stats line in stderr can contain frame=1 while no frame decoded.
        spoofed = subprocess.CompletedProcess(
            ["ffmpeg"], 0, stdout="frame=0\nprogress=end\n",
            stderr="title=frame=1\nframe=1\rframe=0\n")
        with patch.object(adapter.subprocess, "run", return_value=spoofed) as run:
            with self.assertRaises(adapter.Stop) as caught:
                adapter._loopable_background("spoofed.mp4")
        self.assertEqual(caught.exception.code, "video.no-background")
        command = run.call_args.args[0]
        self.assertIn("-progress", command)
        self.assertEqual(command[command.index("-progress") + 1], "pipe:1")
        self.assertEqual(run.call_args.kwargs["timeout"], 30)

        # Progress reports zero first and the decoded frame only in its final block: that background is readable.
        recovered = subprocess.CompletedProcess(
            ["ffmpeg"], 0, stdout="frame=0\nprogress=continue\nframe=1\nprogress=end\n", stderr="")
        with patch.object(adapter.subprocess, "run", return_value=recovered):
            adapter._loopable_background("recovered.mp4")


class BeforeAfterTests(VideoFixture):
    """The first version is red, the second blue, so each point shows which of them is seen."""

    def still(self, name, color, size="160x90"):
        return self.clip(name, "-f", "lavfi", "-i", f"color={color}:s={size}", "-frames:v", "1")

    def film(self, name, color, seconds=2.0, size="160x90", tone=0):
        sound = ["-f", "lavfi", "-i", f"sine={tone}:d={seconds}"] if tone else []
        return self.clip(name, "-f", "lavfi", "-i", f"color={color}:s={size}:d={seconds}:r=20", *sound, "-pix_fmt", "yuv420p")

    def compare(self, before, after, video=False, **settings):
        settings = {"before_label": "", "after_label": "", **settings}
        make = adapter.video_composite_before_after if video else adapter.image_effects_before_after
        return make(before, settings, tempfile.mkdtemp(dir=self.dir), after)["video"]

    def shares(self, video, down=False):
        """How much of the picture still shows the first version, for every frame."""
        wide, high = (1, 90) if down else (160, 1)
        # Stay away from the round handle in the middle of the line.
        crop = "crop=8:90:0:0" if down else "crop=160:8:0:0"
        data = subprocess.run([FFMPEG, "-v", "error", "-i", video["path"], "-vf", f"{crop},scale={wide}:{high}:flags=area,format=rgb24",
                               "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
        count = wide * high
        return [sum(data[at + n * 3] > 150 and data[at + n * 3 + 2] < 100 for n in range(count)) / count for at in range(0, len(data), count * 3)]

    def test_the_line_goes_there_and_back(self):
        red, blue = self.still("a.png", "red"), self.still("b.png", "blue")
        for down in (False, True):
            video = self.compare(red, blue, sweep=1, hold=0.5, fps=20, direction="down" if down else "sideways")
            self.assertEqual((video["props"]["width"], video["props"]["height"], video["props"]["has_audio"]), (160, 90, False))
            seen = self.shares(video, down)
            self.assertEqual(len(seen), 60)
            for at, share in ((0, 1), (9, 1), (20, 0.5), (31, 0), (39, 0), (50, 0.5), (59, 1)):
                self.assertAlmostEqual(seen[at], share, delta=0.06, msg=f"picture {at}")
            self.assertEqual(seen[10:30], sorted(seen[10:30], reverse=True))

    def test_once_and_middle(self):
        red, blue = self.still("a.png", "red"), self.still("b.png", "blue")
        once = self.shares(self.compare(red, blue, movement="once", sweep=1, hold=0.5, fps=20))
        self.assertEqual(len(once), 40)
        self.assertAlmostEqual(once[0], 1, delta=0.03)
        self.assertAlmostEqual(once[-1], 0, delta=0.03)
        still = self.shares(self.compare(red, blue, movement="middle", duration=1, fps=10))
        self.assertEqual(len(still), 10)
        self.assertTrue(all(abs(share - 0.5) < 0.05 for share in still))

    def test_a_short_video_still_shows_both_versions(self):
        for movement, last in (("back-and-forth", 1), ("once", 0)):
            video = self.compare(self.film("a.mp4", "red", 1), self.film("b.mp4", "blue", 2), True, movement=movement)
            self.assertAlmostEqual(video["props"]["duration"], 1, delta=0.1)
            seen = self.shares(video)
            self.assertGreater(seen[0], 0.95)
            self.assertLess(min(seen), 0.03)
            self.assertAlmostEqual(seen[-1], last, delta=0.1)

    def test_the_sound_that_was_asked_for(self):
        low, high = self.film("a.mp4", "red", 1, tone=300), self.film("b.mp4", "blue", 1, tone=1200)

        def crossings(video):
            data = array.array("h", subprocess.run([FFMPEG, "-v", "error", "-i", video["path"], "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                                                   capture_output=True, check=True).stdout)
            return sum((a < 0) != (b < 0) for a, b in zip(data[4000:12000], data[4001:12001]))
        self.assertAlmostEqual(crossings(self.compare(low, high, True)), 1200, delta=40)
        self.assertAlmostEqual(crossings(self.compare(low, high, True, sound="before")), 300, delta=20)
        self.assertFalse(self.compare(low, high, True, sound="none")["props"]["has_audio"])
        mute = self.compare(low, self.film("c.mp4", "blue", 1), True)
        self.assertEqual((mute["props"]["sound_from"], mute["props"]["has_audio"]), ("before", True))

    def test_the_bigger_version_sets_the_size(self):
        small, big = self.still("a.png", "red"), self.still("b.png", "blue", "640x360")
        props = self.compare(small, big, duration=0.2)["props"]
        self.assertEqual((props["width"], props["height"], props["cropped"]), (640, 360, False))
        props = self.compare(small, big, duration=0.2, largest_side=300)["props"]
        self.assertEqual((props["width"], props["height"]), (300, 168))
        self.assertTrue(self.compare(small, self.still("c.png", "blue", "200x200"), duration=0.2)["props"]["cropped"])

    def test_labels_and_a_cutout_on_white(self):
        cutout = self.clip("cut.png", "-f", "lavfi", "-i", "color=green@0:s=320x180,format=rgba", "-frames:v", "1")
        red = self.still("a.png", "red", "320x180")
        plain = self.compare(red, cutout, movement="middle", duration=0.2)
        words = self.compare(red, cutout, movement="middle", duration=0.2, before_label="It's 50%: raw", after_label="B\\W")
        picture, named = (self.pixels(video["path"], 32, 18)[0] for video in (plain, words))
        self.assertTrue(all(value > 245 for value in picture[4 * 32 + 28][:3]), picture[4 * 32 + 28])
        self.assertNotEqual(picture[32 + 2], named[32 + 2])
        self.assertNotEqual(picture[32 + 29], named[32 + 29])

    def test_a_phone_photo_stands_upright(self):
        photo = self.still("a.jpg", "red", "300x200")
        with open(photo, "rb") as f:
            data = f.read()
        turned = b"Exif\0\0MM\0*" + struct.pack(">IHHHIHHI", 8, 1, 0x0112, 3, 1, 6, 0, 0)
        with open(photo, "wb") as f:
            f.write(data[:2] + b"\xff\xe1" + struct.pack(">H", len(turned) + 2) + turned + data[2:])
        props = self.compare(photo, self.still("b.png", "blue", "200x300"), duration=0.2)["props"]
        self.assertEqual((props["width"], props["height"], props["cropped"]), (200, 300, False))

    def test_an_animation_and_a_sound_file_are_refused(self):
        red = self.still("a.png", "red")
        moving = self.clip("m.gif", "-f", "lavfi", "-i", "testsrc=s=64x64:d=1:r=5")
        with self.assertRaisesRegex(adapter.Stop, "second picture is an animation"):
            self.compare(red, moving)
        with self.assertRaisesRegex(adapter.Stop, "second file has no picture"):
            self.compare(self.film("a.mp4", "red"), self.clip("s.wav", "-f", "lavfi", "-i", "sine=d=1"), True)


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_time_slice import FeatherTests, TimeSliceTests  # noqa: E402, F401

class PercentInFolderNameTests(VideoFixture):
    """FFmpeg reads %d and the like in a path as part of a numbering, also in the folder's name."""

    def test_numbered_files_work_in_a_folder_with_a_percent_sign(self):
        video = self.clip("a.mp4", "-f", "lavfi", "-i", "testsrc=s=64x64:d=3:r=10", "-pix_fmt", "yuv420p")
        sound = self.clip("s.wav", "-f", "lavfi", "-i", "sine=d=3")
        for name, run, source, settings in (
                ("split audio", adapter.audio_edit_split, sound, {"segment_seconds": 1}),
                ("extract frames", adapter.video_frames_extract, video, {"fps": 5}),
                ("split video", adapter.video_timeline_split, video, {"segment_seconds": 1}),
                ("reverse", adapter.video_timeline_reverse, video, {})):
            out = tempfile.mkdtemp(prefix="100% done %d ", dir=os.path.dirname(video))
            with self.subTest(name):
                made = run(source, settings, out)
                self.assertTrue(all(os.path.getsize(item["path"]) for item in made.values()))

    def test_numbered_escapes_folder_percent_only(self):
        path = adapter._numbered(os.path.join("/tmp", "100% done %d"), "frame_%04d.png")
        self.assertEqual(path, os.path.join("/tmp", "100%% done %%d", "frame_%04d.png"))
        self.assertEqual(path % 7, os.path.join("/tmp", "100% done %d", "frame_0007.png"))


if __name__ == "__main__":
    unittest.main()
