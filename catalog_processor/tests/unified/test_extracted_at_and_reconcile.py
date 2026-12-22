"""Targeted fix: (1) the new LAST column "Extracted At" (Asia/Kolkata), and (2) the Drive <-> metadata <-> sheet reconciliation.

Nothing here weakens an existing guarantee: the 34 existing columns keep their text and order, validation still rejects a record
without a printed Product Name, SKU-less rows are still published, and nothing is ever written outside UNIFIED_PRODUCT_MASTER.
"""
import json
import os
import re
import unittest
from unittest import mock

from app import unified_product_master as M
from app import unified_sheets_writer as W
from app.unified_reconcile import format_report, reconcile
from tests.unified.fakes_google import FakeGoogleService, prod
from tests.unified.test_incremental_publish import PerTile
from tests.unified.test_publish_flow import upm
from tests.unified.test_unified_sheets_writer import LEGACY, NoNetwork, SID, batch, new_writer
from tests.unified.test_usb_hook import name_rec

IST_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+05:30$")
STAMP = IDX = M.IDX["Extracted At"]


class Schema(unittest.TestCase):
    def test_extracted_at_is_the_35th_and_last_column_and_the_other_34_are_untouched(self):
        self.assertEqual(len(M.UPM_COLUMNS), 35)
        self.assertEqual(M.UPM_COLUMNS[-1], "Extracted At")
        self.assertEqual(M.UPM_COLUMNS[:34], M.PREVIOUS_COLUMNS)
        self.assertEqual(M.PREVIOUS_COLUMNS[0], "Product ID")
        self.assertEqual(M.PREVIOUS_COLUMNS[-1], "Colour")

    def test_timestamp_is_iso8601_in_asia_kolkata(self):
        s = M.now_ist()
        self.assertRegex(s, IST_RE)
        self.assertEqual(M.IST.utcoffset(None).total_seconds(), 5.5 * 3600)

    def test_a_malformed_timestamp_is_not_written(self):
        row = M.build_row(prod(), product_id="SERON-CARV-0001")
        self.assertEqual(M.validate_row(row), [])
        row[M.FULL_IDX["Extracted At"]] = "22/12/2026 14:38"
        self.assertTrue(any("Extracted At" in p for p in M.validate_row(row)))

    def test_the_timestamp_never_makes_a_row_look_changed(self):
        a = M.project_row(M.build_row(prod(), product_id="P1"))
        b = list(a)
        b[STAMP] = "2031-01-01T00:00:00+05:30"
        self.assertEqual(M.comparable(a), M.comparable(b))
        self.assertEqual(M.comparable(a[:34]), M.comparable(a))          # a row from before the column existed is not "different"


class Timestamps(NoNetwork):
    def test_every_inserted_row_gets_its_own_ist_timestamp_in_the_last_column(self):
        prods, ids, drv = batch(3)
        svc, w = new_writer()
        w.client.set_header(M.UPM_COLUMNS)
        stamps = iter(["2026-12-22T14:38:25+05:30", "2026-12-22T14:38:26+05:30", "2026-12-22T14:38:27+05:30"])
        with mock.patch.object(W, "now_ist", side_effect=lambda: next(stamps)):
            rep = w.upsert(prods, product_ids=ids, drive_results=drv)
        self.assertEqual(rep["inserted"], 3)
        rows = svc.tabs[M.UPM_TAB_NAME][1:]
        self.assertEqual([r[STAMP] for r in rows], ["2026-12-22T14:38:25+05:30", "2026-12-22T14:38:26+05:30",
                                                    "2026-12-22T14:38:27+05:30"])
        self.assertTrue(all(len(r) == 35 for r in rows))

    def test_a_rerun_does_not_duplicate_or_restamp(self):
        prods, ids, drv = batch(2)
        svc, w = new_writer()
        w.client.set_header(M.UPM_COLUMNS)
        w.upsert(prods, product_ids=ids, drive_results=drv)
        before = [list(r) for r in svc.tabs[M.UPM_TAB_NAME]]
        rep = w.upsert(prods, product_ids=ids, drive_results=drv)
        self.assertEqual((rep["inserted"], rep["updated"], rep["unchanged"]), (0, 0, 2))
        self.assertEqual(svc.tabs[M.UPM_TAB_NAME], before)

    def test_an_update_keeps_the_original_extraction_time(self):
        prods, ids, drv = batch(1)
        svc, w = new_writer()
        w.client.set_header(M.UPM_COLUMNS)
        with mock.patch.object(W, "now_ist", return_value="2026-12-22T10:00:00+05:30"):
            w.upsert(prods, product_ids=ids, drive_results=drv)
        changed = [prod(uid=prods[0].unified_id, content=b"img-1", finish="Glossy")]          # the metadata changes
        with mock.patch.object(W, "now_ist", return_value="2027-01-05T09:00:00+05:30"):
            rep = w.upsert(changed, product_ids=ids, drive_results=drv)
        self.assertEqual(rep["updated"], 1)
        row = svc.tabs[M.UPM_TAB_NAME][1]
        self.assertEqual(row[M.IDX["Finish"]], "Glossy")
        self.assertEqual(row[STAMP], "2026-12-22T10:00:00+05:30")

    def test_an_empty_timestamp_cell_is_filled_on_update_only_when_blank(self):
        prods, ids, drv = batch(1)
        svc, w = new_writer()
        w.client.set_header(M.UPM_COLUMNS)
        w.upsert(prods, product_ids=ids, drive_results=drv)
        svc.tabs[M.UPM_TAB_NAME][1][STAMP] = ""
        changed = [prod(uid=prods[0].unified_id, content=b"img-1", finish="Glossy")]
        with mock.patch.object(W, "now_ist", return_value="2027-01-05T09:00:00+05:30"):
            w.upsert(changed, product_ids=ids, drive_results=drv)
        self.assertEqual(svc.tabs[M.UPM_TAB_NAME][1][STAMP], "2027-01-05T09:00:00+05:30")


