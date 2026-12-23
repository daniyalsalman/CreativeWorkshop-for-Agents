"""Provider tests for PyMuPDF redaction adapter."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import fitz

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
PDF = os.path.join(ROOT, "conformance", "fixtures", "document", "sample.pdf")


class PyMuPdfTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *requests):
        lines = "".join(json.dumps({"jsonrpc": "2.0", "id": i, **r}) + "\n" for i, r in enumerate(requests))
        env = {**os.environ, "PYTHONUTF8": "1"}
        out = subprocess.run([sys.executable, "-I", "-X", "utf8", ADAPTER], input=lines, capture_output=True,
                             text=True, encoding="utf-8", env=env).stdout
        return [json.loads(line) for line in out.splitlines()]

    def test_redacts_matching_text_permanently(self):
        res = self.call({"method": "invoke", "params": {
            "capability": "document.pdf.redact@1",
            "settings": {"terms": "CreativeWorkshop", "box": "", "page": 0, "fill": "#000000"},
            "inputs": {"document": {"path": PDF, "format": "pdf"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        self.assertGreater(res["props"]["redactions"], 0)
        with fitz.open(res["path"]) as doc:
            text = "\n".join(p.get_text() for p in doc)
        self.assertNotIn("CreativeWorkshop", text)

    def test_box_must_intersect_the_selected_page(self):
        valid, *invalid = self.call(*({"method": "invoke", "params": {
            "capability": "document.pdf.redact@1",
            "settings": {"terms": "", "box": box, "page": page},
            "inputs": {"document": {"path": PDF}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }} for page, box in [(2, "0,0,20,20"), (3, "0,0,20,20"), (1, "20,0,10,20"),
                            (1, "3000,3000,3050,3050"), (1, "0,0,inf,10")]))
        self.assertEqual(valid["result"]["outputs"]["document"]["props"]["redactions"], 1)
        for response in invalid:
            self.assertIn("error", response)

    def test_redacts_notes_fields_bookmarks_and_metadata(self):
        source = os.path.join(self.tmp, "hidden.pdf")
        with fitz.open() as doc:
            page = doc.new_page()
            page.add_text_annot((72, 200), "SECRET note")
            field = fitz.Widget()
            field.field_type, field.field_name, field.field_value = fitz.PDF_WIDGET_TYPE_TEXT, "n", "SECRET"
            field.rect = fitz.Rect(72, 300, 350, 330)
            page.add_widget(field)
            doc.set_toc([[1, "SECRET chapter", 1]])
            doc.set_metadata({"title": "SECRET title"})
            doc.save(source)
        for settings in ({"terms": "secret"}, {"terms": "", "box": "60,180,400,340"}):
            with self.subTest(settings=settings):
                res = self.call({"method": "invoke", "params": {
                    "capability": "document.pdf.redact@1", "settings": settings,
                    "inputs": {"document": {"path": source}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
                }})[0]["result"]["outputs"]["document"]
                with fitz.open(res["path"]) as doc:
                    self.assertEqual(list(doc[0].annots()), [])
                    self.assertEqual(list(doc[0].widgets()), [])
                    if settings["terms"]:
                        self.assertEqual(doc.get_toc(), [[1, "[redacted]", 1]])
                        self.assertEqual(doc.metadata["title"], "")

    def test_redacts_what_the_page_does_not_show(self):
        source = os.path.join(self.tmp, "unseen.pdf")
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((72, 200), "SECRET layer", oc=doc.add_ocg("draft", on=False))
            page.insert_text((72, 60), "SECRET cropped")
            page.insert_text((72, 300), "keep")
            field = fitz.Widget()
            field.field_type, field.field_name = fitz.PDF_WIDGET_TYPE_COMBOBOX, "n"
            field.choice_values, field.field_value = ["SECRET", "other"], "other"
            field.rect = fitz.Rect(72, 400, 350, 430)
            page.add_widget(field)
            page.set_cropbox(fitz.Rect(0, 100, 595, 842))
            doc.save(source)
        res = self.call({"method": "invoke", "params": {
            "capability": "document.pdf.redact@1", "settings": {"terms": "secret"},
            "inputs": {"document": {"path": source}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        self.assertEqual(res["props"]["redactions"], 3)
        with fitz.open(res["path"]) as doc:
            self.assertEqual([layer["on"] for layer in doc.get_ocgs().values()], [False])
            self.assertEqual(doc[0].get_text().strip(), "keep")
            for xref in range(1, doc.xref_length()):
                saved = doc.xref_object(xref).encode() + (doc.xref_stream(xref) or b"" if doc.xref_is_stream(xref) else b"")
                self.assertNotIn(b"SECRET", saved)
                self.assertNotIn("SECRET".encode().hex().encode(), saved)

    def redact(self, source, terms):
        return self.call({"method": "invoke", "params": {
            "capability": "document.pdf.redact@1", "settings": {"terms": terms},
            "inputs": {"document": {"path": source}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }})[0]

    def test_redacts_text_stored_outside_the_pages(self):
        source = os.path.join(self.tmp, "stored.pdf")
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((72, 72), "keep", oc=doc.add_ocg("SECRET layer name"))
            doc.set_metadata({"title": "keep"})
            doc.xref_set_key(int(doc.xref_get_key(-1, "Info")[1].split()[0]), "Client", "(SECRET property)")
            root, figure, xml = (doc.get_new_xref() for _ in range(3))
            doc.update_object(figure, f"<</Type/StructElem/S/Figure/P {root} 0 R/Alt(Photo of SECRET)>>")
            doc.update_object(root, f"<</Type/StructTreeRoot/K[{figure} 0 R]>>")
            doc.update_object(xml, "<</Type/Metadata/Subtype/XML>>")
            doc.update_stream(xml, b"<a>SECRET</a>")
            doc.xref_set_key(page.xref, "Metadata", f"{xml} 0 R")
            doc.xref_set_key(doc.pdf_catalog(), "StructTreeRoot", f"{root} 0 R")
            doc.xref_set_key(doc.pdf_catalog(), "OpenAction", "<</S/JavaScript/JS(var n='SECRET')>>")
            doc.save(source)
        res = self.redact(source, "secret")["result"]["outputs"]["document"]
        self.assertEqual(res["props"]["redactions"], 5)
        with fitz.open(res["path"]) as doc:
            self.assertEqual((doc[0].get_text().strip(), doc.metadata["title"]), ("keep", "keep"))
            for xref in range(1, doc.xref_length()):
                self.assertNotIn("SECRET", doc.xref_object(xref))
                self.assertNotIn(b"SECRET", doc.xref_stream(xref) or b"")

    def test_redacts_the_copies_of_page_text(self):
        source = os.path.join(self.tmp, "copies.pdf")
        with fitz.open() as doc:
            for number in range(2):     # the second page only has the term in its hidden text
                page = doc.new_page()
                page.insert_text((72, 72), "SECRET" if number == 0 else "other")
                page.insert_text((72, 300), "keep")
                xref = page.get_contents()[0]
                doc.update_stream(xref, b"/Span <</ActualText (a \\(SECRET\\)) /MCID 0>> BDC\n"
                                  + doc.xref_stream(xref) + b"\nEMC /Span <</Alt (SEC)>> BDC EMC /Span <</Alt (RET)>> BDC EMC")
                thumb, private = doc.get_new_xref(), doc.get_new_xref()
                doc.update_object(thumb, "<</Width 1/Height 1/ColorSpace/DeviceGray/BitsPerComponent 8>>")
                doc.update_stream(thumb, b"\0")
                doc.update_object(private, "<<>>")
                doc.update_stream(private, b"SECRET")
                doc.xref_set_key(page.xref, "Thumb", f"{thumb} 0 R")
                doc.xref_set_key(page.xref, "PieceInfo", f"<</App<</Private {private} 0 R>>>>")
            form = doc.get_new_xref()
            doc.update_object(form, "<<>>")
            doc.update_stream(form, b"<name>SECRET</name>")
            doc.xref_set_key(doc.pdf_catalog(), "AcroForm", f"<</Fields[]/XFA[(datasets) {form} 0 R]>>")
            doc.save(source)
        for settings in ({"terms": "secret"}, {"terms": "", "box": "60,50,200,90", "page": 1}):
            res = self.call({"method": "invoke", "params": {
                "capability": "document.pdf.redact@1", "settings": settings,
                "inputs": {"document": {"path": source}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
            }})[0]["result"]["outputs"]["document"]
            with fitz.open(res["path"]) as doc, self.subTest(settings=settings):
                self.assertIn("keep", doc[0].get_text())
                self.assertNotIn("SECRET", doc[0].get_text())
                self.assertNotIn(b"ActualText", doc[0].read_contents())
                self.assertEqual(doc.xref_get_key(doc[0].xref, "Thumb")[0], "null")
                if settings["terms"]:
                    for xref in range(1, doc.xref_length()):
                        self.assertNotIn(b"SECRET", doc.xref_stream(xref) or b"")

    def test_scan_without_matches_is_refused(self):
        source = os.path.join(self.tmp, "scan.pdf")
        with fitz.open(PDF) as typed, fitz.open() as doc:
            page = doc.new_page()
            page.insert_image(page.rect, pixmap=typed[0].get_pixmap())
            page.insert_text((72, 20), "Page 1")
            doc.save(source)
        self.assertIn("page 1 is a picture", self.redact(source, "CreativeWorkshop")["error"]["message"])
        self.assertIn("page 1 is a picture", self.redact(source, "Page")["error"]["message"])

    def test_redaction_keeps_unrelated_reading_text(self):
        source = os.path.join(self.tmp, "reading.pdf")
        with fitz.open() as doc:
            page = doc.new_page()
            for y, words, spoken in [(72, "Hello Jane Roe", "Hello Jane Roe"), (300, "Other", "Useful description")]:
                page.insert_text((72, y), words)
                x = page.get_contents()[-1]
                doc.update_stream(x, b"/Span <</ActualText (" + spoken.encode() + b") /MCID 0>> BDC\n"
                                  + doc.xref_stream(x) + b"\nEMC\n")
            doc.save(source)
        for settings in ({"terms": "Jane Roe"}, {"box": "101,60,154,80", "terms": ""}):
            with self.subTest(settings=settings):
                output = self.call({"method": "invoke", "params": {
                    "capability": "document.pdf.redact@1", "settings": settings,
                    "inputs": {"document": {"path": source}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
                }})[0]["result"]["outputs"]["document"]
                with fitz.open(output["path"]) as saved:
                    self.assertNotIn("Jane Roe", saved[0].get_text())
                    self.assertNotIn(b"Jane Roe", saved[0].read_contents())
                    self.assertIn("Useful description", saved[0].get_text())

    def test_hidden_terms_with_comments_and_split_tags(self):
        source = os.path.join(self.tmp, "tags.pdf")
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((72, 72), "keep")
            x = page.get_contents()[0]
            doc.update_stream(x, doc.xref_stream(x)
                              + b"\n/Span << /Alt (Jane Roe) >>  % producer comment between tokens\n              DP"
                              + b"\n/Span << /ActualText (Ja) >> BDC EMC /Span << /ActualText (ne Roe) >> BDC EMC"
                              + b"\n/Span << /Alt (keep this) >> DP")
            doc.save(source)
        output = self.redact(source, "Jane Roe")["result"]["outputs"]["document"]
        with fitz.open(output["path"]) as saved:
            data = saved[0].read_contents()
            self.assertNotIn(b"Jane Roe", data)
            self.assertNotIn(b"ne Roe", data)
            self.assertIn(b"keep this", data)

    def test_redaction_keeps_other_named_destinations(self):
        source = os.path.join(self.tmp, "names.pdf")
        for tree in (False, True):
            with self.subTest(tree=tree):
                with fitz.open() as doc:
                    page = doc.new_page()
                    page.insert_text((72, 72), "keep")
                    spot = f"[{page.xref} 0 R /Fit]"
                    if tree:
                        doc.xref_set_key(doc.pdf_catalog(), "Names", f"<</Dests<</Kids[<</Limits[(A)(Jane Roe)]"
                                         f"/Names[(A){spot}(Jane Roe){spot}]>><</Limits[(Z)(Z)]/Names[(Z){spot}]>>]>>>>")
                    else:
                        doc.xref_set_key(doc.pdf_catalog(), "Dests", f"<</A{spot}/Jane#20Roe{spot}/Z{spot}>>")
                    doc.save(source)
                output = self.redact(source, "Jane Roe")["result"]["outputs"]["document"]
                with fitz.open(output["path"]) as saved:
                    self.assertEqual(set(saved.resolve_names()), {"A", "Z"})
                    self.assertEqual(saved.resolve_names()["Z"]["page"], 0)
                    self.assertNotIn("Jane", saved.xref_object(saved.pdf_catalog()))

    def test_a_scan_cannot_be_skipped_after_an_unrelated_match(self):
        source = os.path.join(self.tmp, "mixed.pdf")
        with fitz.open(PDF) as typed, fitz.open() as doc:
            doc.new_page().insert_text((72, 72), "SECRET")
            scan = doc.new_page(width=200, height=400)
            for y in [0, 200]:
                scan.insert_image((0, y, 200, y + 200), pixmap=typed[0].get_pixmap(), keep_proportion=False)
            scan.set_rotation(90)
            doc.set_metadata({"title": "SECRET"})
            doc.save(source)
        self.assertIn("page 2 is a picture", self.redact(source, "SECRET")["error"]["message"])

    def test_private_metadata_does_not_count_as_a_match(self):
        source = os.path.join(self.tmp, "private.pdf")
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((72, 72), "keep")
            doc.xref_set_key(page.xref, "PieceInfo", "<</App<</Private (unrelated)>>>>")
            x = doc.get_new_xref()
            doc.update_object(x, "<< /Unused (unused) >>")
            doc._deleteObject(x)
            doc.save(source)
        output = self.redact(source, "missing")["result"]["outputs"]["document"]
        self.assertEqual(output["props"]["redactions"], 0)
        with fitz.open(output["path"]) as saved:
            self.assertIn("unrelated", saved.xref_get_key(saved[0].xref, "PieceInfo")[1])

    def test_redacts_link_and_bookmark_addresses(self):
        source = os.path.join(self.tmp, "links.pdf")
        area = fitz.Rect(72, 60, 150, 76)
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((72, 72), "Email me")
            for uri in ("mailto:jane.roe@example.com", "https://example.com/?q=jane%2Eroe",
                        "https://example.com/?q=Re:+jane.roe", "https://example.com/ok"):
                page.insert_link({"kind": fitz.LINK_URI, "from": area, "uri": uri})
            page.insert_link({"kind": fitz.LINK_GOTOR, "from": area, "file": "jane.roe.pdf", "page": 0})
            doc.set_toc([[1, "Contact", 1, {"kind": fitz.LINK_URI, "uri": "mailto:jane.roe@example.com"}],
                         [1, "Start", 1]])
            doc.save(source)
        res = self.call({"method": "invoke", "params": {
            "capability": "document.pdf.redact@1", "settings": {"terms": "Jane.Roe,re: jane"},
            "inputs": {"document": {"path": source}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        self.assertEqual(res["props"]["redactions"], 5)
        with fitz.open(res["path"]) as doc:
            self.assertEqual([link["uri"] for link in doc[0].get_links()], ["https://example.com/ok"])
            contact, start = doc.get_toc(simple=False)
            self.assertEqual((contact[1], contact[3].get("uri")), ("Contact", None))
            self.assertEqual(start[1:3], ["Start", 1])
            objects = "".join(doc.xref_object(x) for x in range(1, doc.xref_length()))
        self.assertNotIn("roe", objects)

    def test_redacts_every_kind_of_link(self):
        for name, link in (("written in the page", "/A<</S/URI/URI(mailto:jane.roe@example.com)>>"),
                           ("description", "/Contents(Mail jane.roe)/A<</S/URI/URI(https://example.com/a)>>"),
                           ("named place", "/Dest(jane.roe)"), ("named place, old style", "/Dest/jane.roe"),
                           ("script", "/A<</S/JavaScript/JS(app.alert\\('jane.roe'\\))>>"),
                           ("second action", "/A<</S/Named/N/NextPage/Next[<</S/URI/URI(mailto:jane.roe@e.com)>>]>>"),
                           ("form address", "/A<</S/SubmitForm/F<</FS/URL/F(https://example.com/jane.roe)>>>>")):
            for inline in (True, False):
                with self.subTest(name=name, inline=inline):
                    source = os.path.join(self.tmp, "links.pdf")
                    body = "<</Type/Annot/Subtype/Link/Rect[72 700 150 720]%s>>"
                    with fitz.open() as doc:
                        page, items = doc.new_page(), []
                        for text in (link, "/A<</S/URI/URI(https://example.com/ok)>>"):
                            items.append(body % text)
                            if not inline:
                                xref = doc.get_new_xref()
                                doc.update_object(xref, items[-1])
                                items[-1] = f"{xref} 0 R"
                                # tagged PDFs, such as Word's, also refer to each link from their structure
                                doc.xref_set_key(doc.pdf_catalog(), f"StructTreeRoot/K{xref}", items[-1])
                        doc.xref_set_key(page.xref, "Annots", f"[{' '.join(items)}]")
                        doc.save(source)
                    res = self.call({"method": "invoke", "params": {
                        "capability": "document.pdf.redact@1", "settings": {"terms": "jane.roe"},
                        "inputs": {"document": {"path": source}}, "output_dir": self.tmp,
                    }})[0]["result"]["outputs"]["document"]
                    self.assertEqual(res["props"]["redactions"], 1)
                    with fitz.open(res["path"]) as doc:
                        self.assertEqual([link["uri"] for link in doc[0].get_links()], ["https://example.com/ok"])
                        self.assertNotIn("roe", "".join(doc.xref_object(x) for x in range(1, doc.xref_length())))

    def test_box_on_a_rotated_page_removes_only_the_links_it_covers(self):
        for rotation in (0, 90, 180, 270):
            with self.subTest(rotation=rotation):
                source = os.path.join(self.tmp, "rotated.pdf")
                with fitz.open() as doc:
                    page = doc.new_page()
                    # turned with the page, the last two land on the box
                    for uri, area in (("covered", (110, 310, 150, 330)), ("a", (400, 690, 500, 720)), ("b", (200, 110, 290, 150))):
                        page.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(area), "uri": f"https://e.com/{uri}"})
                    page.set_rotation(rotation)
                    doc.save(source)
                res = self.call({"method": "invoke", "params": {
                    "capability": "document.pdf.redact@1", "settings": {"terms": "", "box": "100,300,160,520"},
                    "inputs": {"document": {"path": source}}, "output_dir": self.tmp,
                }})[0]["result"]["outputs"]["document"]
                with fitz.open(res["path"]) as doc:
                    self.assertEqual([link["uri"] for link in doc[0].get_links()], ["https://e.com/a", "https://e.com/b"])

    def test_refuses_terms_when_files_are_attached(self):
        embedded, pinned, associated = (os.path.join(self.tmp, f"{n}.pdf") for n in ("embedded", "pinned", "associated"))
        with fitz.open() as doc:
            doc.new_page()
            doc.embfile_add("notes.txt", b"SECRET")
            doc.save(embedded)
        with fitz.open() as doc:
            doc.new_page().add_file_annot((72, 72), b"SECRET", "notes.txt")
            doc.save(pinned)
        with fitz.open() as doc:
            doc.new_page()
            note, spec = doc.get_new_xref(), doc.get_new_xref()
            doc.update_object(note, "<</Type/EmbeddedFile>>")
            doc.update_stream(note, b"SECRET")
            doc.update_object(spec, f"<</Type/Filespec/F(notes.txt)/EF<</F {note} 0 R>>>>")
            doc.xref_set_key(doc.pdf_catalog(), "AF", f"[{spec} 0 R]")
            doc.save(associated)
        for source in (embedded, pinned, associated):
            with self.subTest(source=os.path.basename(source)):
                by_term, by_box = self.call(*({"method": "invoke", "params": {
                    "capability": "document.pdf.redact@1", "settings": settings,
                    "inputs": {"document": {"path": source}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
                }} for settings in ({"terms": "SECRET"}, {"terms": "", "box": "300,300,350,350"})))
                self.assertIn("files attached", by_term["error"]["message"])
                self.assertIn("result", by_box)

    def test_compress_and_to_svg(self):
        comp = self.call({"method": "invoke", "params": {
            "capability": "document.pdf.compress@1",
            "settings": {"dpi": 120, "jpeg_quality": 70, "deflate": True},
            "inputs": {"document": {"path": PDF, "format": "pdf"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["document"]
        self.assertTrue(os.path.isfile(comp["path"]))
        self.assertGreaterEqual(comp["props"]["pages"], 1)

        svg = self.call({"method": "invoke", "params": {
            "capability": "vector.convert.to-svg@1",
            "settings": {"page": 1, "text_as_path": True},
            "inputs": {"document": {"path": PDF, "format": "pdf"}}, "output_dir": self.tmp,
        }})[0]["result"]["outputs"]["vector"]
        with open(svg["path"], encoding="utf-8") as f:
            self.assertIn("<svg", f.read())

    def test_fill_reads_short_hex_and_rejects_other_text(self):
        short, named = self.call(*({"method": "invoke", "params": {
            "capability": "document.pdf.redact@1",
            "settings": {"terms": "", "box": "0,0,20,20", "page": 1, "fill": fill},
            "inputs": {"document": {"path": PDF}}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }} for fill in ("#fff", "white")))
        with fitz.open(short["result"]["outputs"]["document"]["path"]) as doc:
            self.assertEqual(doc[0].get_pixmap().pixel(10, 10), (255, 255, 255))
        self.assertIn("hex colour", named["error"]["message"])

    def test_redact_removes_links_that_carry_the_term(self):
        src = os.path.join(self.tmp, "linked.pdf")
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((72, 72), "Email us")
            for top, uri in ((60, "mailto:john%40acme.com"), (200, "https://example.com")):
                page.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(60, top, 130, top + 20), "uri": uri})
            doc.save(src)
        res = self.call({"method": "invoke", "params": {
            "capability": "document.pdf.redact@1", "settings": {"terms": "john@acme.com"},
            "inputs": {"document": {"path": src}}, "output_dir": self.tmp,
        }})[0]
        with fitz.open(res["result"]["outputs"]["document"]["path"]) as doc:
            self.assertEqual([link["uri"] for link in doc[0].get_links()], ["https://example.com"])

    def test_password_protected_pdf_says_to_decrypt_first(self):
        src = os.path.join(self.tmp, "locked.pdf")
        with fitz.open(PDF) as doc:
            doc.save(src, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
        replies = self.call(*({"method": "invoke", "params": {
            "capability": cap, "settings": {}, "inputs": {"document": {"path": src}}, "output_dir": self.tmp,
        }} for cap in ("document.pdf.redact@1", "document.pdf.compress@1", "vector.convert.to-svg@1")))
        for reply in replies:
            self.assertIn("document.pdf.decrypt", reply["error"]["message"])


if __name__ == "__main__":
    unittest.main()
