"""Search promises: everyday words find the right utility first, and nothing pretends to fit.

An AI agent sees only the names and summaries search returns, so a wrong first answer, or an
unrelated list for something nobody has built, sends it down the wrong path.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "assembly"))
from compose import compose  # noqa: E402

FIRST = {
    "resize image": "image.geometry.resize",
    "resize a photo": "image.geometry.resize",
    "make image smaller": ("image.geometry.resize", "image.compress.optimize", "image.compress.lossy",
                           "image.web.hero-compress", "image.compress.web-budget"),
    "merge pdfs": "document.pdf.merge",
    "combine pdf files": "document.pdf.merge",
    "text to speech": "audio.generate.speech",
    "make a voice-over from a script": "audio.generate.speech",
    "read text aloud": "audio.generate.speech",
    "convert text to audio": "audio.generate.speech",
    "turn text into speech": "audio.generate.speech",
    "voiceover": "audio.generate.speech",
    "make video vertical": ("video.transform.reframe", "video.transform.reframe-smart", "video.social.vertical-reel"),
    "blur faces in a video": "video.effects.blur-faces",
    "caption my video": ("video.subtitle.burn-in", "video.subtitle.add-track", "video.social.post-kit"),
    "generate subtitles from a video": "video.subtitle.generate",
    "remove background": "image.background.remove",
    "remove the background from this photo": "image.background.remove",
    "photo to svg": ("image.vectorize.trace", "image.logo.from-photo"),
    "compress pdf": ("document.pdf.compress", "document.pdf.web-ready"),
    "video to gif": "video.format.to-animation",
    "GIF preview from video": "video.preview.keyframes-gif",
    "turn a video into a GIF": ("video.format.to-animation", "video.social.clip-to-gif"),
    "extract text from PDF": "document.extract.text",
    "what codec is this video": "media.probe.info",
    "show media info": "media.probe.info",
    "trim video": "video.timeline.trim",
    "remove noise from audio": "audio.restore.denoise",
    "clean up a voice recording": ("audio.restore.enhance-speech", "audio.podcast.clean-and-loud"),
    "remove background noise from speech": "audio.restore.enhance-speech",
    "transcribe audio": ("audio.transcribe.speech", "audio.transcribe.subtitles"),
    "speech to text": "audio.transcribe.speech",
    "convert speech to text": "audio.transcribe.speech",
    "turn speech into text": "audio.transcribe.speech",
    "voice to text": "audio.transcribe.speech",
    "plain text transcript": "audio.transcribe.text",
    "what language is spoken": "audio.transcribe.detect-language",
    "write subtitles from speech": "audio.transcribe.subtitles",
    "pdf to word": "document.convert.pdf-to-docx",
    "unlock pdf": "document.pdf.decrypt",
    "sign a pdf": "document.sign.apply",
    "remove exif from photo": "media.metadata.strip",
    "strip location from video": "media.metadata.strip",
    "remove gps from photo": ("media.metadata.strip", "image.privacy.clean-share"),
    "lottie to mp4": "animation.render.video",
    "export lottie frames": "animation.render.frames",
    "rig a character": ("animation.character.rig-after-effects", "animation.rig-2d.from-layers"),
    "fix stl for printing": ("3d.print.ready-mesh", "3d.mesh.repair"),
    "crop image": "image.geometry.crop",
    "black and white photo": ("image.adjust.grayscale", "image.adjust.threshold"),
    "image.filter.blur": "image.filter.blur",
    "seamless background pattern": "color.generate.pattern",
}
NOT_BUILT = ("upscale image", "separate vocals", "translate a pdf", "convert docx to pdf")


class Search(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = compose(os.path.join(ROOT, "assembly", "default.yaml"))["registry"]

    def ids(self, *args):
        return [b["id"] for b in self.registry.search(*args)]

    def test_everyday_words_find_the_right_utility_first(self):
        for query, wanted in FIRST.items():
            with self.subTest(query=query):
                self.assertIn((self.ids(query) or ["nothing"])[0], (wanted,) if isinstance(wanted, str) else wanted)

    def test_a_request_nothing_covers_finds_nothing(self):
        for query in NOT_BUILT:
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), [])

    def test_spreadsheet_conversions_use_the_office_converter(self):
        for query in ("csv to xlsx", "xlsx to csv", "xlsx to json", "xlsx to txt"):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query)[:1], ["document.convert.office-format"])

    def test_a_reverse_conversion_is_not_disguised_as_a_converter(self):
        self.assertEqual(self.ids("convert docx to pdf"), [])
        self.assertEqual(self.ids("pdf to word")[0], "document.convert.pdf-to-docx")

    def test_a_small_typo_is_forgiven_but_another_word_is_not(self):
        self.assertEqual(self.ids("reszie image")[0], "image.geometry.resize")
        self.assertEqual(self.ids("backgroud remove")[0], "image.background.remove")
        self.assertNotIn("video.transition.crossfade", self.ids("translate a video"))

    def test_unrelated_blocks_are_left_out(self):
        for query, most in (("resize image", 12), ("merge pdfs", 6), ("remove background", 6)):
            with self.subTest(query=query):
                self.assertLessEqual(len(self.ids(query)), most)

    def test_a_kind_of_file_alone_lists_what_works_on_it(self):
        found = self.ids("font")
        self.assertLessEqual({b["id"] for b in self.registry.blocks() if b["id"].startswith("font.")}, set(found))

    def test_order_does_not_change_between_runs(self):
        self.assertEqual(self.ids("clean up podcast"), self.ids("clean up podcast"))


if __name__ == "__main__":
    unittest.main()