class UpgradeFrom34(NoNetwork):
    def tab34(self):
        prods, ids, drv = batch(2)
        old = []
        for p in prods:
            r = M.project_row(M.build_row(p, product_id=ids[p.unified_id], drive=drv[p.unified_id]))[:34]
            old.append(r)
        return prods, ids, drv, [list(M.PREVIOUS_COLUMNS)] + old

    def test_the_existing_34_column_tab_gets_exactly_one_new_header_cell(self):
        prods, ids, drv, tab = self.tab34()
        svc = FakeGoogleService({**LEGACY, M.UPM_TAB_NAME: tab})
        before_rows = [list(r) for r in tab[1:]]
        res = W.upgrade_header(svc, SID, M.UPM_TAB_NAME)
        self.assertEqual(res["header"], "upgraded")
        t = svc.tabs[M.UPM_TAB_NAME]
        self.assertEqual(t[0], list(M.UPM_COLUMNS))
        self.assertEqual(t[0][:34], M.PREVIOUS_COLUMNS)
        self.assertEqual(t[1:], before_rows)                                   # no data row changed
        self.assertEqual(svc.tabs["MASTER"], LEGACY["MASTER"])                 # no other tab touched
        self.assertEqual([c for c in svc.calls if c[0] == "values.update"], [("values.update", M.UPM_TAB_NAME, "AI1")])

    def test_check_reports_upgradable_not_incompatible(self):
        _p, _i, _d, tab = self.tab34()
        svc = FakeGoogleService({**LEGACY, M.UPM_TAB_NAME: tab})
        self.assertEqual(W.check_worksheet(svc, SID, M.UPM_TAB_NAME)["state"], "upgradable")

    def test_writer_upgrades_then_appends_without_touching_historical_rows(self):
        prods, ids, drv, tab = self.tab34()
        svc = FakeGoogleService({**LEGACY, M.UPM_TAB_NAME: tab})
        old_rows = [list(r) for r in tab[1:]]
        _s, w = new_writer(svc)
        new = prod(uid="cat:p009:i01", content=b"new-img")
        rep = w.upsert(prods + [new], product_ids={**ids, new.unified_id: "SERON-CARV-0009"},
                       drive_results={**drv, new.unified_id: drv[prods[0].unified_id]})
        self.assertEqual((rep["inserted"], rep["updated"], rep["unchanged"]), (1, 0, 2))
        t = svc.tabs[M.UPM_TAB_NAME]
        self.assertEqual(t[0], list(M.UPM_COLUMNS))
        self.assertEqual(t[1:3], old_rows)                                     # historical rows: same cells, no timestamp invented
        self.assertRegex(t[3][STAMP], IST_RE)

    def test_a_different_header_is_still_refused(self):
        svc = FakeGoogleService({**LEGACY, M.UPM_TAB_NAME: [list(M.UPM_COLUMNS)[:-2]]})
        self.assertEqual(W.check_worksheet(svc, SID, M.UPM_TAB_NAME)["state"], "incompatible")
        self.assertEqual(W.upgrade_header(svc, SID, M.UPM_TAB_NAME)["header"], "not_upgraded")


