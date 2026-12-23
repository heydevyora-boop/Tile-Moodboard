"""SKU wiring into the unified record / staging row (local, dry-run only)."""
import csv
import os
import tempfile
import unittest

from app.unified_record import UNIFIED_STAGING_COLUMNS, UnifiedProduct
from app.unified_sku_wiring import apply_skus_to_products
from app.unified_staging_writer import GoogleWritesDisabled, write_dryrun, write_to_google


def prod(i, name="ORACLE", size="1200x1800mm", finish="Glossy", colour=None, collection="Universal Collection",
         brand="Seron", record_type="tile", sha="a"):
    return UnifiedProduct(unified_id=f"c:p005:i{i:02d}", catalogue_name="Seron Universal Collection",
                          catalogue_source="x", pdf_name="x.pdf", original_page=5, image_index=i,
                          image_file=f"f{i}.jpg", image_sha256=sha + str(i), record_type=record_type,
                          product_name=name, brand=brand, collection=collection, size=size, finish=finish,
                          colour_variant=colour)


class Wiring(unittest.TestCase):
    def test_columns_old_positions_unchanged_and_sku_appended(self):
        self.assertEqual(UNIFIED_STAGING_COLUMNS[0], "Unified ID")
        self.assertEqual(UNIFIED_STAGING_COLUMNS[27], "Notes")
        self.assertEqual(UNIFIED_STAGING_COLUMNS[28:], ["Product Code / SKU", "SKU Status", "SKU Issues"])
        self.assertEqual(len(prod(0).to_staging_row()), len(UNIFIED_STAGING_COLUMNS))

    def test_sku_set_only_for_generated(self):
        ps = [prod(0), prod(1, size="800x1600mm"), prod(2, brand=None), prod(3, finish="MATT / GLOSSY"),
              prod(4, colour="Ice")]
        rep = apply_skus_to_products(ps)
        self.assertEqual([p.product_code for p in ps], ["SE-ORA-UN-1200X1800-GLO", "SE-ORA-UN-800X1600-GLO", None, None, None])
        self.assertEqual([p.sku_status for p in ps], ["generated", "generated", "missing_fields", "ambiguous_finish",
                                                      "unmapped_values"])
        self.assertEqual(rep["status_counts"]["generated"], 2)
        for p in ps[2:]:
            self.assertEqual(p.to_staging_row()[UNIFIED_STAGING_COLUMNS.index("Product Code / SKU")], "")
            self.assertTrue(p.sku_issues)

    def test_repeated_records_stay_separate_and_share_sku(self):
        ps = [prod(i) for i in range(4)]
        rep = apply_skus_to_products(ps)
        self.assertEqual(len(ps), 4)
        self.assertEqual({p.product_code for p in ps}, {"SE-ORA-UN-1200X1800-GLO"})
        self.assertEqual([p.sku_repeat_of for p in ps], [None] + [ps[0].unified_id] * 3)
        self.assertEqual(rep["repeated_product_rows"], 3)
        self.assertEqual(rep["collision_groups"], [])
        self.assertEqual(len({p.unified_id for p in ps}), 4)          # records not merged

    def test_collision_leaves_all_members_blank(self):
        ps = [prod(0, name="Orange"), prod(1, name="Orangery")]
        rep = apply_skus_to_products(ps)
        self.assertEqual([p.product_code for p in ps], [None, None])
        self.assertEqual([p.sku_status for p in ps], ["collision", "collision"])
        self.assertEqual(ps[0].sku_candidate, "SE-ORA-UN-1200X1800-GLO")
        self.assertEqual(len(rep["collision_groups"]), 1)

    def test_non_tile_records_get_no_sku(self):
        ps = [prod(0), prod(1, record_type="scene_reference"), prod(2, record_type="image_without_metadata")]
        apply_skus_to_products(ps)
        self.assertEqual([p.sku_status for p in ps], ["generated", "not_applicable", "not_applicable"])
        self.assertEqual([p.product_code for p in ps], ["SE-ORA-UN-1200X1800-GLO", None, None])

    def test_original_metadata_untouched_and_idempotent(self):
        ps = [prod(0, colour="Crema"), prod(1, name="Craft Dior", collection="Craft Collection", size="800x1600mm",
                                            finish="Matt Carving")]
        before = [(p.product_name, p.brand, p.collection, p.size, p.finish, p.colour_variant) for p in ps]
        apply_skus_to_products(ps)
        first = [p.product_code for p in ps]
        apply_skus_to_products(ps)
        self.assertEqual(first, [p.product_code for p in ps])
        self.assertEqual(first, ["SE-ORA-UN-1200X1800-GLO-CRM", "SE-DIO-CR-800X1600-MAT"])
        self.assertEqual(before, [(p.product_name, p.brand, p.collection, p.size, p.finish, p.colour_variant) for p in ps])

    def test_existing_dataset_collision(self):
        a = [prod(0)]
        apply_skus_to_products(a)
        existing = {a[0].product_code: ("seron", "oracle", "universal collection", "1200x1800mm", "glossy", "")}
        b = [prod(0, name="Oracleo")]
        apply_skus_to_products(b, existing=existing)
        self.assertEqual(b[0].sku_status, "collision")
        self.assertIsNone(b[0].product_code)

    def test_staging_dryrun_csv_contains_sku_and_stays_local(self):
        ps = [prod(0), prod(1, brand=None)]
        apply_skus_to_products(ps)
        with tempfile.TemporaryDirectory() as t:
            write_dryrun(ps, t)
            rows = list(csv.reader(open(os.path.join(t, "UNIFIED_STAGING.dryrun.csv"), encoding="utf-8")))
        i = rows[0].index("Product Code / SKU")
        self.assertEqual([rows[1][i], rows[2][i]], ["SE-ORA-UN-1200X1800-GLO", ""])
        with self.assertRaises(GoogleWritesDisabled):
            write_to_google(ps)

    def test_wiring_module_imports_no_google_or_erp(self):
        import re
        src = open(os.path.join(os.path.dirname(__file__), "..", "..", "app", "unified_sku_wiring.py"), encoding="utf-8").read()
        self.assertIsNone(re.search(r"^\s*(from|import)\s+(app\.)?(google|drive_|backend_sync|catalog_pipeline|"
                                    r"main_step6|gemini|googleapiclient|requests)", src, re.M))


