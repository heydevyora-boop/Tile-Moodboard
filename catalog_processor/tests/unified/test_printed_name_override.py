"""A picture the catalogue itself labels with a product name must not be thrown away by the image classifier.

Seen on the real Morson Picket Luxotic+ run: two panels of page 10 were refused as "INSTALLATION" although the catalogue prints a
product name right under each of them, so those products reached neither Drive nor the sheet. The Unified Metadata Engine now
answers one question for the extractor -- "does the catalogue print a product name at this picture's place?" -- and only a picture
with no printed name is still refused. The engine never overrules anything else the extractor decides.
"""
import os
import tempfile
import types
import unittest
from unittest import mock

from app.unified_join import ExtractedImage
from app.unified_tile_stream import TileStreamer

PDF = "D:/x/Morson Picket Series Luxotic+ 600X1200 Catalogue.pdf"
PANEL = [57.0, 150.0, 542.0, 392.0]
PROFILE = {"catalog_id": "morson_picket_luxotic_600x1200", "catalogue_name": "Morson Picket"}


def record(name, status="verified", bbox=None, page=10):
    return {"record_id": "r1", "page": page, "product_name": name, "status": status, "bbox": bbox or PANEL,
            "record_type": "tile"}


class Hook:
    ExtractedImage = ExtractedImage
    ENV_ALLOW_FULL = "UNIFIED_METADATA_ALLOW_FULL"
    _TRUE = ("true", "1", "yes")

    def select_profile(self, pdf):
        return PROFILE


class PrintedNameLookup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.image = os.path.join(self.tmp, "p010_i0001.jpeg")
        with open(self.image, "wb") as f:
            f.write(b"not a real picture")
        self.recs = [record("Picket Indigo")]
        self.s = TileStreamer(Hook(), collector=None, env={"UNIFIED_METADATA_ALLOW_FULL": "true"}, dry=True, stage_kwargs={},
                              run_dir=self.tmp, existing_skus={}, name_runner=lambda *a, **k: {"records": []})
        self.s.begin(PDF)
        self.s.pages[10] = self.recs                     # the names of that page, already read

    def ask(self, placed_at=PANEL, page=10, path=None):
        def place(pdf, images, folder):
            if placed_at is not None:
                images[0].bboxes = [tuple(placed_at)]
        with mock.patch("app.unified_bbox_recovery.recover_missing_bboxes", side_effect=place):
            return self.s.printed_product_at(page, self.image if path is None else path)

    def test_the_printed_name_at_the_picture_s_place_is_returned(self):
        self.assertEqual(self.ask(), "Picket Indigo")

    def test_a_picture_somewhere_else_on_the_page_gets_no_name(self):
        self.assertIsNone(self.ask(placed_at=[700.0, 600.0, 900.0, 700.0]))

    def test_a_picture_whose_place_could_not_be_found_gets_no_name(self):
        self.assertIsNone(self.ask(placed_at=None))

    def test_a_name_the_engine_could_not_verify_is_never_used(self):
        self.recs[:] = [record("Picket Indigo", status="needs_review")]
        self.assertIsNone(self.ask())
        self.recs[:] = [record(None)]
        self.assertIsNone(self.ask())

    def test_no_profile_no_answer(self):
        s = TileStreamer(types.SimpleNamespace(ExtractedImage=ExtractedImage, ENV_ALLOW_FULL="X", _TRUE=("true",),
                                               select_profile=lambda p: None),
                         None, {}, True, {}, self.tmp, {}, name_runner=lambda *a, **k: {"records": []})
        s.begin(PDF)
        self.assertIsNone(s.printed_product_at(10, self.image))

    def test_a_missing_file_or_a_failure_never_raises_into_the_extractor(self):
        self.assertIsNone(self.ask(path=os.path.join(self.tmp, "gone.jpeg")))
        with mock.patch("app.unified_bbox_recovery.recover_missing_bboxes", side_effect=RuntimeError("boom")):
            self.assertIsNone(self.s.printed_product_at(10, self.image))
        self.assertIsNone(self.s.printed_product_at("not a page", self.image))

    def test_it_reads_the_page_s_names_itself_when_they_are_not_cached(self):
        calls = []

        def runner(pdf, profile, out, pages=None, use_gemini=False, allow_full=False, **kw):
            calls.append(list(pages or []))
            return {"records": [types.SimpleNamespace(to_dict=lambda: record("Picket Malt", page=11, bbox=PANEL))]}
        self.s.name_runner = runner
        with mock.patch("app.unified_bbox_recovery.recover_missing_bboxes",
                        side_effect=lambda pdf, images, folder: setattr(images[0], "bboxes", [tuple(PANEL)])):
            self.assertEqual(self.s.printed_product_at(11, self.image), "Picket Malt")
        self.assertEqual(calls, [[11]])


