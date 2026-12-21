"""MASTER (47 columns): engine-owned text cells are filled for THIS run's rows only. Fake service, no network."""
import unittest

from app import unified_master_enrichment as E
from tests.unified.fakes_google import FakeGoogleService, TransientError, legacy_master_header, master_row, prod

HEADER = legacy_master_header()
URL = "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUv/view"


def mrow(pid, **extra):
    return master_row(HEADER, **{"Product ID": pid, "Brand": "Seron", "Catalog": "Cat", "PDF Name": "c.pdf",
                                 "Page": "1", "Image Index": "1", "Drive URL": URL, "Image Filename": f"{pid}.png",
                                 **extra})


def svc(rows, other=None):
    tabs = {"MASTER": [list(HEADER)] + [list(r) for r in rows], "BRANDS": [["Brand ID"], ["B-1"]]}
    tabs.update(other or {})
    return FakeGoogleService(tabs)


def cell(service, pid, column):
    row = next(r for r in service.tabs["MASTER"][1:] if r[HEADER.index("Product ID")] == pid)
    return row[HEADER.index(column)] if len(row) > HEADER.index(column) else ""


class Schema(unittest.TestCase):
    def test_master_is_the_47_column_schema_and_the_engine_columns_exist_in_it(self):
        self.assertEqual(len(HEADER), 47)
        self.assertEqual(HEADER[0], "Product ID")
        for c in E.ENGINE_COLUMNS:
            self.assertIn(c, HEADER)


