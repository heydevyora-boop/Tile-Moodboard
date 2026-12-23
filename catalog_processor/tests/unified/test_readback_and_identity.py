"""Two production defects from the owner's run of 1200X1800MM PREMIUM SURFACES_G (1).pdf.

1. Pages 7, 9 and 10 were dropped as DUPLICATE_PRODUCT matched_by=BRAND_NAME: the brand had become the product
   identity, so every nameless page of one brand looked like the same product.
2. "SHEET_UPLOADED" was reported from the API call alone. A product is finished only when its row is read back
   out of the tab and matches what was published.
"""
import unittest

from app.unified_product_master import IDX, UPM_COLUMNS
from app.unified_sheets_writer import UnifiedSheetsWriter
from tests.unified.fakes_google import prod


def have_pipeline():
    import os
    os.environ.setdefault("GEMINI_API_KEY", "offline-test-placeholder")   # import-time check only; no call is ever made
    try:
        import app.catalog_pipeline  # noqa: F401
        return True
    except Exception:                       # noqa: BLE001 -- cv2 / imagehash / pymupdf not installed in this environment
        return False


@unittest.skipUnless(have_pipeline(), "the command-line pipeline's dependencies are not installed here")
class Identity(unittest.TestCase):
    """Brand alone must never make two products one product."""

    PDF = "1200X1800MM PREMIUM SURFACES_G (1).pdf"
    BRAND = "Grafite Ceramics"

    def keys(self, name, brand=None):
        from app.catalog_pipeline import build_identity_keys
        return [t for t, _ in build_identity_keys(brand or self.BRAND, name, None, "1200x1800mm", self.PDF)]

    def test_the_brand_read_as_a_product_name_identifies_nothing(self):
        """Gemini answered 'Product: Grafite Ceramics' where the page printed no name."""
        self.assertEqual(self.keys("Grafite Ceramics"), [])
        self.assertEqual(self.keys("Grafite"), [])          # part of the brand is still the brand
        self.assertEqual(self.keys("ceramics"), [])

    def test_a_real_product_name_still_identifies(self):
        self.assertEqual(self.keys("Calacatta Bianco"), ["NAME", "NAME_DIMS"])
        self.assertEqual(self.keys("Seron Vitro", brand="Seron"), ["NAME", "NAME_DIMS"])

    def test_two_nameless_pages_of_one_brand_are_two_products(self):
        from app.catalog_pipeline import build_identity_keys, find_existing_product
        registry = {}
        for _t, key in build_identity_keys(self.BRAND, self.BRAND, None, "1200x1800mm", self.PDF):
            registry[key] = {"product_id": "PROD-PAGE6"}
        found = find_existing_product(self.BRAND, self.BRAND, None, registry, "1200x1800mm", self.PDF)
        self.assertFalse(found["exists"])                   # page 7 is its own product, cropped and uploaded
        self.assertIsNone(found["matched_by"])

    def test_the_same_named_tile_seen_twice_is_still_one_product(self):
        """Duplicate detection is not weakened: a real name still merges, as it always did."""
        from app.catalog_pipeline import build_identity_keys, find_existing_product
        registry = {k: {"product_id": "PROD-X"}
                    for _t, k in build_identity_keys(self.BRAND, "Calacatta Bianco", None, "1200x1800mm", self.PDF)}
        same = find_existing_product(self.BRAND, "Calacatta Bianco", None, registry, "1200x1800mm", self.PDF)
        other = find_existing_product(self.BRAND, "Statuario Gold", None, registry, "1200x1800mm", self.PDF)
        self.assertTrue(same["exists"])
        self.assertFalse(other["exists"])


