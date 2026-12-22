"""Provider tests for FFmpeg adapter, run inside its own isolated environment.

    .cw/envs/ffmpeg/bin/python -I providers/ffmpeg/tests/test_adapter.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
import zipfile

import imageio_ffmpeg

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import camera  # noqa: E402

ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


def face(path, start=0.0, end=4.0, size=60):
    """A face whose middle is at path(t), seen eight times a second."""
    times = [start + n / 8 for n in range(int((end - start) * 8) + 1)]
    return [(t, path(t) - size / 2, path(t) + size / 2) for t in times]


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

    def invoke(self, cap, port, path, settings=None):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        fmt = os.path.splitext(path)[1].lstrip(".")
        return self.call({"method": "invoke", "params": {
            "capability": cap, "settings": settings or {},
            "inputs": {port: {"path": path, "format": fmt}},
            "output_dir": out_dir,
        }})[0]

    def test_describe_reports_bindings(self):
        res = self.call({"method": "describe"})[0]["result"]
        self.assertEqual(res["provider"], "ffmpeg")
        self.assertEqual(len(res["bindings"]), 61)
        self.assertIn("video.analyze.detect-scenes@1", res["bindings"])

    def test_scene_cuts_stay_relative_to_first_frame_across_resolution_changes(self):
        clip = os.path.join(self.tmp, "changing resolution.mp4")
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

    def test_concat_preserves_sound_after_a_silent_clip(self):
        muted = self.invoke("video.audio.mute@1", "video", self.video)["result"]["outputs"]["video"]["path"]
        res = self.invoke("video.timeline.concat@1", "video", muted, {"extra_videos": self.video})
        video = res["result"]["outputs"]["video"]["path"]
        samples = subprocess.check_output([FFMPEG, "-v", "error", "-i", video, "-vn", "-f", "u8",
                                           "-ar", "8000", "-ac", "1", "-"])
        self.assertEqual(max(samples[:8000]), 128)
        self.assertGreater(max(samples[20000:]), 130)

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
        with open(faces, "w", encoding="utf-8") as f:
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

    def test_audio_analysis_and_processing(self):
        loud = self.invoke("audio.analyze.loudness@1", "audio", self.audio)
        self.assertIn("integrated_lufs", loud["result"]["outputs"]["loudness"]["props"])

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

    def test_silence_removal_preserves_short_sounds(self):
        res = self.invoke("audio.edit.remove-silence@1", "audio", self.audio, {"min_duration": 1})
        self.assertAlmostEqual(res["result"]["outputs"]["audio"]["props"]["duration"], 2, delta=0.02)

    def test_spectrogram_size_includes_legend(self):
        res = self.invoke("audio.analyze.spectrogram@1", "audio", self.audio, {"width": 320, "height": 120})
        props = res["result"]["outputs"]["image"]["props"]
        self.assertEqual((props["width"], props["height"]), (320, 120))

    def test_trim_rejects_reversed_times_but_zero_keeps_remainder(self):
        for cap, port, path in (("audio.edit.trim@1", "audio", self.audio), ("video.timeline.trim@1", "video", self.video)):
            bad = self.invoke(cap, port, path, {"start": 1, "end": 0.5})
            self.assertIn("end", bad["error"]["message"])
            good = self.invoke(cap, port, path, {"start": 1, "end": 0})
            self.assertAlmostEqual(good["result"]["outputs"][port]["props"]["duration"], 1, delta=0.1)

    def test_normalize_keeps_the_input_sample_rate(self):
        res = self.invoke("audio.master.normalize@1", "audio", self.audio)
        self.assertEqual(res["result"]["outputs"]["audio"]["props"]["sample_rate"], 16000)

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

    def test_ogg_from_low_sample_rate_audio(self):
        for cap, port, path in (("audio.format.convert@1", "audio", self.audio),
                                ("video.audio.extract@1", "video", self.video)):
            res = self.invoke(cap, port, path, {"format": "ogg"})
            props = res["result"]["outputs"]["audio"]["props"]
            self.assertEqual(props["sample_rate"], 16000)
            self.assertAlmostEqual(props["duration"], 2, delta=0.1)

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

        def picture_hash(path):
            return subprocess.check_output([
                FFMPEG, "-v", "error", "-i", path, "-map", "0:v:0", "-c:v", "copy", "-f", "hash", "-",
            ])

        self.assertEqual(picture_hash(video["path"]), picture_hash(clip))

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


if __name__ == "__main__":
    unittest.main()
