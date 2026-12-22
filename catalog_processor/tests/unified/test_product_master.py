"""UNIFIED_PRODUCT_MASTER schema, row builder, field status, dimensions and validation (pure, no network)."""
import unittest

from app import unified_product_master as M
from app.unified_drive_handoff import DriveResult, LINKED_FROM_COLLECTOR
from app.unified_record import UNIFIED_STAGING_COLUMNS, UnifiedProduct
from tests.unified.fakes_google import prod

URL = "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUv/view?usp=drivesdk"
DRIVE = DriveResult(status=LINKED_FROM_COLLECTOR, url=URL, file_id="1AbCdEfGhIjKlMnOpQrStUv", filename="x.png")


def row_of(p, **kw):
    r = M.build_row(p, product_id=kw.pop("product_id", "SERON-CARV-0001"), drive=kw.pop("drive", DRIVE),
                    extracted_at="2026-12-21T00:00:00Z")
    return r, {c: r[M.FULL_IDX[c]] for c in M.UPM_FULL_COLUMNS}      # the FULL internal row (validation view)


class Schema(unittest.TestCase):
    def test_first_15_columns_are_the_owners_required_fields_in_order(self):
        self.assertEqual(M.UPM_COLUMNS[:15], [
            "Product ID", "Brand", "Product Name", "Catalogue", "Collection", "Sub-Collection", "Series", "Size",
            "Thickness", "Finish", "Colour / Variant", "Catalogue Page", "Product Code / SKU", "Drive Link",
            "Original Printed Text"])
        self.assertNotIn("Unified ID", M.UPM_COLUMNS)        # Product ID is the only unique identifier
        self.assertNotIn("Image Index", M.UPM_COLUMNS)
        self.assertEqual(len(M.UPM_FULL_COLUMNS), 56)        # internal validation row (55 + the last "Extracted At")
        self.assertEqual(len(M.UPM_COLUMNS), 35)             # what the sheet shows: the 34 approved columns + "Extracted At" last
        self.assertEqual(len(set(M.UPM_COLUMNS)), 35)
        self.assertEqual(M.UPM_COLUMNS[-1], "Extracted At")
        self.assertEqual(len(M.PREVIOUS_COLUMNS), 34)        # the existing 34 columns are exactly preserved, same order
        self.assertEqual(M.UPM_COLUMNS[:34], M.PREVIOUS_COLUMNS)

    def test_owner_removed_columns_never_reach_the_sheet(self):
        gone = ["Missing Fields", "Duplicate Of", "Notes", "SKU Status", "SKU Issues", "Image Format", "Image Width",
                "Image Height", "Bbox Recovered", "Needs Review", "Review Reason", "Texture", "Surface Type",
                "Pattern / Design", "Other Printed Attributes", "Metadata Status", "Field Status", "Metadata Source",
                "Source Reference", "Extraction Timestamp", "Schema Version"]
        for c in gone:
            self.assertNotIn(c, M.UPM_COLUMNS, c)
            self.assertIn(c, M.UPM_FULL_COLUMNS, c)          # still computed internally for validation
        r, d = row_of(prod())
        self.assertEqual(len(M.project_row(r)), len(M.UPM_COLUMNS))
        self.assertEqual(M.project_row(r)[M.IDX["Thickness"]], d["Thickness"])

    def test_every_required_field_has_a_column(self):
        need = ["Product ID", "Sub-Collection", "Original Printed Text", "Product Code / SKU", "Product Name", "Brand", "Collection", "Series",
                "Original Printed Dimensions", "Normalized Dimensions", "Length", "Width", "Thickness",
                "Measurement Unit", "Finish", "Colour", "Colour / Variant", "Texture", "Surface Type",
                "Pattern / Design", "Other Printed Attributes", "Catalogue", "PDF Name", "Catalogue Page",
                "Image File", "Image Format", "Image Width", "Image Height", "Image SHA256",
                "Drive Link", "Drive File ID", "Verification Status", "Confidence", "Association Basis",
                "Bbox Recovered", "Needs Review", "Review Reason", "Source Reference", "Extraction Timestamp",
                "Schema Version", "Metadata Status", "Field Status", "Metadata Source"]
        for c in need:
            self.assertIn(c, M.UPM_FULL_COLUMNS, c)

    def test_no_clash_with_legacy_master_tab_name(self):
        self.assertEqual(M.UPM_TAB_NAME, "UNIFIED_PRODUCT_MASTER")
        for t in ("MASTER", "BRANDS", "CATALOGS", "SANITARY", "FAUCETS", "BASINS", "WC", "FLUSH_PLATES", "SETTINGS"):
            self.assertIn(t, M.PROTECTED_TABS)
        self.assertNotIn(M.UPM_TAB_NAME, M.PROTECTED_TABS)