class Client:
    """The smallest sheet a writer can talk to: a header and rows, with hooks for the failures we must handle."""

    def __init__(self, header=None, rows=None):
        self.header = list(header) if header else list(UPM_COLUMNS)
        self.rows = [list(r) for r in (rows or [])]
        self.appends = 0
        self.corrupt_on_read = None     # (product_id, column, value) written into the tab behind our back
        self.swallow_appends = False    # the API returns success and the row is not there: the case "SHEET_UPLOADED" hides
        self.reads = 0
        self.read_raises_after = None   # the tab can be read while writing, then not for the read-back

    def get_header(self):
        return list(self.header)

    def set_header(self, cols):
        self.header = list(cols)

    def get_rows(self):
        self.reads += 1
        if self.read_raises_after is not None and self.reads > self.read_raises_after:
            from app.unified_sheets_writer import StagingError
            raise StagingError("sheets read failed")
        rows = [list(r) for r in self.rows]
        if self.corrupt_on_read:
            uid, col, value = self.corrupt_on_read
            for r in rows:
                if len(r) > IDX["Product ID"] and r[IDX["Product ID"]] == uid:
                    r[IDX[col]] = value
        return rows

    def append_rows(self, rows):
        self.appends += 1
        if self.swallow_appends:
            return                      # the call "succeeded" and wrote nothing
        self.rows.extend([list(r) for r in rows])

    def update_row(self, n, row):
        self.rows[n - 2] = list(row)


class ReadBack(unittest.TestCase):
    """Every row written live is read back out of the tab and compared, before the product counts as published."""

    def write(self, client, products=None, ids=None):
        products = products or [prod()]
        ids = ids or {p.unified_id: f"PROD-{i}" for i, p in enumerate(products)}
        w = UnifiedSheetsWriter(client, dry_run=False, spreadsheet_id="TEST", production_ids=["PROD"], delay=0)
        return w.upsert(products, product_ids=ids)

    def test_a_row_that_is_really_in_the_tab_is_verified_with_its_row_number(self):
        c = Client()
        rep = self.write(c)
        v = rep["verification"]
        self.assertEqual(v["failed"], [])
        self.assertEqual(len(v["verified"]), 1)
        self.assertEqual(v["verified"][0]["row"], 2)                # header is row 1
        self.assertEqual(v["verified"][0]["product_id"], "PROD-0")
        self.assertEqual(v["verified"][0]["brand"], "Seron")

    def test_a_row_whose_saved_values_differ_is_a_verification_failure(self):
        """The write returned success but the tab holds something else: that is NOT a published product."""
        c = Client()
        c.corrupt_on_read = ("PROD-0", "Brand", "")                 # the Brand cell did not land
        rep = self.write(c)
        v = rep["verification"]
        self.assertEqual(v["verified"], [])
        self.assertEqual(len(v["failed"]), 1)
        self.assertEqual(v["failed"][0]["product_id"], "PROD-0")
        self.assertIn("Brand", v["failed"][0]["fields"])
        self.assertEqual(v["failed"][0]["row"], 2)

    def test_a_row_that_never_arrived_is_a_verification_failure(self):
        """Exactly what 'SHEET_UPLOADED' used to hide: the append returned success and the tab stayed empty."""
        c = Client()
        c.swallow_appends = True
        rep = self.write(c)
        self.assertEqual(rep["inserted"], 1)                        # the API call said it wrote
        v = rep["verification"]
        self.assertEqual(v["verified"], [])
        self.assertEqual(v["failed"][0]["product_id"], "PROD-0")
        self.assertIsNone(v["failed"][0]["row"])
        self.assertIn("no row with this Product ID", v["failed"][0]["reason"])

    def test_a_read_back_that_cannot_run_is_reported_not_assumed_good(self):
        c = Client()
        c.read_raises_after = 1                                     # the tab reads once (to index it), then not again
        rep = self.write(c)
        self.assertEqual(rep["verification"]["verified"], [])
        self.assertIn("read-back", rep["verification"]["failed"][0]["reason"])

    def test_publishing_the_same_product_again_repairs_the_row_without_a_second_row(self):
        """The retry path: same Product ID, no new row, no new Drive upload (no Drive call happens here at all)."""
        c = Client()
        self.write(c)
        c.rows[0][IDX["Brand"]] = ""                                 # a damaged cell, as a failed verification found
        rep = self.write(c)
        self.assertEqual(len(c.rows), 1)                             # repaired in place
        self.assertEqual(rep["updated"], 1)
        self.assertEqual(c.rows[0][IDX["Brand"]], "Seron")
        self.assertEqual(rep["verification"]["failed"], [])

    def test_a_dry_run_verifies_nothing_because_it_wrote_nothing(self):
        c = Client()
        w = UnifiedSheetsWriter(c, dry_run=True, spreadsheet_id="TEST", production_ids=["PROD"], delay=0)
        rep = w.upsert([prod()], product_ids={"cat:p001:i01": "PROD-0"})
        self.assertNotIn("verification", rep)