if __name__ == "__main__":
    unittest.main()


class JoinCollection(unittest.TestCase):
    def _join(self, nr_extra, **kw):
        from app.unified_join import ExtractedImage, join
        img = ExtractedImage(original_page=5, image_index=1, file="a.jpg", sha256="h", width=10, height=10,
                             bboxes=[(0, 0, 100, 100)])
        nr = {"record_id": "c:p005:t0", "record_type": "tile", "page": 5, "bbox": [0, 0, 100, 100], "status": "verified",
              "product_name": "ORACLE", "brand": "Seron", "size": "1200x1800mm", "finish": "Glossy"}
        nr.update(nr_extra)
        products, _ = join([img], [nr], catalog_id="c", pdf_name="x.pdf", catalogue_name="Seron Universal Collection",
                           catalogue_source="x", **kw)
        return products[0]

    def test_printed_collection_with_evidence_is_taken_from_the_name_record(self):
        r = self._join({"collection": "Universal Collection", "collection_raw": "our Universal Collection",
                        "collection_source_page": 2})
        self.assertEqual(r.collection, "Universal Collection")
        self.assertEqual(r.collection_source, "printed, page 2: our Universal Collection")
        self.assertEqual(r.catalogue_name, "Seron Universal Collection")      # stays a separate field
        apply_skus_to_products([r])
        self.assertEqual(r.product_code, "SE-ORA-UN-1200X1800-GLO")

    def test_collection_without_evidence_page_is_ignored(self):
        r = self._join({"collection": "Universal Collection"})
        self.assertIsNone(r.collection)
        apply_skus_to_products([r])
        self.assertIsNone(r.product_code)
        self.assertEqual(r.sku_status, "missing_fields")

    def test_absent_collection_stays_absent(self):
        r = self._join({"collection": None})
        self.assertIsNone(r.collection)
        self.assertIsNone(r.collection_source)

    def test_caller_value_takes_precedence(self):
        r = self._join({"collection": "Other", "collection_raw": "x", "collection_source_page": 9},
                       collection_printed="Craft Collection", collection_evidence="caller: page 3")
        self.assertEqual((r.collection, r.collection_source), ("Craft Collection", "caller: page 3"))

    def test_an_unconfirmed_name_is_written_but_its_sku_waits(self):
        """The name reaches the sheet; the commercial code does not, until a person confirms the name."""
        r = self._join({"status": "needs_review", "collection": "Universal Collection", "collection_raw": "c",
                        "collection_source_page": 2})
        self.assertEqual(r.product_name, "ORACLE")
        self.assertIn("name_needs_review", r.flags)
        apply_skus_to_products([r])
        self.assertIsNone(r.product_code)
        self.assertEqual(r.sku_status, "name_not_confirmed")
        self.assertTrue(r.sku_candidate)                       # kept, so confirming the name needs no re-reading
        self.assertTrue(any("not confirmed" in i for i in r.sku_issues))
