"""A catalogue with no profile must still reach UNIFIED_PRODUCT_MASTER.

The engine reads a catalogue's printed text only where a profile describes it. Every other catalogue (ADICON, BR Ceramics,
...) used to upload its images to Drive and publish NO row at all: each one was held back for a missing Product Name, although
the extractor had just read that name off the same page. These tests fix the behaviour the owner asked for: the row is
published with the extractor's own reading, marked as the extractor's (method 'extractor', needs_review), while a name the
engine itself read always wins and nothing is ever invented.
"""
import os
import tempfile
import unittest
from unittest import mock

from app import unified_extractor_names as EN
from app import unified_orchestrator as ORCH
from app import unified_product_master as M
from app import unified_usb_hook as H
from app.unified_record import UnifiedProduct
from tests.unified.test_cross_entry_points import DRY, FakeCli, LIVE, NoNet, PDF, fake_recover, name_rec, new_service, quiet, upm


def product(**kw):
    base = dict(unified_id="u1", catalogue_name="800x2400mm Brillo Collection", catalogue_source="pdf_file_name",
                pdf_name="800x2400mm Brillo Collection.pdf", original_page=19, image_index=1, image_file="p019_i001.jpeg",
                image_sha256="a" * 64, image_width=800, image_height=2400, record_type="image_without_metadata")
    base.update(kw)
    return UnifiedProduct(**base)


def reading(**kw):
    base = {"page": 19, "image_index": 1, "product_name": "Volakas Grigio", "brand": "ArchRock",
            "dimensions": "800x2400mm", "confidence": 0.95}
    base.update(kw)
    return base


class Guards(unittest.TestCase):
    def test_a_printed_product_name_is_usable(self):
        for name in ("Volakas Grigio", "PIANO BLACK", "Marquina Black", "Picket Cora", "Statuario Gold"):
            self.assertEqual(EN.usable_name(name), name)

    def test_what_names_no_product_is_refused(self):
        cat, brand = "800x2400mm Brillo Collection", "Adicon"
        for bad in ("", "   ", None, "UNKNOWN", "unknown", "None", "N/A", "-", "800x2400mm", "800 X 2400 MM",
                    "Adicon", "ADICON", "Brillo Collection", "Collection", "1200"):
            self.assertIsNone(EN.usable_name(bad, catalogue_text=cat, brand=brand), bad)

    def test_the_first_printed_size_is_taken_whole(self):
        self.assertEqual(EN.first_size("800x3200mm, 800x3000mm, 800x2400mm"), "800x3200mm")
        self.assertEqual(EN.first_size("600 x 1200 mm"), "600x1200mm")
        self.assertIsNone(EN.first_size(""))
        self.assertIsNone(EN.first_size("one size"))


