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


if __name__ == "__main__":
    unittest.main()