class ClearedRowsGap(unittest.TestCase):
    """The owner's sheet: rows cleared by hand left a blank gap, and every new product landed INSIDE it.

    Their run reported rows 34, 35 and 38 while the tab showed data to row 772, so the sheet looked empty to
    them at the end where they were looking. The rows were written -- in the middle of the tab.
    """

    def tab(self, blank_from=2, blank_to=760, last=772):
        """A tab shaped like theirs: header, a block of blank rows, then real rows at the end."""
        from app.unified_product_master import UPM_COLUMNS
        grid = [list(UPM_COLUMNS)]
        for n in range(2, last + 1):
            if blank_from <= n <= blank_to:
                grid.append([])
            else:
                row = [""] * len(UPM_COLUMNS)
                row[IDX["Product ID"]] = f"PROD-OLD-{n}"
                row[IDX["Product Name"]] = "Photoframe Dijon"
                grid.append(row)
        return grid

    def publish(self, svc):
        import app.unified_sheets_writer as W
        from tests.unified.fakes_google import prod
        from app.unified_product_master import UPM_TAB_NAME
        w = W.UnifiedSheetsWriter(W.SheetsApiClient(svc, "TEST"), dry_run=False, spreadsheet_id="TEST",
                                  production_ids=["PROD"], delay=0)
        p = prod(uid="c:p006:i02", product_name="Calacatta Bianco", brand="Grafite Ceramics", original_page=6)
        rep = w.upsert([p], product_ids={"c:p006:i02": "PROD-NEW"})
        return rep, svc.tabs[UPM_TAB_NAME]

    def test_a_new_row_goes_after_the_last_row_the_tab_holds_not_into_the_gap(self):
        from tests.unified.fakes_google import FakeGoogleService
        from app.unified_product_master import UPM_TAB_NAME
        svc = FakeGoogleService({UPM_TAB_NAME: self.tab()})
        rep, grid = self.publish(svc)
        at = rep["verification"]["verified"][0]["row"]
        self.assertEqual(at, 773, "the row must follow row 772, not land in the cleared block")
        self.assertEqual(grid[at - 1][IDX["Product ID"]], "PROD-NEW")
        self.assertEqual(grid[at - 1][IDX["Brand"]], "Grafite Ceramics")
        self.assertEqual(grid[at - 1][IDX["Product Name"]], "Calacatta Bianco")

    def test_the_rows_that_were_already_there_are_not_touched(self):
        from tests.unified.fakes_google import FakeGoogleService
        from app.unified_product_master import UPM_TAB_NAME
        before = self.tab()
        svc = FakeGoogleService({UPM_TAB_NAME: before})
        kept = [list(r) for r in svc.tabs[UPM_TAB_NAME]]
        _rep, grid = self.publish(svc)
        self.assertEqual(grid[:len(kept)], kept)                 # nothing above the new row moved or changed

    def test_an_empty_tab_still_takes_the_first_row_right_under_the_header(self):
        from tests.unified.fakes_google import FakeGoogleService
        from app.unified_product_master import UPM_TAB_NAME, UPM_COLUMNS
        svc = FakeGoogleService({UPM_TAB_NAME: [list(UPM_COLUMNS)]})
        rep, _grid = self.publish(svc)
        self.assertEqual(rep["verification"]["verified"][0]["row"], 2)


class BrandIsNeverTheProductName(unittest.TestCase):
    """Page 8 answered 'Product: Grafite' for brand 'Grafite Ceramics': part of the brand is still the brand."""

    def test_a_fragment_of_the_brand_is_refused_as_a_product_name(self):
        import app.unified_extractor_names as EN
        for fragment in ("Grafite Ceramics", "Grafite", "ceramics", "GRAFITE"):
            self.assertIsNone(EN.usable_name(fragment, brand="Grafite Ceramics"), fragment)

    def test_a_real_name_that_begins_with_the_brand_is_kept(self):
        import app.unified_extractor_names as EN
        self.assertEqual(EN.usable_name("Grafite Oro", brand="Grafite Ceramics"), "Grafite Oro")
        self.assertEqual(EN.usable_name("Calacatta Bianco", brand="Grafite Ceramics"), "Calacatta Bianco")

if __name__ == "__main__":
    unittest.main()
