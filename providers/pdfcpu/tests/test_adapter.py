"""Provider tests for pdfcpu adapter, run inside its isolated environment."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import pikepdf

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
SAMPLE_PDF = os.path.join(ROOT, "conformance", "fixtures", "document", "sample.pdf")


class PdfcpuTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        bin_dir = os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "bin")
        env = {**os.environ, "CW_BIN_DIR": bin_dir}
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True, text=True,
                             encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def invoke(self, cap, pdf_path=SAMPLE_PDF, settings=None):
        out_dir = tempfile.mkdtemp(dir=self.tmp)
        return self.call({"method": "invoke", "params": {
            "capability": cap, "settings": settings or {},
            "inputs": {"document": {"path": pdf_path, "format": "pdf"}},
            "output_dir": out_dir,
        }})[0]

    def test_describe(self):
        res = self.call({"method": "describe"})[0]["result"]
        self.assertEqual(res["provider"], "pdfcpu")
        self.assertEqual(len(res["bindings"]), 10)

    def test_extract_and_delete_pages(self):
        ext = self.invoke("document.pdf.extract-pages@1", settings={"pages": "1"})["result"]["outputs"]["document"]
        self.assertEqual(ext["props"]["pages"], 1)

        dele = self.invoke("document.pdf.delete-pages@1", settings={"pages": "2"})["result"]["outputs"]["document"]
        self.assertEqual(dele["props"]["pages"], 1)

    def test_delete_pages_outside_document_fails(self):
        res = self.invoke("document.pdf.delete-pages@1", settings={"pages": "99"})
        self.assertIn("matches no page", res.get("error", {}).get("message", ""), res)
        mixed = self.invoke("document.pdf.delete-pages@1", settings={"pages": "2,99"})
        self.assertEqual(mixed["result"]["outputs"]["document"]["props"]["pages"], 1)

    def test_extract_pages_outside_document_fails(self):
        for pages in ("3", "0", "2-1"):
            res = self.invoke("document.pdf.extract-pages@1", settings={"pages": pages})
            self.assertIn("matches no page", res.get("error", {}).get("message", ""), pages)

    def test_encrypt(self):
        enc = self.invoke("document.pdf.encrypt@1", settings={"user_password": "pw1", "owner_password": "pw2"})
        self.assertTrue(enc["result"]["outputs"]["document"]["props"]["encrypted"])

    def test_encryption_example_inside_a_comment_is_still_a_plain_pdf(self):
        path = os.path.join(self.tmp, "example.pdf")
        with open(SAMPLE_PDF, "rb") as f:
            data = f.read().replace(b"startxref", b"% A PDF can contain /Encrypt << ... >>\nstartxref")
        with open(path, "wb") as out:
            out.write(data)
        res = self.invoke("document.pdf.rotate@1", pdf_path=path, settings={"degrees": 90})
        self.assertEqual(res["result"]["outputs"]["document"]["props"]["pages"], 2)

    def test_a_lock_in_the_trailer_is_not_mistaken_for_a_plain_pdf(self):
        locked = os.path.join(self.tmp, "locked.pdf")
        with open(SAMPLE_PDF, "rb") as f:
            head, trailer, tail = f.read().rpartition(b"trailer")
        lock = b"/Encrypt<</Filter/Standard/V 1/R 2/P -4/O<" + b"00" * 32 + b">/U<" + b"00" * 32 + b">>>"
        with open(locked, "wb") as f:
            f.write(head + trailer + tail.replace(b"<<", b"<<" + lock, 1))
        for cap in ("rotate", "extract-pages", "merge", "watermark", "encrypt"):
            res = self.invoke(f"document.pdf.{cap}@1", pdf_path=locked)
            self.assertIn("document.pdf.decrypt", res.get("error", {}).get("message", ""), cap)
        res = self.invoke("document.pdf.merge@1", settings={"extra_pdfs": locked})
        self.assertIn("document.pdf.decrypt", res.get("error", {}).get("message", ""))

    def test_rotate_watermark_page_numbers_and_read_form(self):
        for cap, s in (
            ("document.pdf.rotate@1", {"degrees": 90, "pages": ""}),
            ("document.pdf.watermark@1", {"text": "CONFIDENTIAL", "opacity": 0.25, "on_top": True}),
            ("document.pdf.page-numbers@1", {"format": "Page %p of %P", "position": "bc"}),
        ):
            res = self.invoke(cap, settings=s)
            self.assertIn("result", res, (cap, res))
            self.assertEqual(res["result"]["outputs"]["document"]["props"]["pages"], 2)

        frm = self.invoke("document.pdf.read-form@1")
        self.assertEqual(frm["result"]["outputs"]["fields"]["props"]["field_count"], 0)

    def test_text_the_font_cannot_draw_is_rejected(self):
        for cap, key in (("document.pdf.watermark@1", "text"), ("document.pdf.page-numbers@1", "format")):
            res = self.invoke(cap, settings={key: "Secret 机密"})
            self.assertIn("机密", res.get("error", {}).get("message", ""), (cap, res))
            self.assertIn("result", self.invoke(cap, settings={key: "Café “50 €”"}), cap)

    def test_merge_includes_only_requested_files(self):
        for extras, count in (("", 1), (SAMPLE_PDF, 2)):
            merged = self.invoke("document.pdf.merge@1", settings={"extra_pdfs": extras})
            props = merged["result"]["outputs"]["document"]["props"]
            self.assertEqual(props["pages"], 2 * count)
            self.assertEqual(props["merged_files"], count)

    def test_merge_titles_keep_each_files_bookmarks_and_destinations(self):
        paths = [shutil.copy(SAMPLE_PDF, os.path.join(self.tmp, name)) for name in ("Café au lait.pdf", "Q1, Q2.pdf")]
        for divider in (False, True):
            with self.subTest(divider=divider):
                res = self.invoke("document.pdf.merge@1", paths[0], {"extra_pdfs": paths[1], "divider": divider})
                with pikepdf.open(res["result"]["outputs"]["document"]["path"]) as doc:
                    destinations = pikepdf.NameTree(doc.Root.Names.Dests)
                    with doc.open_outline() as outline:
                        self.assertEqual([item.title for item in outline.root], ["Café au lait", "Q1, Q2"])
                        for page, item in zip((0, 2 + int(divider)), outline.root):
                            self.assertEqual([child.title for child in item.children], ["CreativeWorkshop", "Page Two"])
                            self.assertEqual(destinations[str(item.destination)][0].objgen, doc.pages[page].objgen)

    def test_merge_uses_original_titles_when_paths_are_snapshots(self):
        settings = {"extra_pdfs": SAMPLE_PDF, "_bookmark_titles": ["Résumé", "Appendix A"]}
        res = self.invoke("document.pdf.merge@1", settings=settings)
        with pikepdf.open(res["result"]["outputs"]["document"]["path"]) as doc:
            self.assertEqual(str(doc.Root.Outlines.First.Title), "Résumé")
            self.assertEqual(str(doc.Root.Outlines.Last.Title), "Appendix A")
        res = self.invoke("document.pdf.merge@1", settings={"extra_pdfs": SAMPLE_PDF, "bookmarks": False})
        self.assertEqual(res["result"]["outputs"]["document"]["props"]["pages"], 4)

    def test_duplicate_titles_do_not_take_another_files_name(self):
        settings = {"extra_pdfs": f"{SAMPLE_PDF},{SAMPLE_PDF}", "_bookmark_titles": ["A", "A", "A (2)"]}
        res = self.invoke("document.pdf.merge@1", settings=settings)
        with pikepdf.open(res["result"]["outputs"]["document"]["path"]) as doc:
            with doc.open_outline() as outline:
                self.assertEqual([item.title for item in outline.root], ["A", "A (3)", "A (2)"])

    def test_merge_accepts_commas_in_file_and_folder_names(self):
        folder = os.path.join(self.tmp, "Smith, Jones, Ltd")
        os.mkdir(folder)
        paths = [shutil.copy(SAMPLE_PDF, os.path.join(folder, name)) for name in ("plain.pdf", "a, b.pdf")]
        merged = self.invoke("document.pdf.merge@1", settings={"extra_pdfs": ", ".join(paths)})
        self.assertEqual(merged["result"]["outputs"]["document"]["props"]["merged_files"], 3)
        gone = os.path.join(self.tmp, "gone.pdf")
        res = self.invoke("document.pdf.merge@1", settings={"extra_pdfs": f"{gone},{paths[0]}"})
        self.assertTrue(res["error"]["message"].endswith("gone.pdf"), res)
        res = self.invoke("document.pdf.merge@1", settings={"extra_pdfs": f"{gone},{gone[:-4]}2.pdf"})
        self.assertTrue(res["error"]["message"].endswith("gone.pdf"), res)
        both = shutil.copy(SAMPLE_PDF, paths[0] + ", b.pdf")     # "plain.pdf" exists as well, "b.pdf" does not
        merged = self.invoke("document.pdf.merge@1", settings={"extra_pdfs": both})
        self.assertEqual(merged["result"]["outputs"]["document"]["props"]["merged_files"], 2)

    def test_missing_pdf_in_folder_with_a_dot_and_a_comma(self):
        folder = os.path.join(self.tmp, "Smith.Ltd, Jones, Inc")
        os.mkdir(folder)
        gone = os.path.join(folder, "gone.pdf")
        res = self.invoke("document.pdf.merge@1", settings={"extra_pdfs": f"{gone},{SAMPLE_PDF}"})
        self.assertTrue(res["error"]["message"].endswith(gone), res)

    def test_rotate_outside_document_fails(self):
        res = self.invoke("document.pdf.rotate@1", settings={"pages": "5"})
        self.assertIn("matches no page", res.get("error", {}).get("message", ""), res)
        out = self.invoke("document.pdf.rotate@1", settings={"pages": "2,5"})["result"]["outputs"]["document"]
        self.assertEqual(out["props"]["pages"], 2)
        self.assertEqual(os.listdir(os.path.dirname(out["path"])).count("selection.pdf"), 0)

    def test_extract_images_outside_document_fails(self):
        res = self.invoke("document.extract.images@1", settings={"pages": "9"})
        self.assertIn("matches no page", res["error"]["message"])
        self.assertIn("result", self.invoke("document.extract.images@1", settings={"pages": "1"}))

    def test_read_form_does_not_hide_pdf_errors(self):
        malformed = os.path.join(self.tmp, "broken.pdf")
        with open(malformed, "wb") as f:
            f.write(b"bad PDF")
        response = self.invoke("document.pdf.read-form@1", pdf_path=malformed)
        self.assertEqual(response["error"]["data"]["code"], "provider.failed")


if __name__ == "__main__":
    unittest.main()