class NothingValidIsLost(NoNetwork):
    def test_a_row_with_a_withheld_sku_is_still_published(self):
        p = prod(uid="cat:p011:i01", sku=None, status="withheld")
        svc, w = new_writer()
        w.client.set_header(M.UPM_COLUMNS)
        rep = w.upsert([p], product_ids={p.unified_id: "SERON-LAGO-0011"})
        self.assertEqual((rep["inserted"], rep["rejected"]), (1, []))
        row = svc.tabs[M.UPM_TAB_NAME][1]
        self.assertEqual(row[M.IDX["Product Name"]], "Craft Dior Thunder")
        self.assertEqual(row[M.IDX["Product Code / SKU"]], "")

    def test_a_record_without_a_printed_name_is_still_rejected_and_names_page_and_image(self):
        p = prod(uid="cat:p003:i01", product_name=None, verification_status="needs_review")
        svc, w = new_writer()
        w.client.set_header(M.UPM_COLUMNS)
        rep = w.upsert([p], product_ids={p.unified_id: "SERON-X-0003"})
        self.assertEqual(rep["inserted"], 0)
        self.assertEqual(len(svc.tabs[M.UPM_TAB_NAME]), 1)                     # header only
        rej = rep["rejected"][0]
        self.assertEqual(rej["record"], p.unified_id)                          # the id the log must print (it printed None before)
        self.assertEqual(rej["page"], 1)
        self.assertTrue(any("Product Name" in r for r in rej["reasons"]))


class Reconcile(unittest.TestCase):
    def out(self, page, status, name=None, **kw):
        return dict(page=page, image_file=f"p{page}.webp", product_id=f"X-{page}", drive=True, status=status,
                    product_name=name, reasons=kw.pop("reasons", []), **kw)

    def recs(self, *pairs):
        return [{"page": p, "product_name": n, "status": "verified"} for p, n in pairs]

    def test_complete_when_every_upload_has_a_row_and_every_product_an_image(self):
        rep = reconcile("a.pdf", [self.out(7, "written", "Decora Imaza")], self.recs((7, "Decora Imaza")))
        self.assertEqual((rep["status"], rep["approved_drive_uploads"], rep["rows_published"]), ("COMPLETE", 1, 1))

    def test_an_upload_without_a_row_makes_it_incomplete_with_the_reason(self):
        rep = reconcile("a.pdf", [self.out(11, "held", reasons=["missing mandatory 'Product Name'"], best_overlap=0.31)],
                        self.recs((11, "Lagos Decor")))
        self.assertEqual(rep["status"], "INCOMPLETE")
        self.assertEqual(rep["unmatched_drive_uploads"][0]["best_overlap"], 0.31)
        self.assertIn("none carries this name", rep["unmatched_metadata_records"][0]["why"])
        text = "\n".join(format_report(rep))
        self.assertIn("UPLOAD WITHOUT ROW p11", text)
        self.assertIn("PRODUCT WITHOUT ROW p11 'Lagos Decor'", text)

    def test_a_printed_product_whose_image_was_never_approved_is_reported(self):
        rep = reconcile("a.pdf", [self.out(7, "written", "Decora Imaza")], self.recs((7, "Decora Imaza"), (11, "Lagos Decor")))
        self.assertEqual(rep["status"], "INCOMPLETE")
        self.assertEqual(rep["unmatched_metadata_records"][0]["product_name"], "Lagos Decor")
        self.assertIn("no approved image", rep["unmatched_metadata_records"][0]["why"])

    def test_unreadable_names_never_count_as_complete(self):
        rep = reconcile("a.pdf", [self.out(7, "written", "Decora Imaza")], None)
        self.assertEqual(rep["status"], "INCOMPLETE")
        self.assertIn("not read", "\n".join(format_report(rep)))

    def test_needs_review_records_do_not_count_as_printed_products(self):
        recs = [{"page": 3, "product_name": "Guess", "status": "needs_review"}]
        self.assertEqual(reconcile("a.pdf", [], recs)["printed_products_found"], 0)


