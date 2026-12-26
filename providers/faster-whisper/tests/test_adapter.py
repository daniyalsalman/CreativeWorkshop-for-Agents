"""Provider tests, run inside the tool's own environment.

    .cw/envs/faster-whisper/bin/python -I providers/faster-whisper/tests/test_adapter.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import types
import unittest
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(ROOT, "providers", "faster-whisper", "src", "adapter.py")
SPEECH = os.path.join(ROOT, "conformance", "fixtures", "audio", "speech.flac")
TONE = os.path.join(ROOT, "conformance", "fixtures", "audio", "tone.wav")
sys.path.insert(0, os.path.dirname(ADAPTER))
import adapter  # noqa: E402
import numpy as np  # noqa: E402


class Transcribe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        calls = [(SPEECH, {"language": "auto"}), (TONE, {}), (TONE, {"language": "klingon"})]
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": "invoke", "params": {
            "capability": "audio.transcribe.subtitles@1", "inputs": {"audio": {"path": path}},
            "settings": settings, "output_dir": tempfile.mkdtemp(dir=cls.tmp.name)}}) + "\n"
            for i, (path, settings) in enumerate(calls))
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True,
                             text=True, encoding="utf-8").stdout
        cls.replies = [json.loads(line) for line in out.splitlines()]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def text(self, i):
        with open(self.replies[i]["result"]["outputs"]["subtitle"]["path"], encoding="utf-8") as f:
            return f.read()

    def test_hears_the_words_and_when_each_is_said(self):
        vtt = self.text(0)
        plain = re.sub(r"<[^>]+>", "", vtt)
        self.assertIn("fellow Americans", plain)
        self.assertIn("country can do for you", plain)
        starts = [float(m) for m in re.findall(r"^00:00:(\d\d\.\d{3}) -->", vtt, re.M)]
        # Kennedy pauses until 3.29 s before "ask not", and until 8.18 s before "ask what you can do"
        for spoken in (3.29, 8.18):
            self.assertTrue(any(abs(s - spoken) < 0.1 for s in starts), (spoken, starts))
        self.assertEqual(self.replies[0]["result"]["outputs"]["subtitle"]["props"]["language"], "en")

    def test_invents_nothing_when_nobody_speaks(self):
        self.assertEqual(self.text(1).strip(), "WEBVTT")

    def test_an_unknown_language_gets_a_fix(self):
        self.assertIn("auto", self.replies[2]["error"]["data"]["fix"])


def save(path, sound, rate=16000):
    with wave.open(path, "wb") as f:
        f.setnchannels(sound.shape[1] if sound.ndim > 1 else 1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes((np.clip(sound, -1, 1) * 32767).astype("<i2").tobytes())
    return path


class Transcript(unittest.TestCase):
    """audio.transcribe.speech and audio.transcribe.detect-language, with the real model."""

    @classmethod
    def setUpClass(cls):
        from faster_whisper.audio import decode_audio
        cls.tmp = tempfile.TemporaryDirectory()
        folder = cls.tmp.name
        voice = decode_audio(SPEECH, sampling_rate=16000)
        file = lambda name: os.path.join(folder, name)  # noqa: E731
        # the same speech with half a minute of silence after "ask not"; on the left channel only
        cls.gap, middle = 35.0, int(4.9 * 16000)
        late = np.concatenate([voice[:middle], np.zeros(int(cls.gap * 16000), dtype=np.float32), voice[middle:]])
        save(file("long.wav"), np.stack([late, np.zeros_like(late)], axis=1))
        save(file("empty.wav"), np.zeros(0, dtype=np.float32))
        save(file("blip.wav"), np.zeros(80, dtype=np.float32))
        with open(SPEECH, "rb") as f:
            whole = f.read()
        with open(file("broken.flac"), "wb") as f:
            f.write(b"this is not a recording")
        with open(file("cut-off.flac"), "wb") as f:
            f.write(whole[:len(whole) // 2])

        speech, detect = "audio.transcribe.speech", "audio.transcribe.detect-language"
        plain = "audio.transcribe.text"
        calls = {
            "json": (speech, SPEECH, {"language": "auto"}),
            "text": (plain, SPEECH, {"language": "auto"}),
            "long": (speech, file("long.wav"), {"language": "en"}),
            "cut off": (speech, file("cut-off.flac"), {"language": "EN"}),
            "tone": (speech, TONE, {}),
            "tone text": (plain, TONE, {}),
            "empty": (speech, file("empty.wav"), {}),
            "blip": (speech, file("blip.wav"), {}),
            "broken": (speech, file("broken.flac"), {}),
            "klingon": (speech, SPEECH, {"language": "klingon"}),
            "klingon tone": (speech, TONE, {"language": "klingon"}),
            "which": (detect, SPEECH, {}),
            "which tone": (detect, TONE, {}),
            "which empty": (detect, file("empty.wav"), {}),
            "which broken": (detect, file("broken.flac"), {}),
        }
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": name, "method": "invoke", "params": {
            "capability": capability + "@1", "inputs": {"audio": {"path": path}},
            "settings": settings, "output_dir": tempfile.mkdtemp(dir=folder)}}) + "\n"
            for name, (capability, path, settings) in calls.items())
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True,
                             text=True, encoding="utf-8").stdout
        cls.replies = {reply["id"]: reply for reply in map(json.loads, out.splitlines())}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def output(self, name):
        self.assertIn("result", self.replies[name], self.replies[name])
        return next(iter(self.replies[name]["result"]["outputs"].values()))

    def raw(self, name):
        with open(self.output(name)["path"], encoding="utf-8") as f:
            return f.read()

    def data(self, name):
        self.assertEqual(self.output(name)["format"], "json")
        return json.loads(self.raw(name))

    def error(self, name):
        self.assertIn("error", self.replies[name], self.replies[name])
        return self.replies[name]["error"]["data"]

    def test_writes_down_what_was_said(self):
        found = self.data("json")
        self.assertIn("my fellow Americans", found["text"])
        self.assertIn("country can do for you", found["text"])
        self.assertEqual((found["language"], found["language_name"]), ("en", "English"))
        self.assertGreater(found["language_confidence"], 0.9)
        self.assertAlmostEqual(found["duration"], 11.0, delta=0.1)

    def test_every_word_has_its_time_and_confidence(self):
        words = [w for s in self.data("json")["segments"] for w in s["words"]]
        self.assertEqual(len(words), 22)
        self.assertTrue(all(w["text"] == w["text"].strip() != "" for w in words), words)
        self.assertTrue(all(0 < w["confidence"] <= 1 for w in words), words)
        self.assertTrue(all(w["start"] < w["end"] for w in words), words)
        self.assertTrue(all(a["end"] <= b["start"] + 0.001 for a, b in zip(words, words[1:])), words)
        # Kennedy pauses until 3.29 s before "ask not", and until 8.18 s before "ask what you can do"
        asks = [w["start"] for w in words if w["text"].lower() == "ask"]
        self.assertEqual(len(asks), 2)
        for spoken, heard in zip((3.29, 8.18), asks):
            self.assertAlmostEqual(spoken, heard, delta=0.1)

    def test_segments_agree_with_their_words_and_the_whole_text(self):
        for name in ("json", "long"):
            found = self.data(name)
            self.assertEqual(" ".join(s["text"] for s in found["segments"]), found["text"].replace("\n\n", " "))
            for segment in found["segments"]:
                self.assertEqual(segment["text"], " ".join(w["text"] for w in segment["words"]))
                self.assertEqual((segment["start"], segment["end"]),
                                 (segment["words"][0]["start"], segment["words"][-1]["end"]))
                scores = [w["confidence"] for w in segment["words"]]
                self.assertTrue(min(scores) <= segment["confidence"] <= max(scores))

    def test_a_long_silence_moves_no_times_and_starts_a_paragraph(self):
        found, usual = self.data("long"), self.data("json")
        self.assertAlmostEqual(found["duration"], self.gap + 11.0, delta=0.1)
        first, second = found["text"].split("\n\n")
        self.assertIn("fellow Americans", first)
        self.assertTrue(second.lower().startswith("what your country"), second)
        after = [[w["start"] for s in d["segments"] for w in s["words"] if w["text"] == "what"][0] for d in (found, usual)]
        self.assertAlmostEqual(after[0] - after[1], self.gap, delta=0.15)

    def test_plain_text_is_the_same_words_every_time(self):
        self.assertEqual(self.output("text")["format"], "txt")
        self.assertEqual(self.raw("text"), self.data("json")["text"] + "\n")

    def test_a_cut_off_recording_in_a_language_you_name(self):
        found = self.data("cut off")
        self.assertEqual((found["language"], found["language_name"], found["language_confidence"]), ("en", "English", None))
        self.assertIn("fellow Americans", found["text"])

    def test_invents_nothing_when_nobody_speaks(self):
        for name in ("tone", "blip"):
            found = self.data(name)
            self.assertEqual((found["text"], found["segments"], found["language"], found["language_name"],
                              found["language_confidence"]), ("", [], None, None, None), name)
        self.assertEqual(self.raw("tone text"), "")

    def test_a_file_that_is_not_a_recording_gets_a_plain_error(self):
        for name in ("broken", "which broken", "empty", "which empty"):
            self.assertEqual(self.error(name)["code"], "input.unreadable")

    def test_an_unknown_language_gets_a_fix_even_in_silence(self):
        for name in ("klingon", "klingon tone"):
            self.assertIn("auto", self.error(name)["fix"])

    def test_names_the_language_without_transcribing(self):
        found = self.data("which")
        self.assertEqual((found["language"], found["language_name"]), ("en", "English"))
        self.assertGreater(found["language_confidence"], 0.9)
        self.assertEqual(found["candidates"][0]["language"], "en")
        self.assertGreater(found["speech"], 7)
        self.assertNotIn("text", found)
        # what the transcript says about the language is the same finding
        self.assertEqual(self.data("which")["language_confidence"], self.data("json")["language_confidence"])

    def test_no_speech_means_no_language(self):
        found = self.data("which tone")
        self.assertEqual((found["language"], found["language_name"], found["language_confidence"],
                          found["candidates"], found["speech"]), (None, None, None, [], 0))


class NoSound(unittest.TestCase):
    def test_a_video_without_sound_says_so(self):
        import av
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "silent.mp4")
            with av.open(path, "w") as out:
                stream = out.add_stream("mpeg4", rate=10)
                stream.width, stream.height, stream.pix_fmt = 64, 64, "yuv420p"
                for _ in range(5):
                    frame = av.VideoFrame.from_ndarray(np.zeros((64, 64, 3), dtype=np.uint8), format="rgb24")
                    out.mux(stream.encode(frame))
                out.mux(stream.encode())
            for capability in adapter.HANDLERS:
                with self.assertRaises(adapter.ProviderError) as caught:
                    adapter.invoke({"capability": capability, "inputs": {"audio": {"path": path}}, "output_dir": folder})
                self.assertEqual(caught.exception.code, "input.no-sound")


class Sentences(unittest.TestCase):
    def words(self, text, gaps=()):
        """0.3 s a word, with extra silence before the word numbers in `gaps`."""
        out, now = [], 0.0
        for i, word in enumerate(text.split()):
            now += dict(gaps).get(i, 0)
            out.append((" " + word, now, now + .3, .9))
            now += .3
        return out

    def texts(self, words):
        return ["".join(w[0] for w in s).strip() for s in adapter.sentences(words)]

    def test_overlapping_words_keep_positive_times_inside_the_recording(self):
        words = [("one", 0, 0.6, 0.9), (" two", 0.4, 0.5, 0.8), (" three", 0.7, 0.7, 0.9)]
        ordered = adapter._in_order(words, 0.7)
        self.assertEqual([w[0] for w in ordered], [w[0] for w in words])
        self.assertTrue(all(0 <= w[1] < w[2] <= 0.7 for w in ordered), ordered)
        self.assertTrue(all(a[2] <= b[1] for a, b in zip(ordered, ordered[1:])), ordered)
        self.assertEqual(ordered[1][1:3], (0.4, 0.5))

    def test_one_segment_a_sentence(self):
        self.assertEqual(self.texts(self.words("It works. Does it? Yes!")), ["It works.", "Does it?", "Yes!"])

    def test_a_breath_inside_a_sentence_does_not_split_it(self):
        self.assertEqual(self.texts(self.words("ask not what your country can do.", [(2, 1.0)])),
                         ["ask not what your country can do."])

    def test_a_long_pause_splits_speech_without_punctuation(self):
        self.assertEqual(self.texts(self.words("first thought second thought", [(2, 2.5)])),
                         ["first thought", "second thought"])

    def test_titles_and_initials_do_not_end_a_sentence(self):
        self.assertEqual(self.texts(self.words("Dr. J. Smith met Mrs. Khan. They spoke.")),
                         ["Dr. J. Smith met Mrs. Khan.", "They spoke."])

    def test_a_dot_before_a_small_letter_does_not_end_a_sentence(self):
        self.assertEqual(self.texts(self.words("We meet at 9.30 a.m. today. Come early.")),
                         ["We meet at 9.30 a.m. today.", "Come early."])

    def test_a_short_answer_is_a_sentence(self):
        self.assertEqual(self.texts(self.words("No. I said no.")), ["No.", "I said no."])

    def test_a_quote_or_bracket_after_the_stop_still_ends_it(self):
        self.assertEqual(self.texts(self.words('She said "stop." Then (he did.) Fine.')),
                         ['She said "stop."', "Then (he did.)", "Fine."])

    def test_speech_that_never_stops_is_still_cut_into_readable_parts(self):
        parts = adapter.sentences(self.words("word " * 1000))
        self.assertTrue(all(s[-1][2] - s[0][1] <= 30.5 for s in parts))
        self.assertEqual(sum(map(len, parts)), 1000)

    def test_scripts_without_spaces_stay_without_spaces(self):
        words = [("今日", 0, .3, .9), ("は。", .3, .6, .9), ("元気", .6, .9, .9), ("です。", .9, 1.2, .9),
                 ("はい。", 6, 6.3, .9)]
        self.assertEqual(self.texts(words), ["今日は。", "元気です。", "はい。"])
        self.assertEqual(adapter.join(adapter.sentences(words)), "今日は。元気です。\n\nはい。")

    def test_urdu_and_hindi_stops_end_a_sentence(self):
        self.assertEqual(len(self.texts(self.words("یہ ٹھیک ہے۔ کیا آپ آئیں گے؟ جی"))), 3)
        self.assertEqual(len(self.texts(self.words("यह ठीक है। हाँ"))), 2)


class Languages(unittest.TestCase):
    """How the findings from several places in a recording are put together, with a stand-in for the model."""

    def setUp(self):
        self.heard = []
        test = self

        class Model:
            def detect_language(self, audio):
                test.heard.append(len(audio))
                urdu = float(np.mean(audio > 0.4))       # loud stands for Urdu, quiet for English
                probs = sorted([("ur", urdu), ("en", 1 - urdu), ("fr", 0.0)], key=lambda p: -p[1])
                return probs[0][0], probs[0][1], probs
        self.before, adapter._MODEL = adapter._MODEL, Model()

    def tearDown(self):
        adapter._MODEL = self.before

    def sound(self, *parts):
        return np.concatenate([np.full(int(seconds * 16000), level, dtype=np.float32) for level, seconds in parts])

    def find(self, sound):
        return adapter.languages(sound, [(0, len(sound) / 16000)])

    def test_close_language_scores_are_ranked_before_rounding(self):
        # Both scores display as 0.500. The slightly longer part is Urdu.
        found = self.find(self.sound((0.1, 0.499625), (0.5, 0.500375)))
        self.assertEqual(found, [("ur", 0.5), ("en", 0.5)])

    def test_an_english_introduction_does_not_decide_for_an_urdu_recording(self):
        found = self.find(self.sound((0.1, 30), (0.5, 600)))
        self.assertEqual(found[0][0], "ur")
        self.assertGreater(found[0][1], 0.7)
        self.assertEqual([code for code, _ in found], ["ur", "en"])

    def test_a_long_recording_is_sampled_not_heard_in_full(self):
        self.find(self.sound((0.1, 1800)))
        self.assertLessEqual(len(self.heard), 5)
        self.assertLessEqual(max(self.heard), 30 * 16000)

    def test_a_short_leftover_counts_for_less(self):
        self.assertEqual(self.find(self.sound((0.1, 30), (0.5, 2)))[0][0], "en")

    def test_silence_is_left_out(self):
        sound = self.sound((0.1, 100), (0.5, 20))
        self.assertEqual(adapter.languages(sound, [(100, 120)])[0], ("ur", 1.0))

    def test_a_noise_without_words_gets_no_language(self):
        adapter._MODEL.transcribe = lambda *_args, **_settings: ([], types.SimpleNamespace(language="en"))
        before = adapter.decode, adapter.find_speech
        adapter.decode, adapter.find_speech = lambda _path: self.sound((0.1, 1)), lambda _sound: [(0, 1)]
        try:
            with tempfile.TemporaryDirectory() as folder:
                for language in ("auto", "ur"):
                    out = adapter.transcribe_speech("cough.wav", {"language": language}, folder)["transcript"]
                    with open(out["path"], encoding="utf-8") as f:
                        found = json.load(f)
                    self.assertEqual((found["text"], found["language"], found["language_confidence"]), ("", None, None))
        finally:
            adapter.decode, adapter.find_speech = before

    def test_every_language_the_model_knows_has_a_name(self):
        from faster_whisper.tokenizer import _LANGUAGE_CODES
        self.assertEqual(set(adapter.LANGUAGES), set(_LANGUAGE_CODES))


class Layout(unittest.TestCase):
    def words(self, text):
        return [(" " + w, i * .3, i * .3 + .3) for i, w in enumerate(text.split())]

    def test_no_word_is_left_alone_on_a_line(self):
        lines = adapter.group(self.words("Every word lights up exactly when you say it."), 42)
        self.assertEqual(len(lines), 2)
        self.assertGreaterEqual(min(len(line) for line in lines), 3)

    def test_lines_fit_and_break_at_sentences(self):
        lines = adapter.group(self.words("That's it. " + "one two three four five six " * 5), 30)
        self.assertEqual("".join(w[0] for w in lines[0]).strip(), "That's it.")
        self.assertTrue(all(len("".join(w[0] for w in line).strip()) <= 30 for line in lines))

    def test_words_move_onto_the_pause_between_them(self):
        moved = adapter.snap([(" hours", 0.8, 1.9), (" every", 1.9, 2.3)], [(0.5, 1.25), (1.75, 2.3)])
        self.assertEqual((moved[0][2], moved[1][1]), (1.25, 1.75))


if __name__ == "__main__":
    unittest.main()
