"""Morson Picket Series Luxotic+ 600x1200: an image-only PDF (no text layer).

Seen on a real run: the legacy extractor uploaded images but the sheet got no rows ('no catalogue profile' ->
'missing mandatory Product Name'), and most products were thrown away as DUPLICATE_PRODUCT because Gemini named every colour with the
series title and used the size '600X1200' as the product code.

1. a profile finds the catalogue by its file name (a PDF without text cannot be recognised by its text);
2. the ``caption_panels`` resolver reads each panel's caption by OCR: ten products, nothing guessed;
3. the legacy identity check no longer treats a size as a product code or a series title as a product name."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from tests.unified.fakes_google import forget_new_google_modules

try:
    import pymupdf
    from PIL import Image, ImageDraw, ImageFont
    HAVE_PDF = True
except ImportError:                                           # pragma: no cover
    HAVE_PDF = False

HAVE_OCR = shutil.which("tesseract") is not None

FILE = "Morson Picket Series Luxotic+ 600X1200 Catalogue.pdf"
TITLE = "Morson Picket Series Luxotic+ 600X1200 Catalogue"
PAGES = [("SHOLD NATURAL", ("Picket Cora", "Picket Green")), ("MARBLE MASTERPIECE", ("Picket Crema", "Picket White"))]
W, H = 1190.55, 841.89


def text_image(text, size_px):
    """Printed text as a raster (the real PDF carries its text as outlines / pictures)."""
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", size_px)
    except OSError:
        font = ImageFont.load_default(size=size_px)
    box = font.getbbox(text)
    img = Image.new("RGB", (box[2] + 16, box[3] + 16), "white")
    ImageDraw.Draw(img).text((8, 4), text, fill=(40, 40, 40), font=font)
    return img


def put(page, img, x, y, scale):
    import io
    buf = io.BytesIO(); img.save(buf, "PNG")
    page.insert_image(pymupdf.Rect(x, y, x + img.width * scale, y + img.height * scale), stream=buf.getvalue())


def colour(rgb, size=(1346, 673), noise=0):
    img = Image.new("RGB", size, rgb)
    d = ImageDraw.Draw(img)
    for i in range(0, size[0], 90):                          # tile joints so the pictures are not blank
        d.line([(i, 0), (i, size[1])], fill=(255, 255, 255), width=3)
    return img


def build_pdf(path):
    doc = pymupdf.open()
    # p1 cover, p2 introduction with the printed size, p3 scene
    doc.new_page(width=W, height=H)
    p2 = doc.new_page(width=W, height=H)
    put(p2, text_image("600x 1200mm", 60), 70, 745, 0.5)
    sc = doc.new_page(width=W, height=H)
    put(sc, colour((235, 225, 210)), 57, 156, 0.36)           # a hidden panel under the scene picture: never a named product
    put(sc, colour((120, 90, 70), (3304, 1923)), 1, 150, 0.36)
    for n, (series, names) in enumerate(PAGES):
        p = doc.new_page(width=W, height=H)
        put(p, text_image(series, 70), 57, 50, 0.4)
        put(p, text_image("Digital Plus | Thickness 9mm", 48), 57, 86, 0.3)
        put(p, text_image("Morson / Luxotic+", 48), 57, 764, 0.3)
        for side, (x0, name) in enumerate(((57, names[0]), (649, names[1]))):
            put(p, colour((190 - 60 * n, 60 + 80 * side, 50 + 40 * n)), x0, 150, 0.36)
            put(p, text_image(name, 62), x0, 405, 0.36)
            for r in range(2):
                for c in range(2):
                    put(p, colour((190 - 60 * n, 60 + 80 * side, 50 + 40 * n), (658, 329)), x0 + c * 248, 447 + r * 127, 0.36)
    doc.save(path)
    doc.close()


@unittest.skipUnless(HAVE_PDF and HAVE_OCR, "needs pymupdf, Pillow and the tesseract binary")
class CaptionPanelsRealLayout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # these tests must NEVER reach Gemini (the environment may inject a real credential into any request)
        cls._no_gemini = mock.patch("app.product_name_gemini_fallback._default_client_factory",
                                    side_effect=AssertionError("a real Gemini client must not be built in a test"))
        cls._no_gemini.start()
        cls.tmp = tempfile.mkdtemp()
        cls.pdf = os.path.join(cls.tmp, FILE)
        build_pdf(cls.pdf)
        from app.product_name_backfill import run_catalog
        from app.product_name_classifier import load_profile
        cls.res = run_catalog(cls.pdf, load_profile("morson_picket_luxotic"), os.path.join(cls.tmp, "out"), allow_full=True)
        cls.recs = cls.res["records"]

    @classmethod
    def tearDownClass(cls):
        cls._no_gemini.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_every_printed_product_gets_one_record_with_its_own_printed_name(self):
        self.assertEqual([r.product_name for r in self.recs], ["Picket Cora", "Picket Green", "Picket Crema", "Picket White"])
        self.assertEqual([r.page for r in self.recs], [4, 4, 5, 5])
        self.assertTrue(all(r.status == "verified" and r.method == "OCR" for r in self.recs))

    def test_series_thickness_size_and_collection_are_read_from_the_page(self):
        by_page = {r.page: r for r in self.recs}
        self.assertEqual(by_page[4].series_name, "SHOLD NATURAL")
        self.assertEqual(by_page[5].series_name, "MARBLE MASTERPIECE")
        for r in self.recs:
            self.assertEqual(r.thickness, "9mm")
            self.assertEqual(r.size, "600x1200mm")
            self.assertEqual(r.collection, "Luxotic+")
            self.assertEqual(r.collection_source_page, 4)           # the first product page that printed it
            self.assertEqual(r.brand, "Morson")
            self.assertIsNone(r.finish)                             # 'Digital Plus' is a print technology, not a finish

    def test_the_small_sample_pictures_and_the_scene_page_get_no_record(self):
        self.assertEqual(len(self.recs), 4)                         # 2 big panels per product page, nothing for the 4 small ones
        types = {p["page"]: p["type"] for p in self.res["pages"]}
        self.assertEqual(types[3], "other")                         # scene page with a hidden panel: not named
        self.assertEqual(types[4], "panels")

    def test_records_sit_on_the_big_panels_so_the_extracted_image_joins_to_them(self):
        from app.unified_join import iou
        for r in self.recs:
            big = [57.0, 150.0, 542.0, 392.0] if r.product_name in ("Picket Cora", "Picket Crema") else [649.0, 150.0, 1134.0, 392.0]
            self.assertGreater(iou(r.bbox, big), 0.9)

    def test_unreadable_values_stay_empty_and_are_flagged_never_invented(self):
        from app.product_name_backfill import run_catalog
        from app.product_name_classifier import load_profile
        prof = load_profile("morson_picket_luxotic")
        prof["series_title"] = {"region": [0.9, 0.9, 0.95, 0.95]}              # a blank corner
        prof["size_page"] = {"page": 3, "region": [0.9, 0.9, 0.95, 0.95]}
        res = run_catalog(self.pdf, prof, os.path.join(self.tmp, "out2"), allow_full=True)
        r = res["records"][0]
        self.assertIsNone(r.series_name, (r.raw_text, r.flags, r.page))
        self.assertIn("series_no_text_in_region:name", r.flags)                 # a blank region is not read and not sent to Gemini
        self.assertEqual(r.size, "600x1200mm")                                  # fallback: the size written in the file name
        self.assertIn("size_from_catalogue_title", r.flags)

    def test_the_captions_are_read_by_ocr_alone_when_tesseract_is_installed(self):
        """With Gemini answering nothing at all, every caption is still read: tesseract does the work and Gemini is not needed."""
        from app.product_name_backfill import run_catalog
        from app.product_name_classifier import load_profile
        from app.product_name_schema import METHOD_OCR
        with mock.patch("app.product_name_gemini_fallback.read_label", side_effect=lambda img, kind, **kw: _illegible()):
            res = run_catalog(self.pdf, load_profile("morson_picket_luxotic"), os.path.join(self.tmp, "out4"), allow_full=True)
        self.assertEqual([r.product_name for r in res["records"]],
                         ["Picket Cora", "Picket Green", "Picket Crema", "Picket White"])
        for r in res["records"]:
            self.assertEqual(r.method, METHOD_OCR)
            self.assertNotIn("read_by_gemini_fallback:name", r.flags)


def _illegible():
    from app.product_name_gemini_fallback import GeminiResult
    return GeminiResult(available=True, text=None, legible=False, confidence=0.0)


@unittest.skipUnless(HAVE_PDF and HAVE_OCR, "needs pymupdf, Pillow and the tesseract binary")
class WithoutTesseract(unittest.TestCase):
    """The user's Windows machine had no tesseract: every caption came back empty, so the sheet got no row at all.

    Without tesseract the same printed strip is read from two renderings of the page by the Gemini label reader, and only an exact
    agreement may stand as the printed name. (The stub here reads the crop the same way Gemini would be asked to: from the picture
    of the page, through this machine's own OCR.)"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.pdf = os.path.join(cls.tmp, FILE)
        build_pdf(cls.pdf)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_names(self, reader, out):
        from app.product_name_backfill import run_catalog
        from app.product_name_classifier import load_profile
        with mock.patch("app.product_name_caption_panels.tesseract_available", return_value=False), \
             mock.patch("app.product_name_gemini_fallback.read_label", side_effect=reader):
            return run_catalog(self.pdf, load_profile("morson_picket_luxotic"), os.path.join(self.tmp, out), allow_full=True)

    @staticmethod
    def _read(img, kind, **kw):
        from app.product_name_gemini_fallback import GeminiResult
        from app.product_name_ocr import read_text
        text = read_text(img, psm=7).text or None
        return GeminiResult(available=True, text=text, legible=bool(text), confidence=0.6)

    def test_both_renderings_agree_so_the_printed_name_is_used(self):
        res = self.run_names(self._read, "g1")
        from app.product_name_schema import METHOD_GEMINI, STATUS_VERIFIED
        self.assertEqual([r.product_name for r in res["records"]],
                         ["Picket Cora", "Picket Green", "Picket Crema", "Picket White"])
        for r in res["records"]:
            self.assertEqual((r.status, r.method), (STATUS_VERIFIED, METHOD_GEMINI))
            self.assertIn("read_from_page_image:name", r.flags)
            self.assertIn("tesseract_not_installed", r.flags)                    # the run says why it had to read the picture
            self.assertIn("two renderings agree", r.evidence)

    def test_two_readings_that_differ_never_become_a_product_name(self):
        seen = {"n": 0}

        def flaky(img, kind, **kw):
            res = self._read(img, kind, **kw)
            seen["n"] += 1
            if kind == "name" and seen["n"] % 2 == 0 and res.text:
                res.text = res.text + "x"                                        # the second look reads something else
            return res
        res = self.run_names(flaky, "g2")
        r = res["records"][0]
        self.assertIn("gemini_reads_disagree:name", r.flags)
        self.assertNotEqual(r.status, "verified")
        # what reaches the sheet: the name is NOT assigned, it is kept as a candidate for a person to settle
        from app.unified_join import ExtractedImage, join
        img = ExtractedImage(original_page=r.page, image_index=1, file="p4.jpg", sha256="a" * 8, width=1346, height=673,
                             bboxes=[tuple(r.bbox)])
        prods, _ = join([img], [r.to_dict()], catalog_id="c", pdf_name=FILE, catalogue_name="n", catalogue_source="usb")
        self.assertIsNone(prods[0].product_name)
        self.assertEqual(prods[0].verification_status, "needs_review")
        self.assertTrue(prods[0].candidate_names)

    def test_a_reader_that_answers_with_the_value_alone_is_understood(self):
        """The label reader is asked for the value, so it answers '9mm' and 'Luxotic+' where the page prints
        'Digital Plus | Thickness 9mm' and 'Morson / Luxotic+'. Both forms must be understood, or Thickness and Collection
        stay empty -- and Collection is a mandatory SKU segment, so the Product Code would be withheld too."""
        from app.product_name_gemini_fallback import GeminiResult
        from app.product_name_ocr import read_text

        def clean(img, kind, **kw):
            raw = read_text(img, psm=7).text or ""
            if kind == "thickness":
                text = "9mm"
            elif raw.lower().startswith("morson"):
                text = raw.split(None, 1)[1].lstrip("/|- ") if " " in raw else raw
            else:
                text = raw
            return GeminiResult(available=True, text=text or None, legible=bool(text), confidence=0.6)
        res = self.run_names(clean, "g4")
        self.assertEqual([r.product_name for r in res["records"]],
                         ["Picket Cora", "Picket Green", "Picket Crema", "Picket White"])
        for r in res["records"]:
            self.assertEqual(r.thickness, "9mm")
            self.assertEqual(r.collection, "Luxotic+")
            self.assertEqual(r.collection_source_page, 4)
            self.assertIsNone(r.finish)                      # this catalogue prints no finish: never assumed

    def test_a_footer_that_says_only_the_brand_is_not_a_collection(self):
        from app.product_name_gemini_fallback import GeminiResult
        from app.product_name_ocr import read_text

        def brand_only(img, kind, **kw):
            raw = read_text(img, psm=7).text or ""
            text = "Morson" if raw.lower().startswith("morson") else raw
            return GeminiResult(available=True, text=text or None, legible=bool(text), confidence=0.6)
        res = self.run_names(brand_only, "g5")
        self.assertIsNone(res["records"][0].collection)      # nothing is invented from the brand alone

    def test_a_thickness_that_cannot_be_read_stays_empty(self):
        from app.product_name_gemini_fallback import GeminiResult
        from app.product_name_ocr import read_text

        def no_thickness(img, kind, **kw):
            if kind == "thickness":
                return GeminiResult(available=True, text="Digital Plus", legible=True, confidence=0.6)
            raw = read_text(img, psm=7).text or ""
            return GeminiResult(available=True, text=raw or None, legible=bool(raw), confidence=0.6)
        res = self.run_names(no_thickness, "g6")
        self.assertIsNone(res["records"][0].thickness)       # a line with no mm value is not a thickness

    def test_no_gemini_at_all_leaves_the_name_empty_and_says_so(self):
        from app.product_name_gemini_fallback import GeminiResult
        res = self.run_names(lambda img, kind, **kw: GeminiResult(available=False, error="gemini_not_configured_or_disabled"), "g3")
        self.assertEqual([r.product_name for r in res["records"]], [None] * 4)
        self.assertIn("gemini_unavailable:name", res["records"][0].flags)
        self.assertIn("tesseract_not_installed", res["records"][0].flags)


class GeminiDoubleRead(unittest.TestCase):
    def results(self, *texts):
        from app.product_name_gemini_fallback import GeminiResult, read_label_many
        it = iter(texts)
        with mock.patch("app.product_name_gemini_fallback.read_label",
                        side_effect=lambda img, kind, **kw: _mk(next(it))):
            return read_label_many([object()] * len(texts), "name")

    def test_an_exact_agreement_is_the_only_way_to_stand_as_printed_text(self):
        r = self.results("Picket Cora", "Picket Cora")
        self.assertEqual((r.text, r.agreed, r.reads), ("Picket Cora", True, 2))
        self.assertGreaterEqual(r.confidence, 0.9)

    def test_spacing_and_case_differences_still_count_as_the_same_text(self):
        self.assertTrue(self.results("PICKET CORA", "Picket  Cora").agreed)

    def test_two_different_readings_do_not_agree(self):
        r = self.results("Picket Cora", "Picket Coral")
        self.assertEqual((r.agreed, r.text, r.confidence), (False, "Picket Cora", 0.6))

    def test_one_unreadable_reading_blocks_the_agreement(self):
        r = self.results("Picket Cora", None)
        self.assertFalse(r.agreed)
        self.assertFalse(r.legible)

    def test_a_single_reading_never_agrees_with_itself(self):
        self.assertFalse(self.results("Picket Cora").agreed)


def _mk(text):
    from app.product_name_gemini_fallback import GeminiResult
    return GeminiResult(available=True, text=text, legible=bool(text), confidence=0.6 if text else 0.0)


class ProfileSelection(unittest.TestCase):
    def test_the_file_name_selects_the_profile_even_without_any_text(self):
        from app.unified_profile_match import match_profile
        res = match_profile(os.path.join("D:/x", FILE))                         # not a readable PDF here: file name decides
        self.assertEqual(res["profile"]["catalog_id"], "morson_picket_luxotic_600x1200")
        self.assertEqual(res["profile"]["resolver"], "caption_panels")

    def test_other_morson_and_seron_catalogues_are_not_taken_over(self):
        from app.unified_profile_match import match_profile
        for name in ("Morson_Earthen_RED_MARK_TEST.pdf", "Seron 80x160cm Carving.pdf", "EUROPEAN_CATALOGUE_2025.pdf"):
            p = match_profile(os.path.join("D:/x", name))["profile"]
            self.assertNotEqual((p or {}).get("catalog_id"), "morson_picket_luxotic_600x1200", name)

    def test_profile_has_the_fields_every_profile_has(self):
        from app.product_name_classifier import load_profile
        p = load_profile("morson_picket_luxotic")
        self.assertEqual(p["brand"], "Morson")
        self.assertEqual(p["collection_rule"]["mode"], "none")                  # never a static collection
        self.assertTrue(p["catalogue_name"])


class LegacyIdentityCheck(unittest.TestCase):
    """The legacy duplicate-PRODUCT check (before cropping) must not merge different colours of one series."""

    def setUp(self):
        forget_new_google_modules(self)          # importing the pipeline loads Google modules: undo for the 'no Google' tests
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-not-a-key"}):
            try:
                import app.catalog_pipeline as cp
            except Exception as exc:                              # pragma: no cover -- google / cv2 not installed here
                self.skipTest(f"catalog_pipeline not importable here: {type(exc).__name__}")
        self.cp = cp

    def register(self, reg, brand, name, code, dims, pid, cat):
        for _t, key in self.cp.build_identity_keys(brand, name, code, dims, cat):
            reg[key] = {"product_id": pid, "dimensions": dims}

    def test_a_size_is_not_a_product_code(self):
        for size in ("600X1200", "600x1200mm", "60 x 120 cm", "800*1600"):
            self.assertTrue(self.cp.is_size_only_code(size), size)
        for code in ("ABC-123", "SE-ORA-UN-1200X1800", "1200X1800 GLOSSY", None, ""):
            self.assertFalse(self.cp.is_size_only_code(code), code)

    def test_a_name_made_only_of_the_series_title_is_not_a_product_name(self):
        for name in ("Morson Picket Series", "Picket Series Luxotic", "Luxotic", "luxotic+"):
            self.assertTrue(self.cp.is_catalogue_title_name(name, TITLE), name)
        for name in ("Picket Cora", "Picket Green", "Statuario Scala", "", None):
            self.assertFalse(self.cp.is_catalogue_title_name(name, TITLE), name)
        self.assertFalse(self.cp.is_catalogue_title_name("Luxotic", None))       # no context: unchanged behaviour

    def test_the_log_of_the_real_run_no_longer_merges_the_colours(self):
        reg = {}
        # first colour of a page registered as Gemini named it
        self.register(reg, "Luxotic", "Morson Picket Series", "600X1200", "600x1200", "P-A", TITLE)
        self.assertEqual(reg, {})                                                # nothing generic is registered as an identity
        for name, code in (("Morson Picket Series", "600X1200"), ("Picket Series Luxotic", None), ("Luxotic", None)):
            m = self.cp.find_existing_product("Luxotic", name, code, reg, "600x1200", TITLE)
            self.assertFalse(m["exists"], (name, code))
            self.assertFalse(m["ambiguous"])

    def test_genuine_duplicates_are_still_caught(self):
        reg = {}
        self.register(reg, "Seron", "Craft Iris Grey", "SE-123", "800x1600", "P-B", "Seron Carving 80x160")
        by = lambda n, c: self.cp.find_existing_product("Seron", n, c, reg, "800x1600", "Seron Carving 80x160")["matched_by"]   # noqa: E731
        self.assertEqual(by("Craft Iris Grey", "SE-123"), "PRODUCT_CODE")
        self.assertEqual(by("Craft Iris Grey", None), "BRAND_NAME")
        self.assertEqual(by("Other", "SE-123"), "PRODUCT_CODE")
        self.assertIsNone(by("Other", None))

    def test_without_catalogue_text_the_old_behaviour_is_unchanged_for_names(self):
        keys = self.cp.build_identity_keys("Seron", "Craft Iris Grey", "SE-123", "800x1600")
        self.assertEqual([t for t, _ in keys], ["CODE", "NAME", "NAME_DIMS"])


if __name__ == "__main__":
    unittest.main()
