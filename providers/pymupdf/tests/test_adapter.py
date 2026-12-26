"""Provider tests for PyMuPDF redaction adapter."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import fitz
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ADAPTER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "adapter.py")
PDF = os.path.join(ROOT, "conformance", "fixtures", "document", "sample.pdf")


class AdapterTestCase(unittest.TestCase):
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


class PyMuPdfTests(AdapterTestCase):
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

    def compress(self, doc, **settings):
        """Compress a document, returning the one before and the one after."""
        folder = tempfile.mkdtemp(dir=self.tmp)
        source = os.path.join(folder, "before.pdf")
        doc.save(source)
        doc.close()
        response = self.call({"method": "invoke", "params": {
            "capability": "document.pdf.compress@1", "settings": {"dpi": 72, "jpeg_quality": 80, **settings},
            "inputs": {"document": {"path": source}}, "output_dir": folder}})[0]
        out = response["result"]["outputs"]["document"]
        self.assertEqual(out["props"]["bytes"], os.path.getsize(out["path"]))
        before, after = fitz.open(source), fitz.open(out["path"])
        self.addCleanup(before.close)
        self.addCleanup(after.close)
        return before, after

    def difference(self, before, after):
        """The average difference between two first pages, from 0 (the same) to 255."""
        a, b = (doc[0].get_pixmap(dpi=72).samples for doc in (before, after))
        self.assertEqual(len(a), len(b))
        return sum(abs(x - y) for x, y in zip(a, b)) / len(a)

    @staticmethod
    def photo(width=600, height=400, space=fitz.csRGB):
        """A smooth colorful picture, like a photo."""
        pixels = bytes(channel for y in range(height) for x in range(width)
                       for channel in (x * 255 // width, y * 255 // height, 90 + (x + y) % 40))
        picture = fitz.Pixmap(fitz.csRGB, width, height, pixels, False)
        return picture if space is fitz.csRGB else fitz.Pixmap(space, picture)

    @staticmethod
    def raw(doc, dictionary, data=None):
        """Add an object written in PDF's own language."""
        xref = doc.get_new_xref()
        doc.update_object(xref, dictionary)
        if data is not None:
            doc.update_stream(xref, data, new=True)
        return xref

    def test_compressing_keeps_gradients_and_the_text_they_fill(self):
        doc = fitz.open()
        page = doc.new_page(width=200, height=200)
        font = self.raw(doc, "<</Type/Font/Subtype/Type1/BaseFont/Helvetica-Bold>>")
        shade = self.raw(doc, "<</ShadingType 2/ColorSpace/DeviceRGB/Coords[0 0 200 0]/Extend[true true]"
                              "/Function<</FunctionType 2/Domain[0 1]/C0[1 0 0]/C1[0 0 1]/N 1>>>>")
        page.insert_image((120, 20, 180, 60), pixmap=self.photo())
        photo = page.get_images()[0]
        doc.xref_set_key(page.xref, "Resources", f"<</Font<</F {font} 0 R>>/Shading<</S {shade} 0 R>>"
                         f"/Pattern<</P<</PatternType 2/Shading {shade} 0 R>>>>/XObject<</{photo[7]} {photo[0]} 0 R>>>>")
        doc.update_stream(page.get_contents()[-1], page.read_contents() + b"\nq 10 10 180 40 re W n /S sh Q "
                          b"/Pattern cs /P scn BT /F 40 Tf 10 80 Td (Title) Tj ET 10 60 100 10 re f")
        before, after = self.compress(doc)
        self.assertLess(self.difference(before, after), 1)
        self.assertLess(after[0].get_images()[0][2], 100)       # the photo on the same page is still made smaller

    def test_pictures_shrink_to_the_size_they_are_shown_at(self):
        for name, space in (("color", fitz.csRGB), ("gray", fitz.csGRAY), ("print", fitz.csCMYK)):
            with self.subTest(space=name):
                doc = fitz.open()
                page = doc.new_page(width=200, height=200)
                page.insert_image((10, 10, 160, 110), pixmap=self.photo(space=space))
                before, after = self.compress(doc)
                self.assertEqual(after[0].get_images()[0][2:4], (150, 100))
                self.assertLess(self.difference(before, after), 2)
                self.assertLess(os.path.getsize(after.name), os.path.getsize(before.name) / 2)

    def test_a_picture_used_twice_stays_sharp_in_its_larger_place(self):
        doc = fitz.open()
        page = doc.new_page(width=700, height=500)
        xref = page.insert_image((10, 10, 40, 30), pixmap=self.photo())
        page.insert_image((50, 50, 350, 250), xref=xref)
        self.assertEqual(self.compress(doc)[1][0].get_images()[0][2:4], (300, 200))

    def test_see_through_pictures_stay_see_through(self):
        picture = fitz.Pixmap(self.photo(), 1)
        picture.set_alpha(bytes(255 if x < 300 else 60 for _ in range(400) for x in range(600)))
        doc = fitz.open()
        page = doc.new_page(width=200, height=200)
        page.draw_rect((0, 0, 200, 200), fill=(0, 0.6, 0))
        page.insert_image((10, 10, 160, 110), pixmap=picture)
        before, after = self.compress(doc)
        self.assertLess(self.difference(before, after), 2)
        self.assertEqual(after[0].get_images()[0][2:4], (150, 100))
        mask = after[0].get_images()[0][1]
        self.assertEqual([after.xref_get_key(mask, key)[1] for key in ("Width", "Height")], ["150", "100"])

    def test_shared_transparency_keeps_enough_pixels_for_both_pictures(self):
        doc = fitz.open()
        page = doc.new_page(width=350, height=150)
        picture = fitz.Pixmap(self.photo(), 1)
        picture.set_alpha(bytes(255 if x % 40 < 20 else 60 for _ in range(400) for x in range(600)))
        first = page.insert_image((0, 0, 60, 40), pixmap=picture)
        second = page.insert_image((100, 0, 250, 100), pixmap=self.photo(space=fitz.csGRAY))
        doc.xref_set_key(second, "SMask", doc.xref_get_key(first, "SMask")[1])
        before, after = self.compress(doc)
        images = after[0].get_images()
        self.assertEqual([image[2] for image in images], [150, 150])
        self.assertEqual(images[0][1], images[1][1])
        self.assertGreaterEqual(int(after.xref_get_key(images[0][1], "Width")[1]), 150)
        self.assertLess(self.difference(before, after), 2)

    def test_pictures_that_state_their_color_range_are_shrunk_too(self):
        for name, space, decode in (("usual", fitz.csRGB, "[0 1 0 1 0 1]"), ("negative", fitz.csRGB, "[1 0 1 0 1 0]"),
                                    ("print photo from Photoshop", fitz.csCMYK, "[1 0 1 0 1 0 1 0]")):
            with self.subTest(range=name):
                doc = fitz.open()
                page = doc.new_page(width=200, height=200)
                xref = page.insert_image((10, 10, 160, 110), pixmap=self.photo(space=space))
                doc.xref_set_key(xref, "Decode", decode)
                before, after = self.compress(doc)
                self.assertEqual(after[0].get_images()[0][2:4], (150, 100))
                self.assertLess(self.difference(before, after), 2)

    def test_pictures_that_would_be_harmed_are_left_alone(self):
        stripes = bytes(0xF0 if (y // 2) % 2 else 0x0F for y in range(600) for _ in range(75))
        colors = bytes((x // 60) % 4 for _ in range(400) for x in range(600))
        for name, dictionary, data in (
                ("scan", "/Width 600/Height 600/BitsPerComponent 1/ColorSpace/DeviceGray", stripes),
                ("stencil", "/Width 600/Height 600/BitsPerComponent 1/ImageMask true", stripes),
                ("color key", "/Width 600/Height 400/BitsPerComponent 8/Mask[1 1]"
                              "/ColorSpace[/Indexed/DeviceRGB 3<FF000000FF000000FFFFFF00>]", colors)):
            with self.subTest(picture=name):
                doc = fitz.open()
                page = doc.new_page(width=200, height=200)
                page.draw_rect((0, 0, 200, 200), fill=(0.8, 0.9, 1))
                image = self.raw(doc, f"<</Type/XObject/Subtype/Image{dictionary}>>", data)
                doc.xref_set_key(page.xref, "Resources", f"<</XObject<</I {image} 0 R>>>>")
                doc.update_stream(page.get_contents()[-1], page.read_contents() + b"\nq 60 0 0 60 50 50 cm /I Do Q")
                before, after = self.compress(doc)
                self.assertEqual(self.difference(before, after), 0)
                self.assertEqual(after[0].get_images()[0][2:4], before[0].get_images()[0][2:4])

    def test_a_slightly_damaged_pdf_still_works(self):
        path = os.path.join(self.tmp, "damaged.pdf")
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Still readable")
        doc.update_stream(page.get_contents()[-1], page.read_contents() + b"\n/Tag <<1 2>> BDC EMC")
        doc.save(path)      # a mistake in the page: MuPDF skips it and prints a warning
        doc.close()
        for name in ("document.pdf.compress", "document.pdf.redact", "vector.convert.to-svg"):
            with self.subTest(utility=name):
                replies = self.call({"method": "invoke", "params": {
                    "capability": f"{name}@1", "settings": {"terms": "readable"}, "inputs": {"document": {"path": path}},
                    "output_dir": tempfile.mkdtemp(dir=self.tmp)}})
                self.assertEqual(len(replies), 1)
                self.assertIn("result", replies[0])

    def test_a_picture_with_its_own_transparency_is_left_alone(self):
        data = io.BytesIO()
        Image.linear_gradient("L").resize((600, 400)).convert("LA").save(data, "JPEG2000")
        doc = fitz.open()
        page = doc.new_page(width=200, height=200)
        xref = page.insert_image((10, 10, 160, 110), pixmap=self.photo(space=fitz.csGRAY))
        doc.update_stream(xref, data.getvalue(), compress=False)
        doc.xref_set_key(xref, "Filter", "/JPXDecode")
        before, after = self.compress(doc)
        self.assertEqual(self.difference(before, after), 0)

    def test_one_damaged_picture_does_not_stop_the_others(self):
        doc = fitz.open()
        page = doc.new_page(width=200, height=200)
        page.insert_image((10, 10, 160, 110), pixmap=self.photo())
        damaged = page.insert_image((10, 120, 85, 170), pixmap=self.photo(500, 400))
        doc.update_stream(damaged, b"not a picture", compress=False)
        doc.xref_set_key(damaged, "Filter", "/DCTDecode")
        _, after = self.compress(doc)
        self.assertEqual({image[2] for image in after[0].get_images()}, {150, 500})

    def test_compressing_never_makes_a_pdf_bigger(self):
        doc = fitz.open()
        doc.new_page().insert_text((72, 72), "Already small")
        path = os.path.join(self.tmp, "small.pdf")
        doc.ez_save(path)
        doc.close()
        before, after = self.compress(fitz.open(path), deflate=False)
        self.assertLessEqual(os.path.getsize(after.name), os.path.getsize(before.name))
        self.assertIn("Already small", after[0].get_text())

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

    def booklet_request(self, source, out_dir, **settings):
        return {"method": "invoke", "params": {
            "capability": "document.pdf.booklet@1", "settings": settings,
            "inputs": {"document": {"path": source}}, "output_dir": out_dir,
        }}

    def booklet(self, source, **settings):
        return self.call(self.booklet_request(source, self.tmp, **settings))[0]

    def numbered_pdf(self, count, blank=None):
        path = os.path.join(self.tmp, "pages.pdf")
        with fitz.open() as doc:
            for number in range(1, count + 1):
                page = doc.new_page(width=200, height=300)
                if number != blank:
                    page.insert_text((95, 150), str(number))
            doc.save(path)
        return path

    def assert_booklet(self, source, expected, blanks, **settings):
        result = self.booklet(source, **settings)["result"]["outputs"]["document"]
        self.assertEqual(result["props"]["blank_pages"], blanks)
        self.assertEqual(result["props"]["pages"], len(expected))
        self.assertEqual(result["props"]["sheets"], len(expected) // 2)
        with fitz.open(result["path"]) as doc:
            self.assertEqual(len(doc), len(expected))
            for page, pair in zip(doc, expected):
                self.assertEqual(page.rect, fitz.Rect(0, 0, 842, 595))
                self.assertEqual(page.rotation, 0)
                halves = (fitz.Rect(x, 0, x + 421, 595) for x in (0, 421))
                self.assertEqual(tuple(page.get_text(clip=r).strip() for r in halves), pair)

    def test_booklet_produces_identical_pdf_bytes(self):
        source = self.numbered_pdf(4)
        replies = self.call(*(self.booklet_request(source, tempfile.mkdtemp(dir=self.tmp)) for _ in range(2)))
        first, second = (reply["result"]["outputs"]["document"]["path"] for reply in replies)
        with open(first, "rb") as a, open(second, "rb") as b:
            self.assertEqual(a.read(), b.read())

    def test_booklet_refuses_layers_before_hidden_artwork_can_appear(self):
        source = os.path.join(self.tmp, "layers.pdf")
        with fitz.open() as doc:
            draft = doc.add_ocg("Draft", on=False)
            page = doc.new_page()
            page.insert_text((50, 50), "Approved")
            page.insert_text((50, 90), "Proof only", oc=draft)
            doc.save(source)
        with fitz.open(source) as doc:
            self.assertNotIn("Proof only", doc[0].get_text())
        reply = self.booklet(source)
        self.assertIn("error", reply)
        self.assertIn("layers", reply["error"]["message"])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "booklet.pdf")))

    def test_booklet_orders_both_sides_from_the_outer_sheet_in(self):
        source = self.numbered_pdf(8)
        pairs = [("8", "1"), ("2", "7"), ("6", "3"), ("4", "5")]
        self.assert_booklet(source, pairs, 0)
        self.assert_booklet(source, [(b, a) for a, b in pairs], 0, binding="right")

    def test_booklet_pads_only_at_the_end_and_keeps_blank_backs(self):
        self.assert_booklet(self.numbered_pdf(1), [("", "1"), ("", "")], 3)
        self.assert_booklet(self.numbered_pdf(2), [("", "1"), ("2", "")], 2)
        self.assert_booklet(self.numbered_pdf(3), [("1", ""), ("3", "2")], 1, binding="right")
        self.assert_booklet(self.numbered_pdf(5, blank=3),
                            [("", "1"), ("2", ""), ("", ""), ("4", "5")], 3)

    def test_booklet_fits_rotated_crops_without_stretching_or_rasterizing(self):
        source = os.path.join(self.tmp, "mixed.pdf")
        with fitz.open() as doc:
            for angle in (0, 90, 180, 270):
                size = 100 if angle in (90, 180) else 200
                page = doc.new_page(width=320, height=500)
                crop = fitz.Rect(40, 50, 40 + size, 50 + 2 * size)
                page.draw_rect(crop, color=None, fill=(0, 0, 1))
                page.draw_rect((40, 50, 80, 90), color=None, fill=(1, 0, 0))
                page.insert_text((80, 160), "Sharp")
                page.set_cropbox(crop)
                page.set_rotation(angle)
            doc.save(source)

        result = self.booklet(source, paper="us-letter", margin_mm=12.7)["result"]["outputs"]["document"]
        with fitz.open(result["path"]) as doc:
            # Half a Letter sheet minus a half-inch inset leaves 324 x 540 points.
            # A 1:2 crop fills the height, a 2:1 crop fills the width.
            for page, corners in zip(doc, [((55, 370), (470, 55)), ((340, 240), (720, 550))]):
                self.assertEqual(page.rect, fitz.Rect(0, 0, 792, 612))
                self.assertEqual(page.get_images(), [])
                self.assertEqual(page.get_text().count("Sharp"), 2)
                boxes = [d["rect"] for d in page.get_drawings() if d["fill"] == (0, 0, 1)]
                self.assertEqual(len(boxes), 2)
                for box, target in zip(boxes, [(36, 225, 360, 387), (459, 36, 729, 576)]):
                    for actual, expected in zip(box, target):
                        self.assertAlmostEqual(actual, expected, places=2)
                pixels = page.get_pixmap()
                for x, y in corners:
                    self.assertEqual(pixels.pixel(x, y), (255, 0, 0))
        with fitz.open(source) as doc:
            self.assertEqual([p.rotation for p in doc], [0, 90, 180, 270])

    def test_booklet_prints_annotations_and_filled_fields_without_screen_notes(self):
        source = os.path.join(self.tmp, "form.pdf")
        with fitz.open() as doc:
            page = doc.new_page(width=300, height=400)
            page.add_freetext_annot((20, 20, 250, 50), "Approved")
            stamp = page.add_rect_annot((20, 60, 80, 120))
            stamp.set_colors(fill=(1, 0, 0))
            stamp.update()
            for y, flags in [(140, 0), (190, fitz.PDF_ANNOT_IS_PRINT | fitz.PDF_ANNOT_IS_HIDDEN)]:
                note = page.add_freetext_annot((20, y, 250, y + 30), "Private")
                note.set_flags(flags)
            field = fitz.Widget()
            field.field_type = fitz.PDF_WIDGET_TYPE_TEXT
            field.field_name, field.field_value = "attendee", "Alex"
            field.rect = fitz.Rect(20, 240, 200, 270)
            page.add_widget(field)
            page.set_rotation(90)
            doc.save(source)

        result = self.booklet(source, paper="us-letter", margin_mm=0)["result"]["outputs"]["document"]
        with fitz.open(result["path"]) as doc:
            page = doc[0]
            self.assertIn("Approved", page.get_text())
            self.assertIn("Alex", page.get_text())
            self.assertNotIn("Private", page.get_text())
            self.assertEqual(page.get_pixmap().pixel(703, 207), (255, 0, 0))
            self.assertFalse(list(page.widgets()))
            self.assertFalse(list(page.annots()))
        with fitz.open(source) as doc:
            page = doc[0]
            self.assertEqual(page.first_widget.field_value, "Alex")
            self.assertEqual(len(list(page.annots())), 4)

    def test_booklet_paper_sizes_and_margin_limits(self):
        source = self.numbered_pdf(1)
        for paper, width, height, margin in (("a5", 595, 420, 50), ("a3", 1191, 842, 0),
                                              ("us-legal", 1008, 612, 5)):
            with self.subTest(paper=paper):
                result = self.booklet(source, paper=paper, margin_mm=margin)["result"]["outputs"]["document"]
                with fitz.open(result["path"]) as doc:
                    self.assertEqual(doc[0].rect, fitz.Rect(0, 0, width, height))
                    self.assertEqual(doc[0].get_text().strip(), "1")

    def test_booklet_rejects_invalid_settings(self):
        for key, value in (("binding", "top"), ("paper", "unknown"), ("margin_mm", -1),
                           ("margin_mm", 51), ("margin_mm", True), ("margin_mm", "wide")):
            with self.subTest(key=key, value=value):
                self.assertIn(key, self.booklet(PDF, **{key: value})["error"]["message"])

    def test_password_protected_pdf_says_to_decrypt_first(self):
        src = os.path.join(self.tmp, "locked.pdf")
        with fitz.open(PDF) as doc:
            doc.save(src, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
        replies = self.call(*({"method": "invoke", "params": {
            "capability": cap, "settings": {}, "inputs": {"document": {"path": src}}, "output_dir": self.tmp,
        }} for cap in ("document.pdf.redact@1", "document.pdf.compress@1", "document.pdf.booklet@1",
                       "vector.convert.to-svg@1")))
        for reply in replies:
            self.assertIn("document.pdf.decrypt", reply["error"]["message"])


class InterleaveTests(AdapterTestCase):
    def scan(self, name, numbers):
        path = os.path.join(self.tmp, name + ".pdf")
        with fitz.open() as doc:
            for number in numbers:
                page = doc.new_page(width=200 + number, height=300)
                page.set_cropbox(fitz.Rect(10, 10, 190, 290))
                page.set_rotation(90 * (number % 4))
                if number:
                    page.insert_text((40, 60), str(number))
            doc.save(path)
        return path

    def interleave(self, fronts, backs, **settings):
        inputs = {"document": {"path": fronts}}
        if backs:
            inputs["backs"] = {"path": backs}
        return self.call({"method": "invoke", "params": {
            "capability": "document.pdf.interleave@1", "settings": settings,
            "inputs": inputs, "output_dir": self.tmp,
        }})[0]

    def test_both_back_orders_preserve_page_geometry_and_searchable_text(self):
        fronts = self.scan("fronts", [1, 3, 5])
        for numbers, settings in [([2, 4, 6], {}), ([6, 4, 2], {"back_order": "reversed"})]:
            with self.subTest(numbers=numbers):
                backs = self.scan("backs", numbers)
                result = self.interleave(fronts, backs, **settings)["result"]["outputs"]["document"]
                self.assertEqual(result["props"]["pages"], 6)
                with fitz.open(result["path"]) as doc:
                    self.assertEqual(len(doc), 6)
                    for number, page in enumerate(doc, 1):
                        self.assertEqual(page.get_text().strip(), str(number))
                        self.assertEqual(page.mediabox.width, 200 + number)
                        self.assertEqual(page.cropbox, fitz.Rect(10, 10, 190, 290))
                        self.assertEqual(page.rotation, 90 * (number % 4))

    def test_blank_back_is_kept_and_last_front_stays_last(self):
        fronts = self.scan("fronts", [1, 3, 5])
        backs = self.scan("backs", [4, 0])
        result = self.interleave(fronts, backs, back_order="reversed")["result"]["outputs"]["document"]
        self.assertEqual(result["props"]["front_pages"], 3)
        self.assertEqual(result["props"]["back_pages"], 2)
        with fitz.open(result["path"]) as doc:
            self.assertEqual([page.get_text().strip() for page in doc], ["1", "", "3", "4", "5"])

    def test_mismatches_report_both_counts_before_writing(self):
        for a, b in [(1, 2), (3, 1)]:
            fronts = self.scan("fronts", range(a))
            backs = self.scan("backs", range(b))
            message = self.interleave(fronts, backs)["error"]["message"]
            self.assertIn(f"{a} front pages and {b} back pages", message)
            self.assertFalse(os.path.exists(os.path.join(self.tmp, "interleaved.pdf")))

    def test_missing_backs_and_invalid_order(self):
        self.assertIn("backs", self.interleave(PDF, None)["error"]["message"])
        self.assertIn("back_order", self.interleave(PDF, PDF, back_order="auto")["error"]["message"])

    def test_rejects_locked_and_layered_scans_on_either_side(self):
        locked = os.path.join(self.tmp, "locked.pdf")
        layered = os.path.join(self.tmp, "layers.pdf")
        with fitz.open(PDF) as doc:
            doc.save(locked, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
            doc.add_ocg("Hidden", on=False)
            doc.save(layered)
        for source, message in [(locked, "decrypt"), (layered, "layers")]:
            for inputs in [(source, PDF), (PDF, source)]:
                self.assertIn(message, self.interleave(*inputs)["error"]["message"])


class CompareTests(AdapterTestCase):
    def pdf(self, name, draw, size=(120, 90), rotation=0):
        path = os.path.join(self.tmp, name)
        with fitz.open() as doc:
            for marks in draw:
                page = doc.new_page(width=size[0], height=size[1])
                for x, colour in marks:
                    page.draw_rect((x, 10, x + 10, 20), color=None, fill=colour)
                page.set_rotation(rotation)
            doc.save(path)
        return path

    def comparison_request(self, original, revised, **settings):
        inputs = {"document": {"path": original}}
        if revised:
            inputs["revised"] = {"path": revised}
        return {"method": "invoke", "params": {
            "capability": "document.pdf.compare@1", "settings": settings, "inputs": inputs,
            "output_dir": tempfile.mkdtemp(dir=self.tmp),
        }}

    def compare(self, original, revised, **settings):
        return self.call(self.comparison_request(original, revised, **settings))[0]

    def report(self, *args, **settings):
        result = self.compare(*args, **settings)["result"]["outputs"]["document"]
        self.assertEqual(result["props"]["bytes"], os.path.getsize(result["path"]))
        return fitz.open(result["path"]), result["props"]

    def test_same_comparison_produces_identical_pdf_bytes(self):
        original = self.pdf("old.pdf", [[]])
        revised = self.pdf("new.pdf", [[(20, (0, 0, 0))]])
        replies = self.call(*(self.comparison_request(original, revised) for _ in range(2)))
        first, second = (reply["result"]["outputs"]["document"]["path"] for reply in replies)
        with open(first, "rb") as a, open(second, "rb") as b:
            self.assertEqual(a.read(), b.read())

    def test_highlights_both_directions_and_colour_only_changes(self):
        black = (0, 0, 0)
        old = self.pdf("old.pdf", [[(10, black), (50, (1, 0, 0)), (70, black)]])
        new = self.pdf("new.pdf", [[(30, black), (50, (0, 0, 1)), (70, black)]])
        # The red to blue change is also detectable when luminance differences are ignored.
        report, props = self.report(old, new, dpi=72, tolerance=60)
        with report:
            self.assertEqual(props["changed_pages"], 1)
            pixels = report[0].get_pixmap()
            self.assertEqual(pixels.pixel(15, 61), (0, 93, 194))
            self.assertEqual(pixels.pixel(35, 61), (197, 77, 0))
            self.assertEqual(pixels.pixel(55, 61), (118, 41, 165))
            self.assertEqual(pixels.pixel(75, 61), (119, 119, 119))
            self.assertEqual(pixels.pixel(95, 61), (255, 255, 255))

    def test_changed_only_keeps_original_numbers_and_blank_added_or_removed_pages(self):
        old = self.pdf("old.pdf", [[], [], []])
        new = self.pdf("new.pdf", [[], [(10, (0, 0, 0))], [], []])
        for left, right, label in ((old, new, "Added"), (new, old, "Removed")):
            report, props = self.report(left, right, pages="changed")
            with report:
                self.assertEqual((props["compared_pages"], props["changed_pages"], len(report)), (4, 2, 2))
                self.assertEqual(props[label.lower() + "_pages"], 1)
                self.assertIn("Page 2 - Changed", report[0].get_text())
                self.assertIn("Page 4 - " + label, report[1].get_text())
        report, props = self.report(old, new)
        with report:
            self.assertEqual(len(report), 4)
            self.assertIn("Page 1 - Unchanged", report[0].get_text())

    def test_same_appearance_and_tolerance_produce_a_valid_summary(self):
        old = self.pdf("old.pdf", [[(10, (0, 0, 0))]])
        new = self.pdf("new.pdf", [[(10, (1 / 255, 0, 0))]])
        for other, tolerance in ((old, 0), (new, 1)):
            report, props = self.report(old, other, pages="changed", tolerance=tolerance)
            with report:
                self.assertEqual(props["changed_pages"], 0)
                self.assertIn("No visual differences", report[0].get_text())
        report, props = self.report(old, new)
        with report:
            self.assertEqual(props["changed_pages"], 1)

    def test_same_visible_crop_ignores_metadata_and_hidden_artwork(self):
        paths = []
        for index in range(2):
            path = os.path.join(self.tmp, f"crop{index}.pdf")
            with fitz.open() as doc:
                page = doc.new_page(width=200, height=200)
                page.insert_text((60, 80), "Same price")
                if index:
                    page.insert_text((10, 20), "Outside the crop")
                    doc.set_metadata({"title": "Second edition"})
                page.set_cropbox(fitz.Rect(50, 50, 170, 140))
                doc.save(path)
            paths.append(path)
        report, props = self.report(*paths)
        with report:
            self.assertEqual(props["changed_pages"], 0)
            self.assertIn("Unchanged", report[0].get_text())

    def test_rotated_pages_and_size_only_changes(self):
        marks = [[(10, (0, 0, 0))]]
        original = self.pdf("old.pdf", marks)
        rotated = self.pdf("rotated.pdf", marks, rotation=90)
        report, props = self.report(original, rotated, dpi=72)
        with report:
            self.assertEqual(props["changed_pages"], 1)
            self.assertIn("120 x 90 to 90 x 120", report[0].get_text())
            self.assertEqual(report[0].get_pixmap().pixel(75, 61), (197, 77, 0))
        bigger = self.pdf("larger.pdf", marks, size=(130, 90))
        report, props = self.report(original, bigger, pages="changed")
        with report:
            self.assertEqual(props["changed_pages"], 1)
            self.assertIn("Size:", report[0].get_text())

    def test_scan_and_visible_note_changes(self):
        paths = []
        for index in range(3):
            path = os.path.join(self.tmp, f"scan{index}.pdf")
            with fitz.open() as doc:
                page = doc.new_page(width=120, height=90)
                png = io.BytesIO()
                Image.new("RGB", (40, 40), "white" if index == 0 else "black").save(png, "PNG")
                page.insert_image((10, 10, 50, 50), stream=png.getvalue())
                if index == 2:
                    page.add_freetext_annot((60, 10, 115, 40), "New")
                doc.save(path)
            paths.append(path)
        for first, second in zip(paths, paths[1:]):
            report, props = self.report(first, second)
            with report:
                self.assertEqual(props["changed_pages"], 1)

    def test_refuses_bad_settings_missing_input_locked_pdf_and_oversized_page(self):
        for settings in ({"dpi": 0}, {"dpi": 301}, {"tolerance": -1}, {"tolerance": True}, {"pages": "odd"}):
            with self.subTest(settings=settings):
                self.assertIn(next(iter(settings)), self.compare(PDF, PDF, **settings)["error"]["message"])
        self.assertIn("revised", self.compare(PDF, None)["error"]["message"])
        png = os.path.join(self.tmp, "image.png")
        Image.new("RGB", (10, 10)).save(png)
        self.assertIn("both inputs", self.compare(PDF, png)["error"]["message"])
        locked = os.path.join(self.tmp, "locked.pdf")
        with fitz.open(PDF) as doc:
            doc.save(locked, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
        for left, right in ((PDF, locked), (locked, PDF)):
            self.assertIn("decrypt", self.compare(left, right)["error"]["message"])
        huge = self.pdf("huge.pdf", [[]], size=(10000, 10000))
        self.assertIn("lower the dpi", self.compare(PDF, huge)["error"]["message"])


class FillFormTests(AdapterTestCase):
    """Values are checked twice: what the file stores, and what a reader sees on the page."""
    BOXES = {"name": (150, 70, 400, 90), "auto": (150, 110, 400, 130), "notes": (150, 150, 400, 190),
             "agree": (150, 200, 165, 215), "country": (150, 230, 300, 250), "size": (150, 260, 300, 300),
             "locked": (150, 320, 400, 340), "code": (150, 350, 400, 370)}

    def form(self, name="form.pdf"):
        path = os.path.join(self.tmp, name)
        kinds = {"agree": fitz.PDF_WIDGET_TYPE_CHECKBOX, "country": fitz.PDF_WIDGET_TYPE_COMBOBOX,
                 "size": fitz.PDF_WIDGET_TYPE_LISTBOX}
        with fitz.open() as doc:
            page = doc.new_page()
            for key, box in self.BOXES.items():
                field = fitz.Widget()
                field.field_type, field.field_name = kinds.get(key, fitz.PDF_WIDGET_TYPE_TEXT), key
                field.rect, field.border_width, field.border_color = fitz.Rect(box), 1, (0, 0, 0)
                field.text_fontsize = 0 if key == "auto" else 12
                if key in ("country", "size"):
                    field.choice_values = ["Pakistan", "Japan", "Peru"] if key == "country" else ["S", "M", "L", "XL", "XXL"]
                field.field_value = {"agree": False, "country": "Pakistan", "size": "S", "locked": "fixed"}.get(key, "")
                field.field_flags = {"notes": fitz.PDF_TX_FIELD_IS_MULTILINE, "locked": 1}.get(key, 0)
                field.text_maxlen = 4 if key == "code" else 0
                page.add_widget(field)
            doc.save(path)
        return path

    def radio_form(self, states=("basic", "pro"), flags=49152):
        """Two round buttons that share one field, which PyMuPDF cannot create by itself."""
        path = os.path.join(self.tmp, "radio.pdf")
        with fitz.open() as doc:
            page = doc.new_page()
            parent, kids = doc.get_new_xref(), []
            for n, state in enumerate(states):
                looks = []
                for drawing in (b"0 0 0 rg 4 4 7 7 re f", b" "):
                    looks.append(doc.get_new_xref())
                    doc.update_object(looks[-1], "<</Type/XObject/Subtype/Form/BBox[0 0 15 15]>>")
                    doc.update_stream(looks[-1], drawing, new=True)
                kids.append(doc.get_new_xref())
                doc.update_object(kids[-1], f"<</Type/Annot/Subtype/Widget/Rect[50 {600 - n * 40} 65 {615 - n * 40}]/F 4/AS/Off"
                                            f"/Parent {parent} 0 R/AP<</N<</{state.replace(" ", "#20")} {looks[0]} 0 R/Off {looks[1]} 0 R>>>>>>")
            refs = " ".join(f"{kid} 0 R" for kid in kids)
            doc.update_object(parent, f"<</FT/Btn/Ff {flags}/T(plan)/V/Off/Kids[{refs}]>>")
            doc.xref_set_key(page.xref, "Annots", f"[{refs}]")
            doc.xref_set_key(doc.pdf_catalog(), "AcroForm", f"<</Fields[{parent} 0 R]>>")
            doc.save(path)
        return path

    def fill(self, data, form=None, settings=None):
        answers = os.path.join(tempfile.mkdtemp(dir=self.tmp), "answers.json")
        with open(answers, "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        return self.call({"method": "invoke", "params": {
            "capability": "document.pdf.fill-form@1", "settings": settings or {}, "output_dir": tempfile.mkdtemp(dir=self.tmp),
            "inputs": {"document": {"path": form or self.form()}, "data": {"path": answers}}}})[0]

    def filled(self, data, form=None, settings=None):
        res = self.fill(data, form, settings)
        self.assertNotIn("error", res)
        return res["result"]["outputs"]["document"]

    def stored(self, path):
        with fitz.open(path) as doc:
            return {w.field_name: w.field_value for page in doc for w in page.widgets()}

    def ink(self, path, key):
        """Rows of the picture, in points from the top of the box, that have ink inside the border."""
        with fitz.open(path) as doc:
            box = fitz.Rect(self.BOXES[key]) + (2, 2, -2, -2)
            pix = doc[0].get_pixmap(dpi=144, clip=box, colorspace=fitz.csGRAY)
            return [y / 2 for y in range(pix.height) if min(pix.samples[y * pix.stride:(y + 1) * pix.stride]) < 128]

    def seen(self, path, key):
        with fitz.open(path) as doc:
            return doc[0].get_text(clip=fitz.Rect(self.BOXES[key])).strip()

    def test_fill_text_checkbox_and_choices(self):
        out = self.filled({"name": "Ayesha Khan", "notes": "Line one\nLine two", "agree": True, "country": "Japan", "code": 42})
        self.assertEqual(out["props"]["filled"], 5)
        stored = self.stored(out["path"])
        self.assertEqual((stored["name"], stored["country"], stored["code"]), ("Ayesha Khan", "Japan", "42"))
        self.assertEqual((stored["locked"], stored["size"]), ("fixed", "S"))
        for key, text in (("name", "Ayesha Khan"), ("notes", "Line one\nLine two"), ("country", "Japan"), ("code", "42")):
            self.assertEqual(self.seen(out["path"], key), text)
        self.assertTrue(self.ink(out["path"], "agree"))
        off = self.filled({"agree": False}, form=out["path"])
        self.assertFalse(self.ink(off["path"], "agree"))

    def test_fill_draws_other_scripts_whole_and_inside_the_box(self):
        for key in ("name", "auto", "notes"):
            for text in ("\u0633\u0627\u0631\u0645 \u062e\u0627\u0646", "\u673a\u5bc6", "Zo\u00eb \u0141ukasz"):
                with self.subTest(key=key, text=text):
                    path = self.filled({key: text})["path"]
                    self.assertEqual(self.stored(path)[key], text)
                    rows = self.ink(path, key)
                    self.assertGreater(len(rows) / 2, 5)
                    self.assertGreater(rows[0], 0)
                    self.assertLess(rows[-1], 15.5)
                    with fitz.open(path) as doc:
                        field = next(w for w in doc[0].widgets() if w.field_name == key)
                        self.assertEqual(field.field_flags, fitz.PDF_TX_FIELD_IS_MULTILINE if key == "notes" else 0)

    def test_fill_does_not_cut_other_scripts_in_a_low_box(self):
        for height in (12, 14, 17, 40):
            path = os.path.join(self.tmp, f"low{height}.pdf")
            with fitz.open() as doc:
                field = fitz.Widget()
                field.field_type, field.field_name, field.text_fontsize = fitz.PDF_WIDGET_TYPE_TEXT, "name", 12
                field.rect = fitz.Rect(50, 100, 250, 100 + height)
                doc.new_page().add_widget(field)
                doc.save(path)
            for text in ("\u0639\u0627\u0626\u0634\u06c1 \u062e\u0627\u0646", "\u673a\u5bc6", "\u0141ukasz gy"):
                with self.subTest(height=height, text=text), fitz.open(self.filled({"name": text}, path)["path"]) as doc:
                    pix = doc[0].get_pixmap(dpi=288, clip=(50, 100, 250, 100 + height), colorspace=fitz.csGRAY)
                    rows = [y / 4 for y in range(pix.height) if min(pix.samples[y * pix.stride:(y + 1) * pix.stride]) < 200]
                    # text that reaches the edge of the drawing area, 1 point inside the box, has been cut
                    self.assertGreater(rows[0], 1)
                    self.assertLess(rows[-1], height - 1.25)
                    self.assertLess(abs(rows[0] + rows[-1] - height), 5)

    def test_fill_list_shows_which_items_are_chosen(self):
        for choice in ("M", "XXL"):        # the second one is further down than the box can show
            with self.subTest(choice=choice):
                path = self.filled({"size": choice})["path"]
                self.assertEqual(self.stored(path)["size"], choice)
                self.assertIn(choice, self.seen(path, "size").split())
                with fitz.open(path) as doc:
                    word = next(w for w in doc[0].get_text("words") if w[4] == choice)
                    pix = doc[0].get_pixmap(dpi=72, clip=fitz.Rect(250, word[1] + 4, 260, word[3] - 4))
                    self.assertLess(pix.pixel(2, 2)[0], 230)

    def test_fill_list_marks_choices_in_other_scripts(self):
        path = os.path.join(self.tmp, "cities.pdf")
        cities = ["\u0644\u0627\u06c1\u0648\u0631", "\u0141\u00f3d\u017a", "\u06a9\u0631\u0627\u0686\u06cc", "Paris", "\u0645\u0644\u062a\u0627\u0646"]
        with fitz.open() as doc:
            field = fitz.Widget()
            field.field_type, field.field_name, field.rect = fitz.PDF_WIDGET_TYPE_LISTBOX, "size", fitz.Rect(self.BOXES["size"])
            field.choice_values, field.text_fontsize = cities, 12
            doc.new_page().add_widget(field)
            doc.save(path)
        for city in cities:
            with self.subTest(city=city), fitz.open(self.filled({"size": city}, path)["path"]) as doc:
                pix = doc[0].get_pixmap(dpi=72, clip=(280, 261, 281, 299))
                marked = [y for y in range(pix.height) if pix.pixel(0, y)[0] < 230]
                self.assertGreater(len(marked), 8)
                area = (150, 261 + marked[0], 298, 262 + marked[-1])
                self.assertLess(min(doc[0].get_pixmap(dpi=144, clip=area, colorspace=fitz.csGRAY).samples), 80)
                field = next(doc[0].widgets())
                self.assertEqual((field.choice_values, field.field_value, field.text_fontsize), (cities, city, 12))

    def test_fill_picks_one_radio_button(self):
        form = self.radio_form()
        for choice, on, off in (("basic", 0, 1), ("pro", 1, 0)):
            with self.subTest(choice=choice):
                path = self.filled({"plan": choice}, form)["path"]
                with fitz.open(path) as doc:
                    buttons = list(doc[0].widgets())
                    states = [doc.xref_get_key(w.xref, "AS")[1] for w in buttons]
                    self.assertEqual((states[on], states[off]), (f"/{choice}", "/Off"))
                    parent = int(doc.xref_get_key(buttons[0].xref, "Parent")[1].split()[0])
                    self.assertEqual(doc.xref_get_key(parent, "V"), ("name", f"/{choice}"))
        self.assertIn("basic, pro", self.fill({"plan": "gold"}, form)["error"]["message"])

    def test_fill_buttons_with_spaces_and_checkboxes_that_share_a_name(self):
        for flags in (49152, 0):
            form = self.radio_form(("not sure", "yes"), flags)
            with self.subTest(flags=flags):
                path = self.filled({"plan": "not sure"}, form)["path"]
                with fitz.open(path) as doc:
                    self.assertLess(min(doc[0].get_pixmap(clip=(50, 227, 65, 242)).samples), 100)
                    self.assertEqual(min(doc[0].get_pixmap(clip=(50, 267, 65, 282)).samples), 255)
                self.assertEqual(self.filled({"plan": "not sure"}, path)["props"]["filled"], 1)
                self.assertIn("not sure, yes", self.fill({"plan": True}, form)["error"]["message"])

    def test_fill_ticks_a_box_that_came_without_a_drawn_tick(self):
        path = self.form()
        with fitz.open(path) as doc:
            box = next(w for w in doc[0].widgets() if w.field_name == "agree")
            doc.xref_set_key(box.xref, "AP", "null")
            doc.saveIncr()
        self.assertTrue(self.ink(self.filled({"agree": True}, path)["path"], "agree"))

    def test_fill_every_copy_of_a_repeated_field(self):
        path = os.path.join(self.tmp, "twice.pdf")
        with fitz.open() as doc:
            page = doc.new_page()
            parent, kids = doc.get_new_xref(), [doc.get_new_xref(), doc.get_new_xref()]
            for kid, y in zip(kids, (700, 600)):
                doc.update_object(kid, f"<</Type/Annot/Subtype/Widget/Rect[50 {y} 300 {y + 20}]/F 4/Parent {parent} 0 R>>")
            refs = " ".join(f"{kid} 0 R" for kid in kids)
            doc.update_object(parent, f"<</FT/Tx/T(name)/DA(/Helv 12 Tf 0 g)/Kids[{refs}]>>")
            doc.xref_set_key(page.xref, "Annots", f"[{refs}]")
            doc.xref_set_key(doc.pdf_catalog(), "AcroForm", f"<</Fields[{parent} 0 R]/DA(/Helv 12 Tf 0 g)>>")
            doc.save(path)
        for text in ("Ali", "\u0633\u0627\u0631\u0645"):
            with fitz.open(self.filled({"name": text}, path)["path"]) as doc:
                self.assertEqual([w.field_value for w in doc[0].widgets()], [text, text])
                for top in (122, 222):
                    self.assertLess(min(doc[0].get_pixmap(clip=(52, top + 2, 298, top + 18)).samples), 128)

    def test_inherited_choices_keep_label_value_and_index_together(self):
        path = os.path.join(self.tmp, "parent.pdf")
        for flags in (0, fitz.PDF_CH_FIELD_IS_COMBO, fitz.PDF_CH_FIELD_IS_COMBO | fitz.PDF_CH_FIELD_IS_EDIT):
            with fitz.open() as doc:
                page = doc.new_page()
                parent, kid = doc.get_new_xref(), doc.get_new_xref()
                doc.update_object(parent, f"<</FT/Ch/T(country)/Ff {flags}/V(PK)/I[0]/Opt[[(PK)(Pakistan)][(JP)(Japan)]]"
                                          f"/DA(/Helv 12 Tf 0 g)/Kids[{kid} 0 R]>>")
                doc.update_object(kid, f"<</Type/Annot/Subtype/Widget/Rect[50 600 300 640]/F 4/Parent {parent} 0 R>>")
                doc.xref_set_key(page.xref, "Annots", f"[{kid} 0 R]")
                doc.xref_set_key(doc.pdf_catalog(), "AcroForm", f"<</Fields[{parent} 0 R]>>")
                doc.save(path)
            cases = [("Japan", "JP", "[1]"), ("JP", "JP", "[1]"), ("", "null", "null")]
            if flags & fitz.PDF_CH_FIELD_IS_EDIT:
                cases.append(("Other", "Other", "null"))
            for answer, stored, index in cases:
                with self.subTest(flags=flags, answer=answer), fitz.open(self.filled({"country": answer}, path)["path"]) as doc:
                    page = doc[0]
                    widget = next(page.widgets())
                    owner = int(doc.xref_get_key(widget.xref, "Parent")[1].split()[0])
                    self.assertEqual(doc.xref_get_key(owner, "V")[1], stored)
                    self.assertEqual(doc.xref_get_key(owner, "I")[1], index)
                    self.assertEqual(doc.xref_get_key(widget.xref, "Opt")[0], "null")
                    if stored == "JP":
                        self.assertIn("Japan", page.get_text())

    def test_conflicting_boolean_and_numeric_answers(self):
        for data in ('{"agree": 1, "agree": true}', '{"code": false, "code": 0}', '{"size": [true], "size": [1]}'):
            with self.subTest(data=data):
                self.assertIn("more than one answer", self.fill(data)["error"]["message"])

    def test_fill_lists_with_labels_and_several_choices(self):
        path = os.path.join(self.tmp, "labels.pdf")
        with fitz.open() as doc:
            page = doc.new_page()
            for key, kind in (("country", fitz.PDF_WIDGET_TYPE_COMBOBOX), ("size", fitz.PDF_WIDGET_TYPE_LISTBOX)):
                field = fitz.Widget()
                field.field_type, field.field_name, field.rect = kind, key, fitz.Rect(self.BOXES[key])
                field.choice_values = [("PK", "Pakistan"), ("JP", "Japan"), ("PE", "Peru")]
                field.text_fontsize, field.field_value = 11, "PK"
                field.field_flags = fitz.PDF_CH_FIELD_IS_MULTI_SELECT if key == "size" else 0
                page.add_widget(field)
            doc.save(path)
        for country in ("Japan", "JP"):
            out = self.filled({"country": country, "size": ["Peru", "Pakistan"]}, path)["path"]
            self.assertEqual(self.seen(out, "country"), "Japan")
            with fitz.open(out) as doc:
                combo, several = doc[0].widgets()
                self.assertEqual(doc.xref_get_key(combo.xref, "V")[1], "JP")
                self.assertEqual(doc.xref_get_key(several.xref, "V")[1].replace(" ", ""), "[(PK)(PE)]")
                self.assertEqual(doc.xref_get_key(several.xref, "I")[1], "[0 2]")
                self.assertEqual([tuple(c) for c in several.choice_values], [("PK", "Pakistan"), ("JP", "Japan"), ("PE", "Peru")])
        self.assertIn("one choice", self.fill({"country": ["PK", "JP"]}, path)["error"]["message"])

    def test_fill_refuses_hybrid_forms_without_discarding_other_answers(self):
        path = self.form()
        with fitz.open(path) as doc:
            xml = doc.get_new_xref()
            doc.update_object(xml, "<<>>")
            doc.update_stream(xml, b"<data><other>not an AcroForm field</other></data>")
            doc.xref_set_key(doc.pdf_catalog(), "AcroForm/XFA", f"[(datasets) {xml} 0 R]")
            doc.saveIncr()
        self.assertIn("XFA", self.fill({"name": "Ali"}, path)["error"]["message"])
        with fitz.open(path) as doc:
            self.assertIn(b"not an AcroForm field", doc.xref_stream(xml))

    def test_fill_checks_every_copy_before_updating(self):
        for key, value, reason in (("Ff", "1", "read-only"), ("MaxLen", "2", "characters")):
            with self.subTest(key=key):
                path = self.form(f"{key}.pdf")
                with fitz.open(path) as doc:
                    fields = list(doc[0].widgets())
                    doc.xref_set_key(fields[1].xref, "T", "(name)")
                    doc.xref_set_key(fields[1].xref, key, value)
                    doc.saveIncr()
                self.assertIn(reason, self.fill({"name": "Jane"}, path)["error"]["message"])

    def test_fill_checks_the_field_tree_and_document_permissions(self):
        for location in ("parent", "hidden", "document", "empty"):
            with self.subTest(location=location):
                path = self.form(location + ".pdf")
                with fitz.open(path) as doc:
                    catalog = doc.pdf_catalog()
                    field, widget, signature = (doc.get_new_xref() for _ in range(3))
                    doc.update_object(signature, "<</Type/Sig/Contents<00>/ByteRange[0 1 2 3]>>")
                    doc.update_object(widget, f"<</Type/Annot/Subtype/Widget/Parent {field} 0 R/Rect[30 30 80 80]>>")
                    doc.update_object(field, "<</FT/Sig/T(approval)>>")
                    if location == "document":
                        doc.xref_set_key(catalog, "Perms", f"<</DocMDP {signature} 0 R>>")
                    else:
                        fields = doc.xref_get_key(catalog, "AcroForm/Fields")[1]
                        doc.xref_set_key(catalog, "AcroForm/Fields", fields[:-1] + f" {field} 0 R]")
                        if location != "empty":
                            doc.xref_set_key(field, "V", f"{signature} 0 R")
                        if location == "parent":
                            doc.xref_set_key(field, "Kids", f"[{widget} 0 R]")
                            page = doc[0].xref
                            refs = doc.xref_get_key(page, "Annots")[1]
                            doc.xref_set_key(page, "Annots", refs[:-1] + f" {widget} 0 R]")
                    doc.saveIncr()
                if location == "empty":
                    self.assertEqual(self.stored(self.filled({"name": "Jane"}, path)["path"])["name"], "Jane")
                else:
                    self.assertIn("signed", self.fill({"name": "Jane"}, path)["error"]["message"])

    def test_fill_skips_missing_values_and_rejects_conflicting_answers(self):
        form = {"textfield": [{"name": "name", "value": "Jane"}, {"name": "auto"}]}
        result = self.filled({"forms": [form]})
        self.assertEqual(result["props"]["filled"], 1)
        self.assertEqual(self.stored(result["path"])["name"], "Jane")
        form["textfield"].append({"name": "name", "value": "John"})
        self.assertIn("more than one", self.fill({"forms": [form]})["error"]["message"])
        self.assertIn("more than one", self.fill('{"name":"Jane","name":"John"}')["error"]["message"])

    def test_fill_shrinks_long_latin_answers_without_changing_the_field_style(self):
        text = "Long but readable name with forty letters here"
        out = self.filled({"name": text})["path"]
        self.assertEqual(self.seen(out, "name"), text)
        with fitz.open(out) as doc:
            self.assertEqual(next(doc[0].widgets()).text_fontsize, 12)
        self.assertIn("fit", self.fill({"name": "W" * 200})["error"]["message"])

    def one_field(self, box, turn=0, page_turn=0, value="", **options):
        """A form with one text field, whose text can be turned the way it is on a landscape page."""
        path = os.path.join(tempfile.mkdtemp(dir=self.tmp), "one.pdf")
        with fitz.open() as doc:
            field = fitz.Widget()
            field.field_type, field.field_name, field.field_value = fitz.PDF_WIDGET_TYPE_TEXT, "name", value
            field.rect, field.text_fontsize = fitz.Rect(box), 12
            for option, setting in options.items():
                setattr(field, option, setting)
            page = doc.new_page()
            page.add_widget(field)
            doc.xref_set_key(next(page.widgets()).xref, "MK", f"<</R {turn}>>")
            page.set_rotation(page_turn)
            doc.save(path)
        return path

    def picture(self, path, box, turn=0):
        """The inside of a box, turned back so that its text runs from left to right."""
        with fitz.open(path) as doc:
            doc[0].set_rotation(0)
            pix = doc[0].get_pixmap(dpi=144, clip=fitz.Rect(box), colorspace=fitz.csGRAY)
        return Image.frombytes("L", (pix.width, pix.height), pix.samples).rotate(-turn, expand=True)

    def test_fill_keeps_every_letter_inside_narrow_single_line_fields(self):
        box = (50, 50, 130, 72)
        for size in (12, 0):
            form = self.one_field(box, text_fontsize=size)
            for value in ("café" * 8, "Łódź" * 4, "محمد" * 5):
                with self.subTest(value=value, size=size):
                    path = self.filled({"name": value}, form)["path"]
                    with fitz.open(path) as doc:
                        page = doc[0]
                        field = next(page.widgets())
                        self.assertEqual((field.field_value, field.text_fontsize), (value, size))
                        # Arabic text may be shaped and reordered in the appearance.
                        self.assertEqual(len(page.get_text(clip=field.rect).strip()), len(value))
            for value in ("café" * 30, "محمد" * 30):
                with self.subTest(value=value, size=size):
                    self.assertIn("cannot fit", self.fill({"name": value}, form)["error"]["message"])

    def test_fill_checks_the_inner_clip_for_fallback_fonts(self):
        value = "Łódź" * 4
        for size in (12, 0):
            with self.subTest(size=size):
                small = self.one_field((50, 50, 90, 80), text_fontsize=size)
                self.assertIn("cannot fit", self.fill({"name": value}, small)["error"]["message"])
                larger = self.one_field((50, 50, 91, 80), text_fontsize=size)
                path = self.filled({"name": value}, larger)["path"]
                with fitz.open(path) as doc:
                    page = doc[0]
                    field = next(page.widgets())
                    self.assertEqual(page.get_text(clip=field.rect).strip(), value)
                    self.assertEqual(field.text_fontsize, size)

    def test_fill_draws_the_same_text_in_sideways_fields(self):
        upright, sideways = (50, 100, 250, 122), (50, 100, 72, 300)
        for text in ("\u0633\u0627\u0631\u0645 \u062e\u0627\u0646", "\u673a\u5bc6", "\u0141ukasz", "Mohammad Sarim Khan"):
            expected = self.picture(self.filled({"name": text}, self.one_field(upright))["path"], upright)
            rows = expected.point(lambda v: 255 * (v < 128)).getbbox()
            self.assertIsNotNone(rows)
            for turn, page_turn in ((90, 0), (270, 0), (180, 0), (90, 90), (0, 90)):
                with self.subTest(text=text, turn=turn, page_turn=page_turn):
                    box = sideways if turn % 180 else upright
                    out = self.filled({"name": text}, self.one_field(box, turn, page_turn))["path"]
                    drawn = self.picture(out, box, turn).point(lambda v: 255 * (v < 128)).getbbox()
                    self.assertIsNotNone(drawn, "nothing shows on the page")
                    for a, b in zip(drawn, rows):
                        self.assertLessEqual(abs(a - b), 3)

    def test_fill_marks_the_choice_in_a_sideways_list(self):
        pictures = []
        for turn, box in ((0, (50, 100, 150, 140)), (90, (50, 100, 90, 200))):
            form = self.one_field(box, turn, field_type=fitz.PDF_WIDGET_TYPE_LISTBOX, choice_values=["S", "M", "L", "XL", "XXL"])
            pictures.append(self.picture(self.filled({"name": "XXL"}, form)["path"], box, turn))
        for picture in pictures:        # the choice is marked in blue, which is a light grey here
            marked = picture.crop((120, 0, 190, picture.height)).point(lambda v: 255 * (128 < v < 230)).getbbox()
            self.assertIsNotNone(marked)
            self.assertGreater(marked[2] - marked[0], 60)
        self.assertLess(sum(a != b for a, b in zip(*(p.tobytes() for p in pictures))) / len(pictures[0].tobytes()), 0.05)

    def test_fill_shows_long_answers_whole_in_a_field_with_several_lines(self):
        for size in (12, 0):
            for turn, box in ((0, (50, 100, 250, 160)), (90, (50, 100, 110, 300))):
                form = self.one_field(box, turn, field_flags=fitz.PDF_TX_FIELD_IS_MULTILINE, text_fontsize=size)
                for text in (" ".join(f"word{n}" for n in range(45)), "one\ntwo\nthree\nfour\nfive\nsix", "W" * 25,
                             "\u0645\u062d\u0645\u062f \u0635\u0627\u0631\u0645 " * 15, "\u673a\u5bc6" * 12, "\u0141\u00f3d\u017a " * 40):
                    with self.subTest(size=size, turn=turn, text=text[:8]):
                        out = self.filled({"name": text}, form)["path"]
                        with fitz.open(out) as doc:
                            field = next(doc[0].widgets())
                            self.assertEqual((field.field_value, field.text_fontsize), (text, size))
                        image = self.picture(out, box, turn).point(lambda v: 255 * (v < 200))
                        left, top, right, bottom = image.getbbox()
                        # text that reaches the edge of the drawing area, 1 point inside the box, has been cut
                        self.assertGreater(min(left, top), 2)
                        self.assertLess(right, image.width - 2)
                        self.assertLess(bottom, image.height - 2)

    def test_fill_refuses_answers_that_cannot_be_shown_whole(self):
        several = self.one_field((50, 100, 250, 160), field_flags=fitz.PDF_TX_FIELD_IS_MULTILINE)
        for form, text in ((several, "word " * 900), (several, "W" * 200), (several, "\u0645\u062d\u0645\u062f " * 900),
                           (several, "\u673a\u5bc6" * 60), (several, "a\n" * 60), (self.one_field((50, 100, 250, 120)), "\u673a\u5bc6" * 60)):
            with self.subTest(text=text[:8]):
                self.assertIn("cannot fit", self.fill({"name": text}, form)["error"]["message"])

    def test_fill_keeps_an_answer_with_room_at_its_own_size(self):
        box = (50, 100, 250, 160)
        out = self.filled({"name": "one\ntwo\nthree"}, self.one_field(box, field_flags=fitz.PDF_TX_FIELD_IS_MULTILINE))["path"]
        with fitz.open(out) as doc:
            look = int(doc.xref_get_key(next(doc[0].widgets()).xref, "AP/N")[1].split()[0])
            self.assertIn(b" 12 Tf", doc.xref_stream(look))

    def test_fill_never_writes_a_password_into_the_file(self):
        box, secret = (50, 100, 250, 120), 1 << 13
        message = self.fill({"name": "hunter2"}, self.one_field(box, field_flags=secret))["error"]["message"]
        self.assertIn("password", message)
        self.assertNotIn("hunter2", message)
        # an exported form carries its empty password field along
        self.assertEqual(self.filled({"name": ""}, self.one_field(box, field_flags=secret))["props"]["filled"], 0)

    def totals_form(self, formulas, flags=0, stream=False):
        path = os.path.join(tempfile.mkdtemp(dir=self.tmp), "totals.pdf")
        with fitz.open() as doc:
            page = doc.new_page()
            for n, (name, value) in enumerate({"price.a": "60", "price.b": "40", "note": "", **dict.fromkeys(formulas, "100")}.items()):
                field = fitz.Widget()
                field.field_type, field.field_name, field.field_value = fitz.PDF_WIDGET_TYPE_TEXT, name, value
                field.rect, field.script_calc = fitz.Rect(50, 50 + 30 * n, 250, 70 + 30 * n), formulas.get(name)
                field.field_flags = flags if name in formulas else 0
                page.add_widget(field)
                if stream and name in formulas:
                    xref = doc.get_new_xref()
                    doc.update_object(xref, "<<>>")
                    doc.update_stream(xref, formulas[name].encode(), new=True)
                    doc.xref_set_key(list(page.widgets())[-1].xref, "AA/C", f"<</S/JavaScript/JS {xref} 0 R>>")
            doc.save(path)
        return path

    SUM = 'AFSimple_Calculate("SUM", new Array ("price.a", "price.b"));'

    def test_fill_does_not_leave_a_total_out_of_date(self):
        for formula in (self.SUM, 'AFSimple_Calculate("SUM", "price.a, price.b");', 'AFSimple_Calculate("SUM", ["price"]);',
                        '/** BVCALC **/event.value=AFMakeNumber(getField("price.a").value)-AFMakeNumber(getField("price.b").value)',
                        "addEverything();", 'event.value = this.getField("price." + "b").value;', "var f = this.getField; event.value = f('price.b').value;"):
            for stream in (False, True):
                with self.subTest(formula=formula, stream=stream):
                    form = self.totals_form({"total": formula}, stream=stream)
                    for answers in ({"price.b": 500}, {"price.b": 500, "total": "100"}):
                        self.assertIn("'total'", self.fill(answers, form)["error"]["message"])
                    stored = self.stored(self.filled({"price.b": 500, "total": 560}, form)["path"])
                    self.assertEqual((stored["price.b"], stored["total"]), ("500", "560"))

    def test_fill_leaves_totals_that_the_answers_do_not_touch(self):
        form = self.totals_form({"total": self.SUM, "other": 'event.value = this.getField("price.a").value * 2;'})
        self.assertEqual(self.stored(self.filled({"note": "hello"}, form)["path"])["total"], "100")
        self.assertEqual(self.filled({"price.b": 40, "total": 100}, form)["props"]["filled"], 2)     # nothing changes
        self.assertEqual(self.stored(self.filled({"price.b": 5, "total": 65}, form)["path"])["other"], "100")

    def test_fill_follows_totals_of_totals(self):
        form = self.totals_form({"grand": 'AFSimple_Calculate("SUM", new Array ("total"));', "total": self.SUM})
        message = self.fill({"price.b": 500, "total": 560}, form)["error"]["message"]
        self.assertIn("'grand'", message)
        self.assertNotIn("'total'", message)
        self.assertIn("'grand', 'total'", self.fill({"price.b": 500}, form)["error"]["message"])

    def test_fill_accepts_a_read_only_total_but_no_other_read_only_field(self):
        form = self.totals_form({"total": self.SUM}, flags=fitz.PDF_FIELD_IS_READ_ONLY)
        out = self.filled({"price.b": 500, "total": 560}, form)["path"]
        self.assertEqual(self.stored(out)["total"], "560")
        with fitz.open(out) as doc:
            total = [w for w in doc[0].widgets() if w.field_name == "total"][0]
            self.assertEqual(total.field_flags & fitz.PDF_FIELD_IS_READ_ONLY, fitz.PDF_FIELD_IS_READ_ONLY)
            self.assertIn("AFSimple_Calculate", total.script_calc)

    def test_fill_can_leave_totals_and_says_which(self):
        out = self.filled({"price.b": 500}, self.totals_form({"total": self.SUM}), {"totals": "leave"})
        self.assertEqual(out["props"]["totals_not_updated"], ["total"])
        self.assertEqual(self.stored(out["path"])["total"], "100")
        self.assertNotIn("totals_not_updated", self.filled({"name": "x"})["props"])

    def test_fill_accepts_an_edited_read_form_result(self):
        fields = {"forms": [{
            "textfield": [{"name": "name", "value": "Ali", "locked": False}, {"name": "locked", "value": "fixed", "locked": True}],
            "checkbox": [{"name": "agree", "value": True}], "listbox": [{"name": "size", "values": ["L"]}]}]}
        stored = self.stored(self.filled(fields)["path"])
        self.assertEqual((stored["name"], stored["size"], stored["locked"]), ("Ali", "L", "fixed"))

    def test_fill_says_what_is_wrong_instead_of_guessing(self):
        for data, words in (({"nmae": "x"}, ("nmae", "name")), ({"country": "Mars"}, ("Mars", "Pakistan, Japan, Peru")),
                            ({"size": "XS"}, ("XS", "S, M")), ({"locked": "new"}, ("locked", "read-only")),
                            ({"code": "ABCDE"}, ("code", "4")), ({"agree": "maybe"}, ("agree", "true or false")),
                            ({"name": ["a"]}, ("name", "text")), ({}, ("no values",)), ("[1]", ("field names",)),
                            ("{", ("JSON",))):
            with self.subTest(data=data):
                message = self.fill(data)["error"]["message"]
                for word in words:
                    self.assertIn(word, message)
        self.assertIn("no form fields", self.fill({"name": "x"}, form=PDF)["error"]["message"])

    def test_fill_does_not_break_a_signed_pdf(self):
        path = self.form("signed.pdf")
        with fitz.open(path) as doc:
            xref = doc.get_new_xref()
            doc.update_object(xref, "<</Type/Annot/Subtype/Widget/FT/Sig/T(sign)/F 4/Rect[50 50 90 90]"
                                    "/V<</Type/Sig/Filter/Adobe.PPKLite/SubFilter/adbe.pkcs7.detached/Contents<00>/ByteRange[0 1 2 3]>>>>")
            kind, annots = doc.xref_get_key(doc[0].xref, "Annots")
            doc.xref_set_key(doc[0].xref, "Annots", annots[:-1] + f" {xref} 0 R]")
            doc.saveIncr()
        self.assertIn("signed", self.fill({"name": "x"}, form=path)["error"]["message"])


if __name__ == "__main__":
    unittest.main()
