"""The owner's Grafite Ceramics rows reached the sheet with Brand, Size and Finish and an EMPTY Product Name.

Their rows carried Finish='Frost', which only app/unified_join writes, so the image HAD been matched to the name
record the engine read. Everything the record held went into the row except the one field they asked for: the
name was dropped because the reading was not confirmed, and the row was written without it.
"""
import unittest

from app.unified_join import ExtractedImage, join
from app.unified_sku_wiring import apply_skus_to_products


def rec(name, status="needs_review", flags=(), **kw):
    d = {"record_id": "grafite_ceramics:p010:t0", "record_type": "tile", "page": 10, "bbox": [0, 0, 100, 100],
         "status": status, "product_name": name, "brand": "Grafite Ceramics", "size": "1200x1800mm",
         "finish": "Frost", "thickness": None, "colour_variant": None, "series_name": None,
         "method": "Gemini", "confidence": 0.6, "flags": list(flags), "candidate_names": []}
    d.update(kw)
    return d


def run(record):
    img = ExtractedImage(original_page=10, image_index=2, file="p10.jpg", sha256="h" * 8, width=900, height=1400,
                         bboxes=[(0, 0, 100, 100)])
    out, _ = join([img], [record], catalog_id="grafite_ceramics",
                  pdf_name="1200X1800MM PREMIUM SURFACES_G (1).pdf",
                  catalogue_name="1200X1800MM PREMIUM SURFACES_G (1)", catalogue_source="pdf_file_name")
    return out[0]


class TheOwnersRow(unittest.TestCase):
    def test_the_name_the_page_prints_now_reaches_the_row(self):
        r = run(rec("Essenziale Grey"))
        self.assertEqual(r.product_name, "Essenziale Grey")
        self.assertEqual(r.finish, "Frost")                       # what proved the join had worked all along
        self.assertEqual(r.size, "1200x1800mm")
        self.assertEqual(r.brand, "Grafite Ceramics")

    def test_the_doubt_is_carried_by_the_columns_that_are_for_it(self):
        r = run(rec("Essenziale Grey"))
        self.assertEqual(r.verification_status, "needs_review")
        self.assertIn("name_needs_review", r.flags)
        self.assertIn("Essenziale Grey", r.candidate_names)

    def test_a_confirmed_reading_is_not_marked_for_review(self):
        r = run(rec("Essenziale Grey", status="verified"))
        self.assertEqual(r.verification_status, "verified")
        self.assertNotIn("name_needs_review", r.flags)

    def test_its_sku_waits_until_a_person_confirms_the_name(self):
        r = run(rec("Essenziale Grey", collection="Premium Surfaces", collection_raw="Premium Surfaces", collection_source_page=10,
                 finish="Glossy", colour_variant="Grey"))
        apply_skus_to_products([r])
        self.assertIsNone(r.product_code)
        self.assertEqual(r.sku_status, "name_not_confirmed")

    def test_a_confirmed_row_still_gets_its_sku(self):
        r = run(rec("Essenziale Grey", status="verified", collection="Premium Surfaces", collection_raw="Premium Surfaces", collection_source_page=10,
                 finish="Glossy", colour_variant="Grey"))
        apply_skus_to_products([r])
        self.assertNotEqual(r.sku_status, "name_not_confirmed")

    def test_the_brand_is_still_never_the_product_name(self):
        """What the reader answered for these pages. It is refused upstream, so the record carries no name."""
        r = run(rec(None, status="missing_name"))
        self.assertIsNone(r.product_name)
        self.assertEqual(r.finish, "Frost")                       # the rest of the record still reaches the row

    def test_two_readings_that_differ_are_not_settled_by_us(self):
        r = run(rec("Essenziale Grey", flags=["gemini_reads_disagree:name"]))
        self.assertIsNone(r.product_name)
        self.assertIn("Essenziale Grey", r.candidate_names)


if __name__ == "__main__":
    unittest.main()
