"""The unified workbook has exactly the 12 approved fields (real tile image included)
and none of the excluded ones."""
import json
import os
import tempfile
import unittest

import openpyxl
from PIL import Image

from tests.names.build_review_workbook import (UNIFIED_COLUMNS, UNIFIED_FIELD_KEYS, build_unified_workbook,
                                               rows_from_name_run)

REQUIRED = ["Brand Name", "Product Name", "Catalogue Name", "Collection / Sub-collection", "Series",
            "Tile Size / Dimensions", "Thickness", "Finish", "Colour / Variant", "Product Code / SKU",
            "Original PDF Page Number", "Actual Extracted Tile Image"]
EXCLUDED_WORDS = ("status", "confidence", "evidence", "path", "reference", "filename", "file name", "pdf name",
                  "original pdf file", "specification", "method")


def make_image(path, color=(200, 30, 30)):
    Image.new("RGB", (120, 80), color).save(path, "JPEG")


class UnifiedWorkbook(unittest.TestCase):
    def test_columns_are_exactly_the_required_fields_in_order(self):
        self.assertEqual(UNIFIED_COLUMNS, REQUIRED)
        self.assertEqual(len(UNIFIED_FIELD_KEYS) + 1, len(REQUIRED))
        self.assertEqual(len(REQUIRED), 12)
        self.assertEqual(UNIFIED_COLUMNS.count("Original PDF Page Number"), 1)

    def test_no_excluded_field_appears(self):
        for c in UNIFIED_COLUMNS:
            for w in EXCLUDED_WORDS:
                self.assertNotIn(w, c.lower(), c)

    def test_builds_with_real_image_and_blank_for_missing(self):
        with tempfile.TemporaryDirectory() as t:
            img = os.path.join(t, "a.jpg")
            make_image(img)
            rows = [
                {"brand": "Seron", "product_name": "ORACLE CREMA", "catalogue_name": "Seron Universal Collection",
                 "collection": "Universal Collection", "series": None, "size": "800x1600mm", "thickness": None,
                 "finish": "Glossy", "colour_variant": None, "product_code": None, "page": 5, "image_index": 3,
                 "_image": img},
                {"brand": None, "product_name": None, "catalogue_name": "Cat", "collection": None, "series": None,
                 "size": None, "thickness": None, "finish": None, "colour_variant": None, "product_code": None,
                 "page": 9, "image_index": 1, "_image": None}]
            out = build_unified_workbook(rows, os.path.join(t, "u.xlsx"))
            ws = openpyxl.load_workbook(out)["Unified Catalogue"]
            self.assertEqual([c.value for c in ws[1]], REQUIRED)
            self.assertEqual(len(ws._images), 1)                       # actual image embedded
            self.assertEqual(ws.cell(2, 4).value, "Universal Collection")
            self.assertEqual(ws.cell(2, 3).value, "Seron Universal Collection")   # separate fields
            self.assertIsNone(ws.cell(3, 4).value)                      # absent collection stays empty
            self.assertIsNone(ws.cell(3, 2).value)                      # nothing invented
            self.assertEqual(ws.max_column, 12)
            with self.assertRaises(FileExistsError):
                build_unified_workbook(rows, out)

    def test_rows_from_name_run_keeps_values_and_image_mapping(self):
        with tempfile.TemporaryDirectory() as t:
            base = os.path.join(t, "cat1")
            os.makedirs(os.path.join(base, "tiles"))
            make_image(os.path.join(base, "tiles", "p005_t0.jpg"))
            rec = {"record_id": "cat1:p005:t0", "record_type": "tile", "page": 5, "tile_index": 0,
                   "image_file": "tiles/p005_t0.jpg", "brand": "Seron", "product_name": "ORACLE CREMA",
                   "series_name": None, "colour_variant": None, "size": "1200x1800mm", "thickness": None,
                   "finish": "Glossy, Marble", "catalogue_name": "Seron Universal Collection",
                   "collection": "Universal Collection", "collection_raw": "our Universal Collection",
                   "collection_source_page": 2, "status": "verified", "method": "Text", "confidence": 0.98,
                   "flags": []}
            json.dump({"pdf_name": "x.pdf", "records": [rec]}, open(os.path.join(base, "records.json"), "w"))
            json.dump({"pdf_pages": 66, "pages_processed": 1, "tile_records": 1, "scene_records": 0,
                       "tile_status": {"verified": 1}, "tile_method": {"Text": 1}, "flagged_records": 0,
                       "gemini_fallback": {}}, open(os.path.join(base, "stats.json"), "w"))
            rows = rows_from_name_run(t)
            self.assertEqual(len(rows), 1)
            r = rows[0]
            self.assertEqual((r["product_name"], r["size"], r["finish"], r["page"], r["image_index"]),
                             ("ORACLE CREMA", "1200x1800mm", "Glossy, Marble", 5, 0))
            self.assertEqual(r["catalogue_name"], "Seron Universal Collection")
            self.assertEqual(r["collection"], "Universal Collection")
            self.assertTrue(os.path.isfile(r["_image"]))


if __name__ == "__main__":
    unittest.main()
