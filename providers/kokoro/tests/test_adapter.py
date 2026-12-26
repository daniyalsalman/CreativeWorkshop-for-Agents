"""Provider tests, run inside the tool's own isolated environment.

    .cw/envs/kokoro/bin/python -I providers/kokoro/tests/test_adapter.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from unittest import mock

import espeakng_loader
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTER = os.path.join(os.path.dirname(HERE), "src", "adapter.py")
sys.path.insert(0, os.path.dirname(ADAPTER))
import adapter  # noqa: E402
import words  # noqa: E402

SETTINGS = {"language": "en-us", "voice": "auto", "speed": 1}


class WordTests(unittest.TestCase):
    readers = {}

    def sounds(self, text, language="en-us"):
        if language not in self.readers:
            self.readers[language] = words.Reader(language)
        return " | ".join(self.readers[language].sounds(part) for part in words.clean(text, language))

    def same(self, written, spoken, language="en-us"):
        with self.subTest(written=written):
            first, second = (re.sub("[ˈˌ]", "", self.sounds(text, language)) for text in (written, spoken))
            self.assertEqual(first, second)

    def test_numbers_money_and_times_are_said_the_way_people_say_them(self):
        self.same("$5", "five dollars")
        self.same("12.5%", "twelve point five percent")
        self.same("It is 4:30.", "It is four thirty.")
        self.same("It is 9:05.", "It is nine oh five.")
        self.same("It is 9:00 AM.", "It is nine AM.")
        self.same("4:30pm, 4:05pm, 4:00pm", "four thirty pm, four oh five pm, four pm")
        self.same("It is 9:00.", "It is nine o'clock.")
        self.same("Meet at 9:00 AM, leave at 10:00.", "Meet at nine AM, leave at ten o'clock.")
        self.same("It is 13:00.", "It is thirteen hundred.")
        self.same("#1", "number one")
        self.same("See https://www.example.com now", "See example.com now")

    def test_signs_and_curly_marks_in_english(self):
        self.same("We won’t! She isn’t. “I can’t.”", "We won't! She isn't. “I can't.”")
        self.same("don’t", "don't")
        self.same("pages 10-20", "pages ten twenty")
        self.same("-5°C today", "minus 5°C today")
        self.same("It is -5 now", "It is minus five now")
        self.same("~100 km", "about one hundred kilometers")
        self.same("It costs 5$.", "It costs five dollars.")
        self.same("$5-10", "five dollars to ten dollars")
        self.same("10⁶ and 10⁻³", "10 to the power of 6 and 10 to the power of minus 3")
        self.same("5 m² and 2 m³", "5 m squared and 2 m cubed")
        self.same("Nguyễn", "Nguyen")

    def test_signs_in_other_languages(self):
        for language, minus, number in (("es", "menos", "número"), ("fr", "moins", "numéro"), ("it", "meno", "numero"), ("pt-br", "menos", "número"),
                                        ("hi", "माइनस", "नंबर")):
            self.same("-5", f"{minus} 5", language)
            self.same("−5", f"{minus} 5", language)
            self.same("#1", f"{number} 1", language)
            self.same("10-20", "10 20", language)
        self.same("5 × 3", "5 por 3", "es")
        self.same("3½ kg y ½ taza", "3 y medio kg y medio taza", "es")
        self.same("5 × 3", "5 per 3", "it")
        self.same("3½", "3.5", "hi")
        self.same("½", "medio", "es")
        self.same("Nguyễn", "Nguyen", "fr")

    def test_short_forms_in_english(self):
        self.same("$3bn, $10K, €3m and £2.5B", "3 billion dollars, 10 thousand dollars, 3 million euros and 2.5 billion pounds")
        self.same("$5-10M", "five dollars to ten million dollars")
        self.same("$9.99/month", "$9.99 per month")
        self.same("Rs. 5,000 and ₹500", "five thousand rupees and five hundred rupees")
        self.same("Thu, Dec 25 and Feb. 3 and 4 Sept 2026", "Thursday, December 25 and February 3 and 4 September 2026")
        self.same("World War II, Part IV", "World War 2, Part 4")
        self.same("Mt. Everest", "Mount Everest")
        self.same("It is 3.5mm, 12.5°F and 2.05kg.", "It is three point five millimeters, twelve point five °F and two point zero five kilograms.")
        self.same("1 km in 5'11\"", "one kilometer in five foot eleven")
        self.same('a 12" pizza', "a twelve inch pizza")
        self.same("at 12.30pm", "at twelve thirty pm")
        self.same("10%-20%", "10% to 20%")
        self.same("pages 1,5 and 1,2,3 and 1,234,567", "pages one, five and one, two, three and 1234567")
        self.same("0300-1234567 or +92 300 1234567", "0 3 0 0, 1 2 3 4 5 6 7 or plus 9 2, 3 0 0, 1 2 3 4 5 6 7")
        self.same("Call 555-123-4567 or +1 (555) 123-4567.", "Call 5 5 5, 1 2 3, 4 5 6 7 or plus 1, 5 5 5, 1 2 3, 4 5 6 7.")

    def test_money_stays_with_its_own_number(self):
        self.same("We raised $3 billion. 25 people joined.", "We raised three billion dollars. Twenty five people joined.")
        self.same("It costs $5, 10 were sold.", "It costs five dollars, ten were sold.")
        self.same("£20 (10 left)", "twenty pounds (ten left)")
        self.same("$1, $1.00, $0.99, €5.01, £1,250.50, $0, 20 €", "one dollar, one dollar, ninety nine cents, five euros and one cent, "
                  "one thousand two hundred fifty pounds and fifty pence, zero dollars, twenty euros")
        self.same("US$5", "US five dollars")

    def test_comma_after_grouped_amount_stays_outside_the_amount(self):
        self.same("We raised $5,000, then stopped.", "We raised five thousand dollars, then stopped.")
        self.same("With $1,200,000, we can start.", "With one million two hundred thousand dollars, we can start.")
        self.same("It cost £1,250.50, plus tax.", "It cost one thousand two hundred fifty pounds and fifty pence, plus tax.")

    def test_decimals_and_times_in_other_languages(self):
        for language, comma, point in (("es", "coma", "punto"), ("fr", "virgule", "point"), ("it", "virgola", "punto"), ("pt-br", "vírgula", "ponto")):
            self.same("12,5", f"12 {comma} 5", language)
            self.same("0,05", f"0 {comma} 05", language)
            self.same("2.0.1", f"2 {point} 0 {point} 1", language)
        self.same("12.25", "12 दशमलव 2 5", "hi")
        self.same("14:35, 9:00", "14 35, 9", "es")
        self.same("14h35, 9 h, 14:35, 9:00", "14 heures 35, 9 heures, 14 heures 35, 9 heures", "fr")
        self.same("10 km/h", "10 km/h", "fr")
        self.same("14:35, 9:00", "14 e 35, 9", "it")
        self.same("14h30, 9h, 9:00", "14 e 30, 9 horas, 9 horas", "pt-br")
        self.same("9:00 बजे", "9 बजे", "hi")

    def test_short_forms_in_other_languages(self):
        self.same("R$ 3 milhões e US$ 5 mil", "3 milhões de reais e 5 mil dólares", "pt-br")
        self.same("$3 millones, 3 M€", "3 millones de dólares, 3 millones de euros", "es")
        self.same("€3 millions, 1,5 M€", "3 millions d'euros, 1 virgule 5 millions d'euros", "fr")
        self.same("€ 3 milioni", "3 milioni di euro", "it")
        self.same("₹1.5 करोड़ और Rs. 500", "1 दशमलव 5 करोड़ रुपये और 500 रुपये", "hi")
        self.same("Sra. García, n.º 5, 1.º", "señora García, número 5, 1º", "es")
        self.same("M. Dupont, n° 5, le XXe siècle, 2e, 21ᵉ, 1er", "monsieur Dupont, numéro 5, le 20ème siècle, 2ème, 21ème, 1er", "fr")
        self.same("Sig. Rossi, n. 5", "signor Rossi, numero 5", "it")
        self.same("Sr. Silva", "senhor Silva", "pt-br")
        self.same("डॉ. शर्मा", "डॉक्टर शर्मा", "hi")
        for language, word in (("es", "y"), ("it", "e"), ("hi", "और")):
            self.same("Rossi & Bianchi", f"Rossi {word} Bianchi", language)

    def test_sentences_in_hindi(self):
        self.same("मैं ठीक हूँ। धन्यवाद॥", "मैं ठीक हूँ. धन्यवाद.", "hi")
        long = words.parts(self.sounds("यह गाड़ी करोड़ रुपये की है। " * 12, "hi"))
        self.assertGreater(len(long), 1)
        self.assertTrue(all(part.endswith("hɛː.") for part in long), long)          # and not after the sound r., which has a dot of its own
        self.assertIn("kəɾˈoːr. ɾ", long[0])
        self.assertLessEqual(max(map(len, words.parts(self.sounds("ड़ " * 400, "hi")))), words.MOST_SOUNDS)

    def test_marks_of_markdown_are_not_said(self):
        for language in ("en-us", "es"):
            self.same("**Bold** and *more* ~~no~~ `code` ***all***.", "Bold and more no code all.", language)
        self.same("5 * 3 and 2*3*4", "5 times 3 and 2 times 3 times 4")

    def test_signs_made_of_letters_are_said(self):
        self.same("5℃", "5°C")
        self.same("№ 7", "number 7")
        self.same("5℃", "5°C", "es")

    def test_equals_hash_and_at(self):
        self.same("x=1", "x equals one")
        self.same("www.example.com/path?x=1&y=2", "www.example.com/path?x equals one&y equals two")
        self.same("C# and F# and A# minor", "C sharp and F sharp and A sharp minor")
        self.same("Key of C#m, C#m7, C#7 and c#", "Key of C sharp minor, C sharp minor seven, C sharp seven and C sharp")
        self.same("#travel, item # 5, page#top, key #", "hashtag travel, item number 5, page hash top, key hash")
        self.same("Meet @ 5", "Meet at 5")
        self.same('PLACE="$HOME"', 'PLACE equals "dollar HOME"')
        for language in ("es", "fr", "it", "pt-br", "hi"):
            self.same("C#", "C sharp", language)
        for language, word in (("fr", "dièse"), ("pt-br", "cerquilha")):
            self.same("#Paris, a#", f"hashtag Paris, a {word}", language)
        self.same("§ 5", "paragraphe 5", "fr")
        self.same("25°C, 5°", "25 डिग्री C, 5 डिग्री", "hi")

    def test_each_sign_counts(self):
        for text, language in (("$5 and $ here", "en-us"), ("$5 and $", "en-us"), ("$ cw plan", "en-us"), ("3 ₿ 5 and ₿ 6", "en-us")):
            with self.subTest(text=text), self.assertRaises(words.Unreadable):
                self.sounds(text, language)

    def test_a_sign_that_would_go_missing_is_refused_and_named(self):
        for language, text, sign in (("en-us", "a < b", "<"), ("en-us", "5 ≢ 6", "≢"), ("en-us", "₿5", "₿"), ("es", "5 ÷ 3", "÷"), ("fr", "a = b", "="),
                                     ("it", "a > b", ">"), ("pt-br", "≤ 5", "≤"), ("hi", "5¢", "¢"), ("fr", "⅞", "⅞"), ("en-us", "5‰", "‰"), ("en-us", "x^2", "^"),
                                     ("en-us", "wɔtər", "wɔtər")):
            with self.subTest(text=text, language=language), self.assertRaises(words.Unreadable) as caught:
                self.sounds(text, language)
            self.assertEqual(str(caught.exception), sign)
        for text in ("one | two", "A ← B", "wait… what?!", "x = 5 + 2"):
            self.assertTrue(self.sounds(text))

    def test_words_with_two_sounds_follow_the_sentence(self):
        self.assertIn("ɹˈɛd", self.sounds("I read the book yesterday."))
        self.assertIn("ɹˈid", self.sounds("I will read the book."))

    def test_british_and_american_english_differ(self):
        self.assertNotEqual(self.sounds("The schedule in the garage."), self.sounds("The schedule in the garage.", "en-gb"))

    def test_numbers_and_money_in_other_languages(self):
        self.same("1.299 €", "1299 euros", "es")
        self.same("$2.000.000", "2000000 dólares", "es")
        self.same("1 299,50 €", "1299,50 euros", "fr")
        self.same("1\u202f000\u202f000 €", "1000000 euros", "fr")
        self.same("€ 1.299", "1299 euro", "it")
        self.same("R$ 1.299,90", "1299,90 reais", "pt-br")
        self.same("₹1,25,000", "125000 रुपये", "hi")
        self.same("३ मार्च", "3 मार्च", "hi")
        self.same("3.14", "3.14", "es")

    def test_a_title_gets_an_end(self):
        self.same("Resize a photo", "Resize a photo.")
        self.same("Really?", "Really?")
        self.assertTrue(self.sounds("Really?").endswith("?"))

    def test_it_speaks_wherever_it_is_installed(self):
        # espeak ends the whole program when it cannot find its data, and it is easy to lose: by a long path, or
        # on Windows by a user name such as José, which is in the path of the temporary folder too.
        code = "import sys; sys.path[:0] = sys.argv[1:]; import words; print(ascii(words.Reader('fr').sounds('Bonjour')))"
        for name in ("José", "سارہ 日本", os.path.join("a" * 120, "ünï")):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as short:
                place = os.path.join(short, name)
                shutil.copytree(os.path.dirname(espeakng_loader.__file__), os.path.join(place, "espeakng_loader"))
                done = subprocess.run([sys.executable, "-c", code, place, os.path.dirname(ADAPTER)], capture_output=True, text=True,
                                      env={**os.environ, "TEMP": place, "TMP": place, "TMPDIR": place})
                self.assertEqual(done.stdout.strip(), ascii(self.sounds("Bonjour", "fr")), done.stderr)

    def test_no_word_is_left_out(self):
        script = "Dr. Smith's CEO, Mr. O'Neil, emailed info@example.com about NASA's GPT-5 — “truly” (yes) XKCD, naïve Zoë, 50/50, 20°C, A&B."
        for word in ("Smith's", "CEO", "O'Neil", "emailed", "NASA's", "truly", "yes", "naïve"):
            with self.subTest(word=word):
                self.assertIn(re.sub("[ˈˌ.]", "", self.sounds(word)), re.sub("[ˈˌ]", "", self.sounds(script)))
        with mock.patch.object(words, "SOUNDS", {"a": 1}), self.assertRaises(words.Unreadable):
            self.sounds("hello there")

    def test_letters_of_another_language_are_refused_and_named(self):
        for language, text, word in (("en-us", "Say 你好 now", "你好"), ("en-us", "سلام", "سلام"), ("es", "Привет", "Привет"),
                                     ("en-us", "नमस्ते", "नमस्ते")):
            with self.subTest(text=text), self.assertRaises(words.Unreadable) as caught:
                self.sounds(text, language)
            self.assertEqual(str(caught.exception), word)
        self.assertTrue(self.sounds("यह iPhone है", "hi"))

    def test_pictures_and_invisible_marks_are_not_said(self):
        self.same("Party 🎉 time 👍🏽 now ❤️", "Party time now")
        self.same("A\u200b soft\u00adly\ufeff bro\u00adken word", "A softly broken word")
        self.same("cafe\u0301 at\u00a0noon", "café at noon")

    def test_line_breaks(self):
        for end in "\v\f\x85\x1c\u2028\u2029":
            self.assertEqual(words.clean(f"We are open now{end}Here is page two", "en-us"), ["We are open now", "Here is page two"])
        for text, expected in (("It ran over\nthe edge.\nNew line", ["It ran over the edge.", "New line"]),
                               ("Title\n\nBody", ["Title", "Body"]), ("Milk\r\nEggs\rTea", ["Milk", "Eggs", "Tea"]),
                               ("> A quote\n>> - and more\n>\n> # End", ["A quote", "and more", "End"]), ("To do:\n- one thing\n- another\n\n* * *\n", ["To do:", "one thing", "another"]), (" \n!!! \n", [])):
            with self.subTest(text=text):
                self.assertEqual(words.clean(text, "en-us"), expected)
                for end in ("\r\n", "\r"):       # as Windows and old Macs end a line
                    self.assertEqual(words.clean(re.sub("\r\n?|\n", end, text), "en-us"), expected)

    def test_comparison_signs_reach_the_reader_at_line_boundaries(self):
        self.assertEqual(words.clean(">5 means high", "en-us"), [">5 means high"])
        for sign in "<>":
            with self.subTest(sign=sign):
                self.assertEqual(words.clean(f"5\n{sign}\n10", "en-us"), [f"5 {sign} 10"])
                with self.assertRaisesRegex(words.Unreadable, sign):
                    self.sounds(f"5\n{sign}\n10")

    def test_long_scripts_are_split_without_losing_a_sound(self):
        sentence = "ðə kwˈɪk bɹˈWn fˈɑks."
        for script in (" ".join([sentence] * 60), " ".join(["fˈɑks,"] * 300), " ".join(["fˈɑks"] * 300), "ɑ" * 1500, "nˈO.", "jˈɛs?! nˈO… “hI.” bI"):
            with self.subTest(script=script[:30]):
                parts = words.parts(script)
                self.assertEqual("".join(parts).replace(" ", ""), script.replace(" ", ""))
                self.assertLessEqual(max(map(len, parts)), words.MOST_SOUNDS)
        self.assertTrue(all(part.endswith(".") for part in words.parts(" ".join([sentence] * 60))))
        self.assertGreater(min(map(len, words.parts(" ".join([sentence] * 60)))), 30)     # a lone short part sounds rushed


class SpeechTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def save(self, data):
        path = os.path.join(self.tmp, "script.txt")
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
        return path

    def say(self, text, **settings):
        out = tempfile.mkdtemp(dir=self.tmp)
        result = adapter.speak(self.save(text), {**SETTINGS, **settings}, out)["audio"]
        self.assertEqual(os.listdir(out), ["audio.wav"])
        with wave.open(result["path"]) as f:
            self.assertEqual((f.getframerate(), f.getnchannels(), f.getsampwidth()), (24000, 1, 2))
            sound = np.frombuffer(f.readframes(f.getnframes()), "<i2") / 32768
        self.assertAlmostEqual(result["props"]["duration"], len(sound) / 24000, places=2)
        return sound

    def refuse(self, text, code, **settings):
        out = tempfile.mkdtemp(dir=self.tmp)
        with self.assertRaises(adapter.Stop) as caught:
            adapter.speak(self.save(text), {**SETTINGS, **settings}, out)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(os.listdir(out), [])
        return caught.exception

    def test_every_language_speaks(self):
        for language, text in (("en-us", "Good morning, my friends."), ("en-gb", "Good morning, my friends."), ("es", "Buenos días, amigos míos."),
                               ("fr", "Bonjour, mes chers amis."), ("it", "Buongiorno, amici miei."), ("pt-br", "Bom dia, meus amigos."),
                               ("hi", "नमस्ते, मेरे दोस्तों।")):
            with self.subTest(language=language):
                sound = self.say(text, language=language)
                self.assertTrue(0.8 * 24000 < len(sound) < 4 * 24000)
                self.assertGreater(np.sqrt(np.mean(sound ** 2)), 0.02)

    def test_speed_changes_the_length(self):
        text = "This sentence is read at three different speeds."
        slow, normal, fast = (len(self.say(text, speed=speed)) for speed in (0.5, 1, 2))
        self.assertAlmostEqual(slow / normal, 2, delta=0.35)
        self.assertAlmostEqual(normal / fast, 2, delta=0.35)

    def test_parts_are_joined_with_a_pause_and_without_clicks(self):
        sound = self.say("First comes this.\n\nThen comes that.")
        blocks = np.abs(sound[:len(sound) // 240 * 240].reshape(-1, 240)).max(1) < 0.004
        quiet = max(len(run) for run in "".join("q" if b else "." for b in blocks).split("."))
        self.assertTrue(0.6 < quiet / 100 < 1.0, quiet)
        self.assertLess(np.abs(np.diff(sound[blocks.repeat(240).nonzero()[0]])).max(), 0.02)

    def test_a_loud_voice_is_not_cut_off(self):
        sound = self.say("Ciao, benvenuti! Attenzione, partiamo subito!", language="it", voice="sara")
        self.assertLess(np.abs(sound).max(), 0.985)

    def test_voices(self):
        text = "Hello there."
        self.assertFalse(np.array_equal(self.say(text), self.say(text, voice="Michael ")))
        np.testing.assert_array_equal(self.say(text), self.say(text, voice="heart"))
        fault = self.refuse(text, "settings.unknown-voice", voice="siwis")
        self.assertIn("michael", fault.fix)
        self.assertNotIn("siwis", fault.fix)
        self.refuse(text, "settings.unknown-voice", voice="")

    def test_files_that_are_not_a_script_are_refused(self):
        for empty in ("", " \n ", "\ufeff", "...!?", "🎉"):
            self.refuse(empty, "text.empty")
        for damaged in (b"\x89PNG\r\n\x1a\n\0\0", "caf\u00e9".encode("latin-1"), "bro\ufffdken", b"\xff\xfea"):
            self.refuse(damaged, "text.damaged")
        self.assertIn("你好", str(self.refuse("Say 你好", "text.unreadable")))
        self.assertGreater(len(self.say("Hello there.".encode("utf-16"))), 10000)

    def test_a_silent_result_is_not_reported_as_speech(self):
        for broken in (np.zeros((1, 50000), "f4"), np.full((1, 50000), np.nan, "f4"), np.zeros((1, 0), "f4"), np.ones((1, 300), "f4")):
            network = mock.Mock(run=mock.Mock(return_value=[broken]))
            with mock.patch.object(adapter, "_network", return_value=network):
                self.refuse("Hello there.", "speech.failed")

    def test_a_failure_keeps_the_result_from_before(self):
        out = os.path.join(self.tmp, "out")
        os.mkdir(out)
        path = adapter.speak(self.save("Hello."), SETTINGS, out)["audio"]["path"]
        with open(path, "rb") as f:
            before = f.read()
        with mock.patch.object(adapter, "_write_wav", side_effect=OSError("disk full")), self.assertRaises(OSError):
            adapter.speak(self.save("Goodbye."), SETTINGS, out)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(os.listdir(out), ["audio.wav"])

    def test_a_bad_request_does_not_stop_the_next(self):
        good = {"id": 5, "method": "invoke", "params": {"capability": "audio.generate.speech@1", "inputs": {"text": {"path": self.save("Hello.")}},
                                                        "settings": SETTINGS, "output_dir": self.tmp}}
        lines = ["{broken", "[]", '{"id": 2}', '{"id": 3, "method": "dance"}', '{"id": 4, "method": "invoke", "params": 5}',
                 "[" * 100000, json.dumps(good), '{"id": 6, "method": "describe"}']
        done = subprocess.run([sys.executable, "-I", ADAPTER], input="\n".join(lines), capture_output=True, text=True, check=True)
        replies = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [None, None, 2, 3, 4, None, 5, 6])
        self.assertEqual([r["error"]["code"] for r in replies[:6]], [-32700, -32600, -32600, -32601, -32000, -32700])
        self.assertIn("audio", replies[6]["result"]["outputs"])
        with open(os.path.join(HERE, "..", "machine.yaml"), encoding="utf-8") as f:
            manifest = f.read()
        self.assertEqual(replies[7]["result"]["bindings"], re.findall(r"^  - (\S+@\d+)$", manifest, re.MULTILINE))
        self.assertIn(f'version: "{replies[7]["result"]["upstream_version"]}"', manifest)


if __name__ == "__main__":
    unittest.main()
