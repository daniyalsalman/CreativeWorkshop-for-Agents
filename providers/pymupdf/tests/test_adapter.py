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


if __name__ == "__main__":
    unittest.main()