class Filling(unittest.TestCase):
    def test_a_record_the_engine_could_not_name_is_filled_and_marked(self):
        p = product()
        rep = EN.apply_extractor_names([p], {(19, 1): reading()})
        self.assertEqual(rep["filled"], 1)
        self.assertEqual(p.product_name, "Volakas Grigio")
        self.assertEqual(p.method, "extractor")
        self.assertEqual(p.verification_status, "needs_review")
        self.assertEqual(p.record_type, "tile")
        self.assertEqual(p.size, "800x2400mm")
        self.assertIn("name_read_by_image_extractor", p.flags)

    def test_a_name_the_engine_read_is_never_replaced(self):
        p = product(product_name="Picket Cora", method="OCR", verification_status="verified", record_type="tile",
                    size="600x1200mm")
        rep = EN.apply_extractor_names([p], {(19, 1): reading()})
        self.assertEqual(rep["filled"], 0)
        self.assertEqual((p.product_name, p.method, p.verification_status, p.size),
                         ("Picket Cora", "OCR", "verified", "600x1200mm"))
        self.assertNotIn("name_read_by_image_extractor", p.flags)

    def test_a_reading_that_names_no_product_leaves_the_record_empty(self):
        for bad in ("UNKNOWN", "", "800x2400mm"):
            p = product()
            rep = EN.apply_extractor_names([p], {(19, 1): reading(product_name=bad)})
            self.assertEqual((rep["filled"], p.product_name), (0, None), bad)

    def test_a_reading_for_another_picture_is_not_borrowed(self):
        p = product()
        EN.apply_extractor_names([p], {(19, 5): reading(image_index=5)})
        self.assertIsNone(p.product_name)

    def test_the_switch_turns_the_whole_thing_off(self):
        p = product()
        EN.apply_extractor_names([p], {(19, 1): reading()}, enabled=False)
        self.assertIsNone(p.product_name)

    def test_a_filled_record_makes_a_valid_sheet_row(self):
        p = product()
        EN.apply_extractor_names([p], {(19, 1): reading()})
        row = M.build_row(p, product_id="PROD-1")
        self.assertEqual(M.validate_row(row), [])
        sheet = M.project_row(row)
        self.assertEqual(sheet[M.UPM_COLUMNS.index("Product Name")], "Volakas Grigio")
        self.assertEqual(sheet[M.UPM_COLUMNS.index("Verification Status")], "needs_review")
        self.assertEqual(sheet[M.UPM_COLUMNS.index("Method")], "extractor")
        self.assertIn("name_read_by_image_extractor", sheet[M.UPM_COLUMNS.index("Flags")])
        self.assertEqual(M.build_row(p, product_id="PROD-1")[M.FULL_IDX["Metadata Source"]], "image_extractor")

    def test_a_filled_name_earns_no_sku_without_the_other_mandatory_fields(self):
        from app.unified_sku_wiring import apply_skus_to_products
        p = product()
        EN.apply_extractor_names([p], {(19, 1): reading()})
        apply_skus_to_products([p])
        self.assertIsNone(p.product_code)                       # collection and finish are not printed: nothing invented
        self.assertEqual(p.sku_status, "missing_fields")


class Switch(unittest.TestCase):
    def test_on_by_default_and_off_when_asked(self):
        self.assertTrue(H.extractor_names_allowed({}))
        for off in ("false", "FALSE", "0", "no", "off"):
            self.assertFalse(H.extractor_names_allowed({"UNIFIED_EXTRACTOR_NAMES": off}), off)
        self.assertTrue(H.extractor_names_allowed({"UNIFIED_EXTRACTOR_NAMES": "true"}))


#: the extractor runs as usual but its page analysis names nothing ("Product 1: UNKNOWN", as it answers on many catalogues)
def nothing_read():
    return mock.patch("tests.unified.test_cross_entry_points.GUESS", ("UNKNOWN", "", ""))


class WholeRun(NoNet):
    """The command-line route (run_catalog / run_all_catalogs) on a catalogue NO profile describes."""

    def run_cli(self, env=None, n=3, no_profile=True):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        root = d.name
        pdf_path = os.path.join(root, PDF); open(pdf_path, "wb").close()
        svc = new_service()
        fake = FakeCli(os.path.join(root, "reg"), os.path.splitext(PDF)[0], n=n)
        os.makedirs(fake.root)
        names = lambda pdf, profile, out_dir, pages=None, use_gemini=False, allow_full=False: {"records": []}
        with mock.patch("app.unified_bbox_recovery.recover_missing_bboxes", fake_recover), \
             mock.patch.object(H, "select_profile", return_value=None if no_profile else H.select_profile(pdf_path)):
            res, log = quiet(ORCH.process_catalog_with_unified, pdf_path, os.path.join(root, "output"),
                             legacy=fake.process_catalog, boundary_module=fake, env=env or LIVE, name_runner=names,
                             spreadsheet_id="SHEET", service_factory=lambda: svc)
        return svc, log

    def test_a_catalogue_with_no_profile_now_reaches_the_sheet(self):
        svc, log = self.run_cli()
        rows = upm(svc)
        self.assertEqual(len(rows), 3)                           # one row per uploaded product, not zero
        for row in rows:                                     # upm() gives each row as {column: value}
            self.assertTrue(str(row["Product Name"]).strip())
            self.assertEqual(row["Method"], "extractor")
            self.assertEqual(row["Verification Status"], "needs_review")
            self.assertIn("name_read_by_image_extractor", str(row["Flags"]))
            self.assertTrue(str(row["Drive Link"]).startswith("https://drive.google.com/"))
        self.assertIn("no catalogue profile", log)

    def test_any_catalogue_at_all_reaches_the_sheet(self):
        """The owner's rule: whatever catalogue is run, its uploaded pictures must appear in UNIFIED_PRODUCT_MASTER. Here NO
        profile describes it AND the extractor reads nothing usable ('UNKNOWN', as its page analysis sometimes answers): every
        uploaded picture still gets its row, with the Product Name column honestly empty."""
        with nothing_read():
            svc, log = self.run_cli()
        rows = upm(svc)
        self.assertEqual(len(rows), 3)                           # one row per uploaded picture: nothing is invisible
        for row in rows:
            self.assertEqual(str(row["Product Name"]).strip(), "")           # nothing invented
            self.assertIn("product_name_not_printed", str(row["Flags"]))
            self.assertTrue(str(row["Drive Link"]).startswith("https://drive.google.com/"))
            self.assertTrue(str(row["PDF Name"]).strip() and str(row["Catalogue Page"]).strip())

    def test_rows_without_a_name_can_be_switched_off(self):
        with nothing_read():
            svc, _log = self.run_cli(env={**LIVE, "UNIFIED_ROWS_WITHOUT_NAME": "false"})
        self.assertEqual(upm(svc), [])

    def test_the_switch_restores_the_stricter_behaviour(self):
        svc, _log = self.run_cli(env={**LIVE, "UNIFIED_EXTRACTOR_NAMES": "false"})
        self.assertEqual(upm(svc), [])                           # no row: only a name the engine read may be written


