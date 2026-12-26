"""Provider tests, run inside the tool's own isolated environment.

    .cw/envs/deepfilternet/bin/python -I providers/deepfilternet/tests/test_adapter.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import imageio_ffmpeg
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTER = os.path.join(os.path.dirname(HERE), "src", "adapter.py")
VOICE = os.path.join(HERE, "..", "..", "..", "conformance", "fixtures", "audio", "speech.flac")
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
RATE = 48000
sys.path.insert(0, os.path.dirname(ADAPTER))
import adapter  # noqa: E402


def ffmpeg(*args):
    return subprocess.run([FFMPEG, "-hide_banner", "-y", "-nostdin", *args], check=True, capture_output=True,
                          text=True, encoding="utf-8", errors="replace").stderr


def loudness(sound):
    return 10 * np.log10(np.mean(np.square(sound)) + 1e-20)


def likeness(sound, voice):
    """How far the voice stands above everything else in the sound, in dB, whatever its volume."""
    share = np.vdot(sound, voice) / np.vdot(voice, voice)
    return loudness(share * voice) - loudness(sound - share * voice)


class SpeechTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.voice = self.read(VOICE)

    def path(self, name):
        return os.path.join(self.tmp, name)

    def read(self, path, channels=1):
        """What the file sounds like, at 48 kHz."""
        out = self.path("read.raw")
        ffmpeg("-i", path, "-map", "0:a:0", "-ar", str(RATE), "-ac", str(channels), "-f", "f32le", out)
        sound = np.fromfile(out, "<f4").reshape(-1, channels).astype(float)
        return sound[:, 0] if channels == 1 else sound

    def write(self, name, sound, *args):
        sound = np.asarray(sound, "<f4")
        raw = self.path("write.raw")
        sound.tofile(raw)
        ffmpeg("-f", "f32le", "-ar", str(RATE), "-ac", str(1 if sound.ndim == 1 else sound.shape[1]), "-i", raw, *args, self.path(name))
        return self.path(name)

    def noise(self, length, level=0.05, seed=1):
        """A steady hiss with the low rumble of a road in it."""
        hiss = np.random.default_rng(seed).normal(0, 1, length)
        rumble = np.convolve(hiss, np.ones(48) / 48, "same") * 3
        return level * (hiss + rumble) / 2

    def keep(self, name, data):
        with open(self.path(name), "wb") as f:
            f.write(data)
        return self.path(name)

    def decoded(self, path):
        with tempfile.TemporaryDirectory(dir=self.tmp) as work:
            sound = adapter._decode(path, work)
            length, sound.data = sound.length, None
        return length

    def ask(self, path, **settings):
        out = tempfile.mkdtemp(dir=self.tmp)
        reply = adapter.invoke({"capability": "audio.restore.enhance-speech@1", "inputs": {"audio": {"path": path}},
                                "settings": {"reduction_db": 100, **settings}, "output_dir": out})["outputs"]["audio"]
        self.assertEqual(os.listdir(out), ["audio.wav"])        # nothing half-made is left behind
        return reply

    def clean(self, path, channels=1, **settings):
        return self.read(self.ask(path, **settings)["path"], channels)

    def refuse(self, path, code, **settings):
        out = tempfile.mkdtemp(dir=self.tmp)
        with self.assertRaises(adapter.Stop) as caught:
            adapter.enhance_speech(path, {"reduction_db": 100, **settings}, out)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(os.listdir(out), [])
        return str(caught.exception)

    def test_noise_goes_and_the_voice_stays(self):
        voice = np.concatenate([self.clean(VOICE), np.zeros(RATE)])     # the recording is from 1961 and has a hiss of its own
        noisy = voice + self.noise(len(voice), 0.1)
        cleaned = self.clean(self.write("noisy.wav", noisy))
        self.assertGreater(likeness(cleaned, voice), likeness(noisy, voice) + 5)
        pause = slice(-RATE // 2, None)
        self.assertLess(loudness(cleaned[pause]), loudness(noisy[pause]) - 20)

    def test_a_voice_in_very_loud_noise_is_kept(self):
        """The network hears more of it when the recording is loud."""
        noisy = self.voice + self.noise(len(self.voice), 1)
        self.assertGreater(likeness(self.clean(self.write("street.wav", noisy, "-c:a", "pcm_f32le")), self.voice), likeness(noisy, self.voice) + 15)

    def test_sound_stays_in_step_and_keeps_its_length(self):
        for rate in (8000, 16000, 44100, 48000, 96000):
            for seconds in (1, 1.2345):
                with self.subTest(rate=rate, seconds=seconds):
                    count = round(seconds * rate)
                    path = self.path("in.wav")
                    ffmpeg("-ss", "0.5", "-i", VOICE, "-af", f"aresample={rate},atrim=end_sample={count}", path)
                    out = self.ask(path)
                    self.assertEqual(out["props"]["sample_rate"], rate)
                    raw = self.path("count.raw")
                    ffmpeg("-i", out["path"], "-f", "s16le", raw)
                    self.assertEqual(os.path.getsize(raw) // 2, count)
        cleaned = self.clean(VOICE)
        shift = np.argmax(np.correlate(cleaned[RATE:2 * RATE], self.voice[RATE + 2000:2 * RATE - 2000], "valid")) - 2000
        self.assertLessEqual(abs(shift), 5)                     # a thousandth of a second is 48

    def test_a_quiet_recording_is_not_mistaken_for_silence(self):
        normal = self.clean(VOICE)
        for quieter in (20, 40, 60):
            with self.subTest(quieter=quieter):
                cleaned = self.clean(self.write("quiet.wav", self.voice * 10 ** (-quieter / 20), "-c:a", "pcm_f32le"))
                self.assertAlmostEqual(loudness(cleaned), loudness(normal) - quieter, delta=1)
                self.assertGreater(likeness(cleaned, normal), 20)

    def test_a_soft_speaker_after_a_loud_one_is_kept(self):
        half = np.concatenate([self.voice] * 3)
        both = np.concatenate([half, half / 100])               # 40 dB softer
        cleaned = self.clean(self.write("two.wav", both, "-c:a", "pcm_f32le"))
        soft = cleaned[-len(self.voice):]
        self.assertAlmostEqual(loudness(soft), loudness(self.clean(VOICE)) - 40, delta=2)

    def test_a_click_does_not_hide_a_quiet_voice(self):
        sound = self.voice / 300
        sound[1000:1003] = 1
        cleaned = self.clean(self.write("click.wav", sound, "-c:a", "pcm_f32le"))[RATE:]
        self.assertAlmostEqual(loudness(cleaned), loudness(self.clean(VOICE)[RATE:] / 300), delta=1)

    def test_a_long_recording_has_no_seams(self):
        long = np.concatenate([self.voice] * 7)                 # over a minute, so it is cleaned in sections
        noisy = long + self.noise(len(long), 0.02)
        path = self.write("long.wav", noisy, "-c:a", "pcm_f32le")
        with mock.patch.object(adapter, "SECTION", 10 ** 9):
            whole = self.clean(path)
        cleaned = self.clean(path)
        self.assertEqual(len(cleaned), len(whole))
        around = slice(adapter.SECTION - RATE, adapter.SECTION + RATE)
        self.assertGreater(likeness(cleaned[around], whole[around]), 20)
        jumps = np.abs(np.diff(cleaned))
        self.assertLessEqual(jumps[adapter.SECTION - 50:adapter.SECTION + 50].max(), np.abs(np.diff(whole)).max() * 1.2)

    def test_the_same_recording_gives_the_same_result(self):
        path = self.write("again.wav", np.concatenate([self.voice] * 6) + self.noise(6 * len(self.voice)))
        results = []
        for workers in (1, 3):
            with mock.patch.object(os, "cpu_count", return_value=workers), open(self.ask(path)["path"], "rb") as f:
                results.append(f.read())
        self.assertEqual(*results)

    def test_every_channel_stays_in_its_place(self):
        left, right = self.voice, self.voice * 0.25
        path = self.write("stereo.wav", np.stack([left, right], 1) + self.noise(len(left), 0.01)[:, None])
        cleaned = self.clean(path, 2)
        self.assertAlmostEqual(loudness(cleaned[:, 0]) - loudness(cleaned[:, 1]), 12, delta=2)
        silent = np.zeros_like(left)
        path = self.write("surround.wav", np.stack([silent, silent, left, silent, silent, silent], 1), "-channel_layout", "5.1")
        out = self.ask(path)
        self.assertEqual(out["props"]["channels"], 6)
        self.assertIn("5.1", ffmpeg("-i", out["path"], "-f", "null", "-"))
        levels = [loudness(channel) for channel in self.read(out["path"], 6).T]
        self.assertEqual(int(np.argmax(levels)), 2)
        self.assertGreater(levels[2], sorted(levels)[-2] + 40)

    def test_a_voice_in_one_channel_does_not_depend_on_the_others(self):
        silent, hiss = np.zeros_like(self.voice), self.noise(len(self.voice), 0.01)
        alone = loudness(self.clean(VOICE))
        for other in (silent, hiss):
            cleaned = self.clean(self.write("right.wav", np.stack([other, self.voice], 1)), 2)
            self.assertAlmostEqual(loudness(cleaned[:, 1]), alone, delta=0.5)
            self.assertLess(loudness(cleaned[:, 0]), alone - 40)

    def test_the_end_of_a_word_is_not_played_after_a_pause(self):
        word = self.voice[RATE // 2:RATE * 3 // 2]
        cleaned = self.clean(self.write("pause.wav", np.concatenate([word, np.zeros(RATE), word])))
        self.assertLess(loudness(cleaned[RATE + 2000:2 * RATE - 100]), loudness(cleaned) - 40)
        self.assertAlmostEqual(loudness(cleaned[2 * RATE:]), loudness(cleaned[:RATE]), delta=1)

    def test_words_after_complete_silence_are_kept(self):
        """Edited podcasts and muted calls are full of it."""
        for pause, seconds in ((1, 0.5), (2.5, 1.5)):
            with self.subTest(pause=pause):
                silent = np.zeros(int(pause * RATE))
                words = self.voice[RATE // 2:][:int(seconds * RATE)]
                cleaned = self.clean(self.write("muted.wav", np.concatenate([silent, words, silent])))
                self.assertGreater(loudness(cleaned[len(silent):][:len(words)]), loudness(words) - 5)

    def test_complete_silence_stays_silent(self):
        words = self.voice[RATE // 2:RATE * 3 // 2]
        path = self.write("muted.wav", np.concatenate([words, np.zeros(2 * RATE), words]))
        for reduction in (12, 100):
            with self.subTest(reduction=reduction):
                pause = self.clean(path, reduction_db=reduction)[RATE + RATE // 50:3 * RATE - RATE // 50]
                self.assertEqual(np.abs(pause).max(), 0)

    def test_a_very_short_word_is_a_voice(self):
        word = self.voice[int(0.65 * RATE):int(0.77 * RATE)]        # the vowel of "up" or "off" lasts no longer
        cleaned = self.clean(self.write("up.wav", np.concatenate([np.zeros(RATE // 2), word, np.zeros(RATE // 2)])))
        self.assertAlmostEqual(loudness(cleaned[RATE // 2:][:len(word)]), loudness(word), delta=2)

    def test_a_word_cut_out_of_a_recording_is_kept(self):
        """Nothing around it tells the network what is voice and what is room."""
        for start, end in ((8.09, 8.58), (8.14, 8.53), (8.19, 8.48), (9.82, 9.99)):
            with self.subTest(start=start):
                word = self.voice[int(start * RATE):int(end * RATE)]
                self.assertGreater(loudness(self.clean(self.write("word.wav", word))), loudness(word) - 5)

    def test_a_result_that_lost_most_of_the_voice_is_refused(self):
        real = adapter._clean_section

        def lose(*args):
            kept, loudest = real(*args)
            return kept / 10, loudest / 10

        with mock.patch.object(adapter, "_clean_section", lose):
            self.refuse(VOICE, "audio.no-speech")

    def test_less_reduction_keeps_some_of_the_room(self):
        noisy = np.concatenate([self.voice, np.zeros(2 * RATE)]) + self.noise(len(self.voice) + 2 * RATE)
        path = self.write("room.wav", noisy)
        room = slice(-RATE, None)
        self.assertAlmostEqual(loudness(noisy[room]) - loudness(self.clean(path, reduction_db=12)[room]), 12, delta=2)

    def test_everyday_formats_and_a_song_cover(self):
        whole = loudness(self.clean(VOICE))
        for name, args in (("a.mp3", ()), ("a.m4a", ()), ("a.ogg", ()), ("a.opus", ()), ("a.flac", ()), ("a.aac", ()), ("a.aiff", ()),
                           ("s24.wav", ("-c:a", "pcm_s24le")), ("نوٹ é.wav", ())):
            with self.subTest(name=name):
                cleaned = self.clean(self.write(name, self.voice, *args))
                self.assertAlmostEqual(len(cleaned) / RATE, len(self.voice) / RATE, delta=0.1)
                self.assertAlmostEqual(loudness(cleaned), whole, delta=0.5)
        ffmpeg("-f", "lavfi", "-i", "color=red:s=64x64", "-frames:v", "1", self.path("cover.png"))
        ffmpeg("-i", self.path("cover.png"), "-i", VOICE, "-c:v", "copy", "-disposition:v", "attached_pic", self.path("cover.mp3"))
        self.assertAlmostEqual(loudness(self.clean(self.path("cover.mp3"))), whole, delta=1.5)

    def test_the_title_of_a_recording_is_kept(self):
        path = self.write("named.flac", self.voice, "-metadata", "title=Interview", "-metadata", "artist=Ayesha")
        report = ffmpeg("-i", self.ask(path)["path"], "-f", "null", "-")
        self.assertRegex(report, r"title\s*: Interview")
        self.assertRegex(report, r"artist\s*: Ayesha")

    def test_sound_louder_than_full_scale_is_not_flattened(self):
        cleaned = self.clean(self.write("hot.wav", self.voice / np.abs(self.voice).max() * 2, "-c:a", "pcm_f32le"))
        self.assertGreater(likeness(cleaned, self.clean(VOICE)), 20)
        self.assertGreater(np.abs(cleaned).max(), 1.5)

    def test_a_sudden_shout_is_not_flattened(self):
        sound, shout = self.voice / 20, slice(RATE * 4 // 5, RATE * 43 // 50)
        sound[shout] *= 15
        cleaned = self.clean(self.write("shout.wav", sound, "-c:a", "pcm_f32le"))
        self.assertGreater(np.abs(cleaned[shout]).max(), np.abs(sound[shout]).max() * 0.7)

    def test_a_recording_with_no_voice_is_refused_instead_of_emptied(self):
        self.assertIn("no voice", self.refuse(self.write("hiss.wav", self.noise(3 * RATE)), "audio.no-speech"))
        for frequency in (100, 440):
            wave = 0.2 * np.sin(2 * np.pi * frequency * np.arange(3 * RATE) / RATE)
            self.refuse(self.write("tone.wav", wave), "audio.no-speech")
        self.refuse(self.write("silence.wav", np.zeros(RATE)), "audio.silent")
        self.assertEqual(len(self.clean(self.write("hiss.wav", self.noise(3 * RATE)), reduction_db=20)), 3 * RATE)

    def test_broken_sound_is_refused(self):
        sound = self.voice.copy()
        sound[2000] = np.nan
        self.refuse(self.write("nan.wav", sound, "-c:a", "pcm_f32le"), "audio.unreadable")
        for name, content in (("empty.wav", b""), ("text.mp3", b"not sound at all " * 50)):
            with open(self.path(name), "wb") as f:
                f.write(content)
            self.refuse(self.path(name), "audio.unreadable")
        ffmpeg("-f", "lavfi", "-i", "color=red:s=64x64:d=1", self.path("mute.mp4"))
        self.refuse(self.path("mute.mp4"), "audio.no-sound")

    def test_a_recording_that_was_cut_off_or_lost_a_part_is_refused(self):
        voice = np.concatenate([self.voice] * 3)
        for name, *args in (("whole.wav",), ("whole.flac",), ("whole.mp3",), ("whole.m4a", "-movflags", "+faststart"), ("whole.aiff",), ("whole.aac",), ("whole.w64",),
                            ("whole.ogg", "-c:a", "libvorbis"), ("whole.opus", "-c:a", "libopus"), ("whole.webm", "-c:a", "libopus")):
            with open(self.write(name, voice, *args), "rb") as f:
                data = f.read()
            self.assertLess(abs(self.decoded(self.path(name)) - len(voice)), RATE // 10, name)
            for keep in (0.5, 0.95):
                with self.subTest(name=name, keep=keep):
                    self.refuse(self.keep(f"cut-{name}", data[:int(len(data) * keep)]), "audio.incomplete")
            if name not in ("whole.wav", "whole.w64", "whole.aiff", "whole.aac"):        # these have nothing to tell a gap by
                with self.subTest(name=name, gap=True):
                    middle, gap = len(data) // 2, len(data) // 10
                    self.refuse(self.keep(f"gap-{name}", data[:middle] + bytes(gap) + data[middle + gap:]), "audio.incomplete")
        with open(self.path("whole.wav"), "rb") as f:
            data = f.read()
        self.refuse(self.keep("block.wav", data[:data.index(b"data") + 8 + 4096 * 9]), "audio.incomplete")      # cut where nothing looks torn
        size = data.index(b"data") + 4
        length = int.from_bytes(data[size:size + 4], "little")
        whole = data[:size] + (length + size + 4).to_bytes(4, "little") + data[size + 4:]       # some programs count the header too
        self.assertEqual(self.decoded(self.keep("counted.wav", whole)), len(voice))

    def test_ogg_cut_at_a_page_boundary_is_refused(self):
        voice = np.tile(self.voice, 2)
        for ext, codec in (("ogg", "libvorbis"), ("opus", "libopus")):
            with self.subTest(codec=codec):
                path = self.write(f"whole.{ext}", voice, "-c:a", codec)
                with open(path, "rb") as f:
                    data = f.read()
                self.assertAlmostEqual(self.decoded(path), len(voice), delta=RATE // 10)
                # Locate the final page by walking complete headers and lacing tables.
                start = end = 0
                while end < len(data):
                    start = end
                    self.assertEqual(data[start:start + 4], b"OggS")
                    payload = start + 27 + data[start + 26]
                    end = payload + sum(data[start + 27:payload])
                self.assertEqual(end, len(data))
                self.assertTrue(data[start + 5] & 4)
                with self.assertRaises(adapter.Stop) as caught:
                    self.decoded(self.keep(f"no-end.{ext}", data[:start]))
                self.assertEqual(caught.exception.code, "audio.incomplete")

    def test_a_recording_that_does_not_say_how_long_it_is_is_cleaned(self):
        """Programs that write while they record cannot go back to fill in the length."""
        self.write("voice.wav", self.voice)
        for name in ("live.wav", "live.flac", "live.webm", "live.mp3"):
            with self.subTest(name=name):
                done = subprocess.run([FFMPEG, "-v", "error", "-i", self.path("voice.wav"), "-f", name[5:], "-"], capture_output=True, check=True)
                self.assertLess(abs(self.decoded(self.keep(name, done.stdout)) - len(self.voice)), RATE // 10)
        with open(self.path("live.wav"), "rb") as f:
            data = f.read()
        size = data.index(b"data") + 4
        for unknown in (0, 0x7FFFF000, 0x80000000):
            with self.subTest(unknown=unknown):
                live = self.keep("live.wav", data[:size] + unknown.to_bytes(4, "little") + data[size + 4:])
                self.assertEqual(self.decoded(live), len(self.voice))

    def test_a_few_samples_are_not_too_short(self):
        for count in (1, 10, 479, 481):
            with self.subTest(count=count):
                self.assertEqual(len(self.clean(self.write("tiny.wav", self.voice[40000:40000 + count]), reduction_db=20)), count)

    def test_a_failure_keeps_the_result_from_before(self):
        out = self.path("out")
        os.mkdir(out)
        adapter.enhance_speech(VOICE, {"reduction_db": 100}, out)
        with open(os.path.join(out, "audio.wav"), "rb") as f:
            before = f.read()
        with mock.patch.object(adapter, "_program", return_value=self.path("missing")), self.assertRaises(adapter.Stop):
            adapter.enhance_speech(VOICE, {"reduction_db": 100}, out)
        with open(os.path.join(out, "audio.wav"), "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(os.listdir(out), ["audio.wav"])

    def test_one_bad_request_does_not_stop_the_next(self):
        lines = ["{broken", "[]", '{"id": 2}', '{"id": 3, "method": "dance"}', '{"id": 4, "method": "invoke", "params": 5}',
                 '{"id": 5, "method": "invoke", "params": {"capability": "audio.edit.trim@1"}}', '{"id": 6, "method": "describe"}']
        reply = subprocess.run([sys.executable, "-I", ADAPTER], input="\n".join(lines), capture_output=True, text=True, check=True)
        replies = [json.loads(line) for line in reply.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [None, None, 2, 3, 4, 5, 6])
        self.assertEqual([r["error"]["code"] for r in replies[:6]], [-32700, -32600, -32600, -32601, -32000, -32000])
        self.assertEqual(replies[5]["error"]["data"]["code"], "provider.unsupported")
        with open(os.path.join(HERE, "..", "machine.yaml"), encoding="utf-8") as f:
            manifest = f.read()
        self.assertEqual(replies[6]["result"]["bindings"], re.findall(r"^  - (\S+@\d+)$", manifest, re.M))
        self.assertIn(f'version: "{replies[6]["result"]["upstream_version"]}"', manifest)


if __name__ == "__main__":
    unittest.main()