class ExtractorSideOfTheQuestion(unittest.TestCase):
    """app.catalog_pipeline.printed_product_at: the extractor's end of the same question."""

    def setUp(self):
        from tests.unified.fakes_google import forget_new_google_modules
        forget_new_google_modules(self)
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-not-a-key"}):
            try:
                import app.catalog_pipeline as cp
            except Exception as exc:  # pragma: no cover - cv2 / google not installed in this venv
                self.skipTest(f"catalog_pipeline not importable here: {type(exc).__name__}")
        self.cp = cp
        self.addCleanup(setattr, cp, "UNIFIED_PRINTED_PRODUCT_AT", cp.UNIFIED_PRINTED_PRODUCT_AT)

    def test_nothing_is_asked_when_the_metadata_engine_is_not_running(self):
        self.cp.UNIFIED_PRINTED_PRODUCT_AT = None
        self.assertIsNone(self.cp.printed_product_at({"page": 10, "path": "/tmp/x.jpeg"}))

    def test_the_page_and_the_file_are_passed_on(self):
        seen = {}
        self.cp.UNIFIED_PRINTED_PRODUCT_AT = lambda page, path: seen.update(page=page, path=path) or "Picket Indigo"
        self.assertEqual(self.cp.printed_product_at({"page": 10, "path": "/tmp/x.jpeg"}), "Picket Indigo")
        self.assertEqual(seen, {"page": 10, "path": "/tmp/x.jpeg"})

    def test_a_failing_lookup_leaves_the_extractor_alone(self):
        def boom(page, path):
            raise RuntimeError("names not readable")
        self.cp.UNIFIED_PRINTED_PRODUCT_AT = boom
        self.assertIsNone(self.cp.printed_product_at({"page": 10, "path": "/tmp/x.jpeg"}))


class Wiring(unittest.TestCase):
    def module(self):
        return types.SimpleNamespace(_append_sheet_record=lambda record, *a, **k: "written",
                                     UNIFIED_PRINTED_PRODUCT_AT=None)

    def test_the_lookup_is_connected_for_the_run_and_disconnected_after_it(self):
        from app.unified_orchestrator import cli_product_listener
        mod, streamer = self.module(), types.SimpleNamespace(printed_product_at=lambda page, path: "Picket Indigo",
                                                             sources_seen=set(), multi=set())
        with cli_product_listener(mod, streamer, collector=None):
            self.assertEqual(mod.UNIFIED_PRINTED_PRODUCT_AT(10, "x"), "Picket Indigo")
        self.assertIsNone(mod.UNIFIED_PRINTED_PRODUCT_AT)

    def test_an_extractor_that_does_not_ask_is_not_given_the_lookup(self):
        from app.unified_orchestrator import cli_product_listener
        mod = types.SimpleNamespace(_append_sheet_record=lambda record, *a, **k: None)
        with cli_product_listener(mod, types.SimpleNamespace(printed_product_at=lambda p, q: "x"), collector=None):
            self.assertFalse(hasattr(mod, "UNIFIED_PRINTED_PRODUCT_AT"))


if __name__ == "__main__":
    unittest.main()