class Enrich(unittest.TestCase):
    def test_verified_record_fills_only_the_engine_columns(self):
        s = svc([mrow("P-1"), mrow("P-2")])
        before = [list(r) for r in s.tabs["MASTER"]]
        rep = E.MasterEnricher(s, "SID", dry_run=False, delay=0).enrich([("P-1", prod(uid="c:p001:i01"))])
        self.assertEqual(rep["errors"], [])
        self.assertEqual(cell(s, "P-1", "Product Name"), "Craft Dior Thunder")
        self.assertEqual(cell(s, "P-1", "SKU / Product Code"), "SE-DIO-CR-800X1600-MAT")
        self.assertEqual(cell(s, "P-1", "Finish Extracted"), "Matt")
        self.assertEqual(cell(s, "P-1", "Dimensions"), "800x1600mm")
        self.assertEqual((cell(s, "P-1", "Length"), cell(s, "P-1", "Width")), ("1600", "800"))
        # every cell outside the engine columns is byte-identical, other rows untouched, schema unchanged
        after = s.tabs["MASTER"]
        self.assertEqual(after[0], HEADER)
        self.assertEqual(after[2], before[2])
        eng = {HEADER.index(c) for c in E.ENGINE_COLUMNS}
        for i, (a, b) in enumerate(zip(after[1], before[1])):
            if i not in eng:
                self.assertEqual(a, b, HEADER[i])
        for tab, rows in {"BRANDS": [["Brand ID"], ["B-1"]]}.items():
            self.assertEqual(s.tabs[tab], rows)
        written = [rng for c in s.calls if c[0] == "values.batchUpdate" for rng in c[1]]
        self.assertTrue(written and all(r.startswith("'MASTER'!") for r in written))

    def test_only_engine_columns_ever_appear_in_a_write_range(self):
        s = svc([mrow("P-1")])
        E.MasterEnricher(s, "SID", dry_run=False, delay=0).enrich([("P-1", prod(uid="c:p001:i01"))])
        letters = {E._col_letter(HEADER.index(c)) for c in E.ENGINE_COLUMNS}
        for c in s.calls:
            if c[0] == "values.batchUpdate":
                for rng in c[1]:
                    col = "".join(ch for ch in rng.split("!")[1] if ch.isalpha())
                    self.assertIn(col, letters)

    def test_needs_review_and_missing_records_write_nothing(self):
        s = svc([mrow("P-1"), mrow("P-2")])
        review = prod(uid="c:p001:i01", verification_status="needs_review", product_name=None,
                      sku_status="missing_fields", product_code=None)
        unnamed = prod(uid="c:p002:i01", record_type="image_without_metadata", product_name=None, finish=None,
                       size=None, sku_status="not_applicable", product_code=None, verification_status="needs_review")
        rep = E.MasterEnricher(s, "SID", dry_run=False, delay=0).enrich([("P-1", review), ("P-2", unnamed)])
        self.assertEqual(rep["cells_written"], 0)
        self.assertEqual(len(rep["skipped"]), 2)
        self.assertFalse([c for c in s.calls if c[0] == "values.batchUpdate"])
        self.assertEqual(cell(s, "P-1", "Product Name"), "")

    def test_a_different_existing_value_is_a_conflict_never_overwritten(self):
        s = svc([mrow("P-1", **{"Product Name": "LEGACY OCR NAME", "Dimensions": "999x999"})])
        rep = E.MasterEnricher(s, "SID", dry_run=False, delay=0).enrich([("P-1", prod(uid="c:p001:i01"))])
        self.assertEqual({c["column"] for c in rep["conflicts"]}, {"Product Name", "Dimensions"})
        self.assertEqual(cell(s, "P-1", "Product Name"), "LEGACY OCR NAME")        # untouched, flagged
        self.assertEqual(cell(s, "P-1", "SKU / Product Code"), "SE-DIO-CR-800X1600-MAT")   # blank cells still filled

    def test_legacy_cell_text_is_never_used_as_a_source(self):
        s = svc([mrow("P-1", **{"Product Name": "LEGACY OCR NAME"})])
        review = prod(uid="c:p001:i01", verification_status="needs_review", product_name=None, product_code=None,
                      sku_status="missing_fields")
        rep = E.MasterEnricher(s, "SID", dry_run=False, delay=0).enrich([("P-1", review)])
        self.assertEqual(rep["cells_written"], 0)
        self.assertNotIn("LEGACY", repr(rep))                                    # not even copied into the report

    def test_rerun_is_idempotent(self):
        s = svc([mrow("P-1")])
        e = E.MasterEnricher(s, "SID", dry_run=False, delay=0)
        e.enrich([("P-1", prod(uid="c:p001:i01"))])
        snap = [list(r) for r in s.tabs["MASTER"]]
        n = len([c for c in s.calls if c[0] == "values.batchUpdate"])
        rep = e.enrich([("P-1", prod(uid="c:p001:i01"))])
        self.assertEqual((rep["cells_written"], rep["conflicts"]), (0, []))
        self.assertEqual(s.tabs["MASTER"], snap)
        self.assertEqual(len([c for c in s.calls if c[0] == "values.batchUpdate"]), n)

    def test_history_is_never_touched(self):
        s = svc([mrow("OLD-1"), mrow("P-1")])
        E.MasterEnricher(s, "SID", dry_run=False, delay=0).enrich([("P-1", prod(uid="c:p001:i01"))])
        self.assertEqual(cell(s, "OLD-1", "Product Name"), "")
        self.assertEqual(s.tabs["MASTER"][1], mrow("OLD-1"))

    def test_unknown_product_id_and_blank_product_id_are_skipped(self):
        s = svc([mrow("P-1")])
        rep = E.MasterEnricher(s, "SID", dry_run=False, delay=0).enrich(
            [("NOPE", prod(uid="c:p001:i01")), ("", prod(uid="c:p002:i01"))])
        self.assertEqual(rep["cells_written"], 0)
        self.assertEqual({x["reason"] for x in rep["skipped"]}, {"no_master_row", "no_product_id"})

    def test_duplicate_product_id_in_master_is_not_written(self):
        s = svc([mrow("P-1"), mrow("P-1")])
        rep = E.MasterEnricher(s, "SID", dry_run=False, delay=0).enrich([("P-1", prod(uid="c:p001:i01"))])
        self.assertTrue(rep["errors"])
        self.assertEqual(rep["cells_written"], 0)

    def test_header_without_expected_columns_is_refused(self):
        s = FakeGoogleService({"MASTER": [["Product ID", "Page"], ["P-1", "1"]]})
        with self.assertRaises(Exception) as ctx:
            E.MasterEnricher(s, "SID", dry_run=False, delay=0).enrich([("P-1", prod(uid="c:p001:i01"))])
        self.assertIn("lacks expected column", str(ctx.exception))

    def test_dry_run_plans_but_writes_nothing(self):
        s = svc([mrow("P-1")])
        rep = E.MasterEnricher(s, "SID", delay=0).enrich([("P-1", prod(uid="c:p001:i01"))])
        self.assertTrue(rep["dry_run"])
        self.assertGreater(rep["cells_written"], 0)
        self.assertFalse([c for c in s.calls if c[0] == "values.batchUpdate"])
        self.assertEqual(cell(s, "P-1", "Product Name"), "")

    def test_non_engine_record_is_refused(self):
        s = svc([mrow("P-1")])
        with self.assertRaises(TypeError):
            E.MasterEnricher(s, "SID", dry_run=False, delay=0).enrich([("P-1", {"product_name": "LEGACY OCR NAME"})])

    def test_transient_failure_is_retried_and_not_double_applied(self):
        s = svc([mrow("P-1")])
        s.fail_once = [("batchUpdate", TransientError("503"), True)]
        rep = E.MasterEnricher(s, "SID", dry_run=False, delay=0).enrich([("P-1", prod(uid="c:p001:i01"))])
        self.assertEqual(rep["errors"], [])
        self.assertEqual(cell(s, "P-1", "Product Name"), "Craft Dior Thunder")

    def test_real_google_service_needs_explicit_allow(self):
        class Real:
            __module__ = "googleapiclient.discovery"
        from app.unified_staging_adapter import LiveWritesRefused
        with self.assertRaises(LiveWritesRefused):
            E.MasterEnricher(Real(), "SID", dry_run=False)


if __name__ == "__main__":
    unittest.main()