class Builder(unittest.TestCase):
    def test_three_identifiers_stay_separate(self):
        r, d = row_of(prod())
        self.assertNotIn("Unified ID", d)
        self.assertEqual(d["Product ID"], "SERON-CARV-0001")
        self.assertEqual(d["Product Code / SKU"], "SE-DIO-CR-800X1600-MAT")
        self.assertNotEqual(d["Product ID"], d["Product Code / SKU"])

    def test_image_and_drive_fields(self):
        r, d = row_of(prod())
        self.assertEqual((d["Image Format"], d["Image Width"], d["Image Height"]), ("png", 640, 480))
        self.assertEqual(d["Drive Link"], URL)
        self.assertEqual(d["Drive File ID"], "1AbCdEfGhIjKlMnOpQrStUv")
        self.assertEqual(M.validate_row(r), [])

    def test_no_drive_result_leaves_link_blank_never_a_guess(self):
        r, d = row_of(prod(), drive=None)
        self.assertEqual((d["Drive Link"], d["Drive File ID"]), ("", ""))
        self.assertNotEqual(d["Drive Link Status"], "UPLOADED")

    def test_unlinked_drive_result_is_not_written_as_a_url(self):
        bad = DriveResult(status="FILENAME_MISMATCH", url=URL, file_id="1AbCdEfGhIjKlMnOpQrStUv")
        r, d = row_of(prod(), drive=bad)
        self.assertEqual((d["Drive Link"], d["Drive File ID"]), ("", ""))
        self.assertEqual(d["Drive Link Status"], "FILENAME_MISMATCH")

    def test_bbox_flag_and_provenance(self):
        r, d = row_of(prod(flags=["bbox_recovered_by_pixel_match"], association_basis="page+bbox+pixel_match 0.93"))
        self.assertEqual(d["Bbox Recovered"], "TRUE")
        self.assertEqual(d["Metadata Source"], "unified_metadata_engine/Text")
        self.assertIn("c.pdf | p1 | page+bbox+pixel_match", d["Source Reference"])
        self.assertEqual(d["Schema Version"], "UPM-v2")

    def test_reserved_attributes_stay_blank(self):
        r, d = row_of(prod())
        for c in ("Colour", "Texture", "Surface Type", "Pattern / Design", "Other Printed Attributes"):
            self.assertEqual(d[c], "", c)


class Dimensions(unittest.TestCase):
    def test_printed_pair_with_unit(self):
        self.assertEqual(M.parse_dimensions("800x1600mm"),
                         {"normalized": "800X1600", "length": "1600", "width": "800", "unit": "mm"})

    def test_bare_pair_has_no_unit(self):
        self.assertEqual(M.parse_dimensions("600 X 1200")["unit"], "")

    def test_unparseable_is_all_blank(self):
        for s in (None, "", "large", "600x1200x9", "60cm"):
            self.assertEqual(M.parse_dimensions(s), {"normalized": "", "length": "", "width": "", "unit": ""}, s)

    def test_original_printed_text_preserved(self):
        r, d = row_of(prod(size="800x1600mm"))
        self.assertEqual(d["Original Printed Dimensions"], "800x1600mm")
        self.assertEqual(d["Size"], "800x1600mm")