class StreamerReconciliation(PerTile):
    """Real per-tile path: tile 2 has no overlapping name record; a printed product ('Lagos Decor') has no approved image."""

    # the parent's tile-count tests assume a different name set; they stay covered in test_incremental_publish.py
    test_every_tile_is_written_immediately_and_nothing_is_written_twice = None
    test_sku_written_tile_by_tile_survives_the_end_of_pdf_backfill = None
    test_the_tab_and_its_header_exist_before_the_first_tile = None

    def names(self, pdf, profile, out_dir, pages=None, use_gemini=False, allow_full=False):
        pg = 3 if str(pdf).endswith("one.pdf") else 4
        recs = [name_rec(f"c:p{pg:03d}:t1", pg, [100, 0, 190, 90], "ORACLE")]
        recs.append(name_rec(f"c:p{pg + 8:03d}:t1", pg + 8, [100, 0, 190, 90], "Lagos Decor"))
        return {"records": recs}

    def test_reconciliation_reports_the_printed_product_whose_image_was_never_approved(self):
        """Every uploaded picture now has a row (tile 2 with an empty name), so nothing is 'without a row'. The catalogue is
        still INCOMPLETE: a product the catalogue prints ('Lagos Decor') has no approved image."""
        _res, log = self.go()
        rows = upm(self.svc)
        self.assertEqual(len(rows), 4)                                          # both tiles of both catalogues
        self.assertEqual(sorted(r["Product Name"] for r in rows), ["", "", "ORACLE", "ORACLE"])
        self.assertIn("reconciliation", log)
        self.assertIn("INCOMPLETE", log)
        self.assertNotIn("UPLOAD WITHOUT ROW", log)
        self.assertIn("PRODUCT WITHOUT ROW p11 'Lagos Decor'", log)
        self.assertNotIn("COMPLETE |", log.replace("INCOMPLETE |", ""))
        reports = []
        for root, _d, files in os.walk(os.path.join(self.out, "_unified_staging")):
            if "reconciliation.json" in files:
                reports.append(json.load(open(os.path.join(root, "reconciliation.json"), encoding="utf-8")))
        self.assertEqual(len(reports), 2)
        for rep in reports:
            self.assertEqual((rep["approved_drive_uploads"], rep["rows_published"], rep["rows_rejected_or_held"]), (2, 2, 0))
        for row in upm(self.svc):
            self.assertRegex(row["Extracted At"], IST_RE)

    def test_a_clean_catalogue_is_reported_complete(self):
        self.names = lambda pdf, profile, out_dir, pages=None, use_gemini=False, allow_full=False: {"records": [
            name_rec(f"c:p{(3 if str(pdf).endswith('one.pdf') else 4):03d}:t{i}", 3 if str(pdf).endswith("one.pdf") else 4,
                     [i * 100, 0, i * 100 + 90, 90], f"Name {i}") for i in (1, 2)]}
        _res, log = self.go()
        self.assertEqual(len(upm(self.svc)), 4)
        self.assertEqual(log.count("reconciliation"), 2)
        self.assertNotIn("INCOMPLETE", log)
        self.assertNotIn("WITHOUT ROW", log)


if __name__ == "__main__":
    unittest.main()


class NoApprovedImages(unittest.TestCase):
    """A catalogue whose profile is recognised but whose images were all rejected / already registered must not be reported
    as 'no profile' (that sent the user looking in the wrong place), nor trigger the 'pages not processed' warning."""

    def test_status_names_the_real_situation(self):
        import tempfile
        from app import unified_usb_hook as H
        with tempfile.TemporaryDirectory() as d:
            for profile, want in (({"catalog_id": "x", "catalogue_name": "X"}, "profile_found_no_approved_images"),
                                  (None, "no_profile_metadata_not_extracted")):
                with mock.patch.object(H, "select_profile", return_value=profile), \
                        mock.patch("app.unified_bbox_recovery.recover_missing_bboxes", return_value={}), \
                        mock.patch.object(H, "log_page_scope") as logged:
                    r = H.build_pdf_records(os.path.join(d, "a.pdf"), d, 0.0, run_dir=d, image_provider=lambda p: ([], d))
                self.assertEqual(r["status"], want)
                self.assertEqual(r["records"] if "records" in r else len(r["products"]), 0)
                logged.assert_called_once()

    def test_no_pages_not_processed_warning_when_nothing_was_attempted(self):
        import contextlib
        import io
        from app import unified_usb_hook as H
        scope = {"pdf_pages": 21, "profile_cap": 5, "full_mode": True, "effective_limit": "unlimited", "cap_overridden": True,
                 "over_cap": True, "pages_processed": 0, "pages_skipped": list(range(1, 22)), "complete": False,
                 "status": "profile_found_no_approved_images"}
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            H.log_page_scope("a.pdf", scope)
        self.assertNotIn("WARNING", buf.getvalue())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            H.log_page_scope("a.pdf", dict(scope, status="metadata_extracted"))
        self.assertIn("WARNING", buf.getvalue())