if __name__ == "__main__":
    unittest.main()


class TileSize(unittest.TestCase):
    """The owner's second compulsory field: every row must carry the tile size."""

    def product(self, **kw):
        p = mock.Mock()
        p.product_name, p.size, p.flags = "", "", []
        p.original_page, p.image_index, p.pdf_name = 3, 1, "Adicon Brillo Collection May 2025.pdf"
        for k, v in kw.items():
            setattr(p, k, v)
        return p

    def test_the_size_the_extractor_read_on_the_page_is_used(self):
        p = self.product()
        EN.apply_extractor_names([p], {(3, 1): {"page": 3, "image_index": 1, "product_name": "Laurent Gold",
                                               "dimensions": "800x2400mm"}})
        self.assertEqual((p.product_name, p.size), ("Laurent Gold", "800x2400mm"))
        self.assertNotIn(EN.FLAG_SIZE_FROM_NAME, p.flags)

    def test_a_record_the_engine_named_still_gets_its_missing_size(self):
        """The size is filled on its own: a verified name is no reason to leave the Size column empty."""
        p = self.product(product_name="Volakas Grigio")
        rep = EN.apply_extractor_names([p], {(3, 1): {"page": 3, "image_index": 1, "dimensions": "600x1200mm"}})
        self.assertEqual(p.size, "600x1200mm")
        self.assertEqual(p.product_name, "Volakas Grigio")              # the engine's name is never touched
        self.assertEqual(rep["size_filled"], 1)

    def test_the_catalogue_s_own_name_is_the_last_resort_and_is_flagged(self):
        p = self.product(pdf_name="600x1200mm CATALOGUES/Shape touch Pro 600x1200mm Seron_v5.pdf")
        EN.apply_extractor_names([p], {})
        self.assertEqual(p.size, "600x1200mm")
        self.assertIn(EN.FLAG_SIZE_FROM_NAME, p.flags)                   # the source stays visible in the sheet

    def test_centimetres_in_the_catalogue_name_become_millimetres(self):
        self.assertEqual(EN.size_from_catalogue_name("Seron 120x180cm 15mm E-Catalogue Feb 24"), "1200x1800mm")

    def test_a_catalogue_name_with_no_size_in_it_leaves_the_size_empty(self):
        p = self.product()
        EN.apply_extractor_names([p], {})
        self.assertEqual(p.size, "")                                    # nothing printed, nothing invented
        self.assertIsNone(EN.size_from_catalogue_name("Adicon Brillo Collection May 2025"))
        self.assertIsNone(EN.size_from_catalogue_name("Catalogue 2025"))  # a year is not a tile size

    def test_a_size_already_on_the_record_is_never_overwritten(self):
        p = self.product(size="800x1600mm")
        EN.apply_extractor_names([p], {(3, 1): {"page": 3, "image_index": 1, "dimensions": "600x1200mm"}})
        self.assertEqual(p.size, "800x1600mm")