class StatusAndTraceability(unittest.TestCase):
    def test_verified_record(self):
        r, d = row_of(prod())
        self.assertEqual((d["Metadata Status"], d["Needs Review"], d["Review Reason"]), ("verified", "FALSE", ""))
        self.assertIn("product_name=verified", d["Field Status"])
        self.assertIn("thickness=missing", d["Field Status"])

    def test_needs_review_record_keeps_reason(self):
        p = prod(verification_status="needs_review", flags=["association_unsure"], sku_status="missing_fields",
                 product_code=None, sku_issues=["finish missing"], finish=None)
        r, d = row_of(p)
        self.assertEqual((d["Metadata Status"], d["Needs Review"]), ("needs_review", "TRUE"))
        self.assertIn("flag:association_unsure", d["Review Reason"])
        self.assertIn("sku:finish missing", d["Review Reason"])
        self.assertIn("finish=missing", d["Field Status"])
        self.assertIn("product_name=needs_review", d["Field Status"])
        self.assertEqual(M.validate_row(r), [])

    def test_missing_name_status(self):
        r, d = row_of(prod(product_name=None, verification_status="needs_review", sku_status="missing_fields",
                           product_code=None))
        self.assertEqual(d["Metadata Status"], "missing")
        self.assertEqual(d["Product Name"], "")

    def test_rejected_association(self):
        r, d = row_of(prod(verification_status="needs_review", flags=["association_conflict"],
                           sku_status="missing_fields", product_code=None))
        self.assertEqual(d["Metadata Status"], "rejected_association")
        self.assertEqual(d["Needs Review"], "TRUE")

    def test_image_without_metadata(self):
        r, d = row_of(prod(record_type="image_without_metadata", product_name=None, brand=None, collection=None,
                           size=None, finish=None, verification_status="needs_review", sku_status="not_applicable",
                           product_code=None, flags=["no_metadata_for_image"]))
        self.assertEqual(d["Metadata Status"], "no_metadata")
        self.assertEqual(M.validate_row(r), ["missing mandatory 'Product Name'"])     # never written without a printed name


class Validation(unittest.TestCase):
    def good(self):
        return M.build_row(prod(), product_id="P-1", drive=DRIVE, extracted_at="t")

    def bad(self, **cells):
        r = self.good()
        for k, v in cells.items():
            r[M.IDX[k.replace("_", " ")]] = v
        return M.validate_row(r)

    def test_valid_row_passes(self):
        self.assertEqual(M.validate_row(self.good()), [])

    def test_wrong_width_rejected(self):
        self.assertIn("row has 3 cells", M.validate_row([1, 2, 3])[0])

    def test_sku_without_mandatory_input_rejected(self):
        self.assertTrue(any("mandatory SKU input" in p for p in self.bad(Finish="")))

    def set(self, column, value):
        r = self.good()
        r[M.FULL_IDX[column]] = value
        return M.validate_row(r)

    def test_sku_status_consistency(self):
        self.assertTrue(any("not 'generated'" in p for p in self.set("SKU Status", "missing_fields")))
        self.assertTrue(any("SKU is blank" in p for p in self.set("Product Code / SKU", "")))

    def test_malformed_sku_rejected(self):
        self.assertTrue(any("malformed SKU" in p for p in self.set("Product Code / SKU", "abc")))

    def test_unverified_cannot_masquerade_as_verified(self):
        self.assertTrue(any("not 'verified'" in p for p in self.bad(Verification_Status="needs_review")))

    def test_verified_without_name_rejected(self):
        self.assertTrue(any("without a Product Name" in p for p in self.bad(Product_Name="")))

    def test_bad_hash_rejected(self):
        self.assertTrue(any("SHA256" in p for p in self.bad(Image_SHA256="xyz")))

    def test_drive_link_needs_matching_file_id(self):
        r = self.good(); r[M.IDX["Drive File ID"]] = ""
        self.assertTrue(any("matching Drive File ID" in p for p in M.validate_row(r)))
        r = self.good(); r[M.IDX["Drive File ID"]] = "ZZZZZZZZZZZZZZZZZZZZ"
        self.assertTrue(any("matching Drive File ID" in p for p in M.validate_row(r)))


class Comparable(unittest.TestCase):
    def test_timestamp_ignored_everything_else_counts(self):
        a = M.build_row(prod(), product_id="P-1", drive=DRIVE, extracted_at="2026-01-01T00:00:00Z")
        b = M.build_row(prod(), product_id="P-1", drive=DRIVE, extracted_at="2027-01-01T00:00:00Z")
        self.assertNotEqual(a, b)                                   # the internal row carries a timestamp ...
        self.assertEqual(M.comparable(M.project_row(a)), M.comparable(M.project_row(b)))   # ... the sheet row does not
        c = M.build_row(prod(content=b"other bytes"), product_id="P-1", drive=DRIVE, extracted_at="x")
        self.assertNotEqual(M.comparable(M.project_row(a)), M.comparable(M.project_row(c)))


if __name__ == "__main__":
    unittest.main()
