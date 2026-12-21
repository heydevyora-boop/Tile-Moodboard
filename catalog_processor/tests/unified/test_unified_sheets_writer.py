"""UnifiedSheetsWriter + SheetsApiClient over a Google-API-shaped FAKE service. No network, no real Google call."""
import socket
import unittest
from unittest import mock

from app import unified_product_master as M
from app import unified_sheets_writer as W
from app.unified_drive_handoff import DriveResult, LINKED_FROM_COLLECTOR
from app.unified_staging_adapter import LiveWritesRefused, PermanentStagingError, SchemaError
from app.unified_staging_writer import StagingTargetError
from tests.unified.fakes_google import FakeGoogleService, TransientError, forget_new_google_modules, prod

SID = "TEST-SHEET-ID"
LEGACY = {
    "MASTER": [["Product ID", "Product Name", "Drive URL"], ["P-1", "LEGACY NAME", "https://x/file/d/AAAAAAAAAAAA/view"]],
    "BRANDS": [["Brand ID", "Brand Name"], ["B-1", "Seron"]],
    "CATALOGS": [["Catalog ID"], ["C-1"]],
    "SETTINGS": [["K", "V"], ["a", "b"]],
}


def drive_for(i):
    fid = f"FILEID{i:010d}"
    return DriveResult(status=LINKED_FROM_COLLECTOR, url=f"https://drive.google.com/file/d/{fid}/view", file_id=fid)


def batch(n=3):
    # several images may share one SKU (SKU is never an identity), so every record carries the same one
    prods = [prod(uid=f"cat:p{i:03d}:i01", content=f"img-{i}".encode()) for i in range(1, n + 1)]
    ids = {p.unified_id: f"SERON-CARV-{i:04d}" for i, p in enumerate(prods, 1)}
    drv = {p.unified_id: drive_for(i) for i, p in enumerate(prods, 1)}
    return prods, ids, drv


def new_writer(service=None, **kw):
    svc = service or FakeGoogleService({**LEGACY, M.UPM_TAB_NAME: []})
    client = W.SheetsApiClient(svc, SID)
    return svc, W.UnifiedSheetsWriter(client, dry_run=kw.pop("dry_run", False), spreadsheet_id=SID,
                                      production_ids=kw.pop("production_ids", ["PROD-SHEET-ID"]),
                                      retries=kw.pop("retries", 3), delay=0, **kw)


class NoNetwork(unittest.TestCase):
    def setUp(self):
        self._p = mock.patch.object(socket.socket, "connect", side_effect=AssertionError("network used"))
        self._p.start()
        self.addCleanup(self._p.stop)
        forget_new_google_modules(self)


class TabCreation(NoNetwork):
    def test_check_only_by_default(self):
        svc = FakeGoogleService(LEGACY)
        plan = W.ensure_unified_tab(svc, SID)
        self.assertEqual((plan["action"], plan["created"]), ("create", False))
        self.assertNotIn("batchUpdate", [c[0] for c in svc.calls])
        self.assertNotIn(M.UPM_TAB_NAME, svc.tabs)

    def test_create_adds_only_the_new_tab(self):
        svc = FakeGoogleService(LEGACY)
        before = {k: [list(r) for r in v] for k, v in svc.tabs.items()}
        plan = W.ensure_unified_tab(svc, SID, create=True)
        self.assertTrue(plan["created"])
        self.assertEqual(svc.tabs[M.UPM_TAB_NAME], [])
        self.assertEqual({k: v for k, v in svc.tabs.items() if k != M.UPM_TAB_NAME}, before)
        reqs = [c for c in svc.calls if c[0] == "batchUpdate"]
        self.assertEqual(len(reqs), 1)
        r = reqs[0][1]["requests"]
        self.assertEqual(len(r), 1)
        self.assertEqual(list(r[0]), ["addSheet"])
        self.assertEqual(r[0]["addSheet"]["properties"]["gridProperties"]["columnCount"], len(M.UPM_COLUMNS))

    def test_existing_tab_is_never_recreated(self):
        svc = FakeGoogleService({**LEGACY, M.UPM_TAB_NAME: []})
        plan = W.ensure_unified_tab(svc, SID, create=True)
        self.assertEqual((plan["action"], plan["created"]), ("none", False))
        self.assertNotIn("batchUpdate", [c[0] for c in svc.calls])

    def test_real_google_service_needs_explicit_allow(self):
        class FakeReal:
            __module__ = "googleapiclient.discovery"
        with self.assertRaises(LiveWritesRefused):
            W.ensure_unified_tab(FakeReal(), SID, create=True)  # refused before any call is made


class ClientSafety(NoNetwork):
    def test_protected_tabs_cannot_be_addressed(self):
        svc = FakeGoogleService(LEGACY)
        for tab in ("MASTER", "BRANDS", "CATALOGS", "SETTINGS", "UNIFIED_STAGING", "master", "Brands"):
            with self.assertRaises(PermanentStagingError, msg=tab):
                W.SheetsApiClient(svc, SID, tab)
        W.SheetsApiClient(svc, SID, "MY_CONFIGURED_TAB")           # an operator-chosen new name is fine

    def test_header_row_is_never_overwritten_by_update_row(self):
        c = W.SheetsApiClient(FakeGoogleService({M.UPM_TAB_NAME: []}), SID)
        with self.assertRaises(PermanentStagingError):
            c.update_row(1, ["x"])

    def test_live_mode_refuses_production_id_and_real_clients(self):
        svc = FakeGoogleService({M.UPM_TAB_NAME: []})
        with self.assertRaises(StagingTargetError):
            W.UnifiedSheetsWriter(W.SheetsApiClient(svc, "PROD"), dry_run=False, spreadsheet_id="PROD",
                                  production_ids=["PROD"])
        with self.assertRaises(StagingTargetError):
            W.UnifiedSheetsWriter(W.SheetsApiClient(svc, SID), dry_run=False, spreadsheet_id="",
                                  production_ids=["PROD"])

        class Real:
            __module__ = "googleapiclient.discovery"
        with self.assertRaises(LiveWritesRefused):
            W.UnifiedSheetsWriter(Real(), dry_run=False, spreadsheet_id=SID, production_ids=[])

    def test_default_is_dry_run_and_needs_no_client(self):
        w = W.UnifiedSheetsWriter()
        prods, ids, drv = batch(2)
        rep = w.upsert(prods, product_ids=ids, drive_results=drv)
        self.assertTrue(rep["dry_run"])
        self.assertEqual((rep["inserted"], rep["rejected"]), (2, []))


class Upsert(NoNetwork):
    def test_first_run_writes_header_and_rows_once(self):
        svc, w = new_writer()
        prods, ids, drv = batch(3)
        rep = w.upsert(prods, product_ids=ids, drive_results=drv, extracted_at="t1")
        self.assertEqual((rep["inserted"], rep["updated"], rep["unchanged"], rep["errors"]), (3, 0, 0, []))
        tab = svc.tabs[M.UPM_TAB_NAME]
        self.assertEqual(tab[0], M.UPM_COLUMNS)
        self.assertEqual(len(tab), 4)
        self.assertEqual([c for c in svc.calls if c[0] == "values.append"].__len__(), 1)    # one batched append
        self.assertTrue(all(len(r) == len(M.UPM_COLUMNS) for r in tab[1:]))

    def test_rows_carry_their_own_drive_url_and_hash(self):
        svc, w = new_writer()
        prods, ids, drv = batch(3)
        w.upsert(prods, product_ids=ids, drive_results=drv)
        for r, p in zip(svc.tabs[M.UPM_TAB_NAME][1:], prods):
            self.assertEqual(r[M.IDX["Unified ID"]], p.unified_id)
            self.assertEqual(r[M.IDX["Image SHA256"]], p.image_sha256)
            self.assertEqual(r[M.IDX["Drive Link"]], drv[p.unified_id].url)
            self.assertEqual(r[M.IDX["Drive File ID"]], drv[p.unified_id].file_id)
            self.assertEqual(r[M.IDX["Product ID"]], ids[p.unified_id])
            self.assertEqual(r[M.IDX["Image File"]], p.image_file)

    def test_rerun_is_idempotent_even_with_new_timestamp(self):
        svc, w = new_writer()
        prods, ids, drv = batch(3)
        w.upsert(prods, product_ids=ids, drive_results=drv, extracted_at="t1")
        snapshot = [list(r) for r in svc.tabs[M.UPM_TAB_NAME]]
        rep = w.upsert(prods, product_ids=ids, drive_results=drv, extracted_at="t2-later")
        self.assertEqual((rep["inserted"], rep["updated"], rep["unchanged"]), (0, 0, 3))
        self.assertEqual(svc.tabs[M.UPM_TAB_NAME], snapshot)               # not even the timestamp moved
        self.assertEqual(len([c for c in svc.calls if c[0] == "values.append"]), 1)

    def test_changed_image_hash_updates_in_place_without_a_new_row(self):
        svc, w = new_writer()
        prods, ids, drv = batch(3)
        w.upsert(prods, product_ids=ids, drive_results=drv, extracted_at="t1")
        changed = [prod(uid=prods[1].unified_id, content=b"re-extracted bytes")]
        rep = w.upsert(changed, product_ids=ids, drive_results=drv, extracted_at="t2")
        self.assertEqual((rep["inserted"], rep["updated"], rep["unchanged"]), (0, 1, 0))
        self.assertEqual(len(svc.tabs[M.UPM_TAB_NAME]), 4)
        self.assertEqual(svc.tabs[M.UPM_TAB_NAME][2][M.IDX["Image SHA256"]], changed[0].image_sha256)
        self.assertEqual(svc.tabs[M.UPM_TAB_NAME][2][M.IDX["Extraction Timestamp"]], "t2")

    def test_same_batch_duplicate_ids_collapse_or_reject(self):
        svc, w = new_writer()
        prods, ids, drv = batch(1)
        rep = w.upsert([prods[0], prods[0]], product_ids=ids, drive_results=drv)
        self.assertEqual(rep["inserted"], 1)
        conflicting = prod(uid=prods[0].unified_id, content=b"different")
        svc2, w2 = new_writer()
        rep2 = w2.upsert([prods[0], conflicting], product_ids=ids, drive_results=drv)
        self.assertEqual(rep2["inserted"], 0)
        self.assertIn("different content", rep2["rejected"][0]["reasons"][0])
        self.assertEqual(svc2.tabs[M.UPM_TAB_NAME], [])

    def test_sheet_with_duplicate_ids_is_refused_not_repaired(self):
        svc, w = new_writer()
        prods, ids, drv = batch(1)
        w.upsert(prods, product_ids=ids, drive_results=drv)
        svc.tabs[M.UPM_TAB_NAME].append(list(svc.tabs[M.UPM_TAB_NAME][1]))
        before = [list(r) for r in svc.tabs[M.UPM_TAB_NAME]]
        with self.assertRaises(SchemaError):
            w.upsert(prods, product_ids=ids, drive_results=drv)
        self.assertEqual(svc.tabs[M.UPM_TAB_NAME], before)

    def test_foreign_header_is_refused(self):
        svc = FakeGoogleService({M.UPM_TAB_NAME: [["a", "b"]]})
        _, w = new_writer(svc)
        with self.assertRaises(SchemaError):
            w.upsert(batch(1)[0])
        self.assertEqual(svc.tabs[M.UPM_TAB_NAME], [["a", "b"]])

    def test_dry_run_with_client_reads_but_never_writes(self):
        svc, w = new_writer(dry_run=True)
        prods, ids, drv = batch(2)
        rep = w.upsert(prods, product_ids=ids, drive_results=drv)
        self.assertEqual((rep["dry_run"], rep["inserted"]), (True, 2))
        self.assertEqual(svc.tabs[M.UPM_TAB_NAME], [])
        self.assertFalse({"values.append", "values.update"} & {c[0] for c in svc.calls})


class RetriesAndUncertainFailures(NoNetwork):
    def test_transient_failure_that_landed_is_not_duplicated(self):
        svc, w = new_writer()
        svc.fail_once = [("append", TransientError("503"), True)]
        prods, ids, drv = batch(3)
        rep = w.upsert(prods, product_ids=ids, drive_results=drv)
        self.assertEqual(rep["errors"], [])
        self.assertEqual(len(svc.tabs[M.UPM_TAB_NAME]), 4)        # header + 3, no double write

    def test_transient_failure_that_did_not_land_is_retried(self):
        svc, w = new_writer()
        svc.fail_once = [("append", TransientError("503"), False)]
        prods, ids, drv = batch(2)
        rep = w.upsert(prods, product_ids=ids, drive_results=drv)
        self.assertEqual(rep["errors"], [])
        self.assertEqual(len(svc.tabs[M.UPM_TAB_NAME]), 3)

    def test_permanent_failure_is_reported_and_not_retried(self):
        svc, w = new_writer()
        svc.fail_once = [("append", ValueError("403 forbidden"), False)]
        prods, ids, drv = batch(2)
        rep = w.upsert(prods, product_ids=ids, drive_results=drv)
        self.assertEqual(len(rep["errors"]), 2)
        self.assertEqual(rep["errors"][0]["kind"], "PermanentStagingError")
        self.assertEqual(len([c for c in svc.calls if c[0] == "values.append"]), 1)


class LegacyTabsUntouched(NoNetwork):
    def test_whole_flow_leaves_every_other_tab_identical_and_writes_only_to_the_new_tab(self):
        svc = FakeGoogleService(LEGACY)
        before = {k: [list(r) for r in v] for k, v in svc.tabs.items()}
        W.ensure_unified_tab(svc, SID, create=True)
        _, w = new_writer(svc)
        prods, ids, drv = batch(3)
        w.upsert(prods, product_ids=ids, drive_results=drv)
        w.upsert(prods, product_ids=ids, drive_results=drv)
        for tab, rows in before.items():
            self.assertEqual(svc.tabs[tab], rows, f"{tab} was modified")
        written = {c[1] for c in svc.calls if c[0] in ("values.append", "values.update")}
        self.assertEqual(written, {M.UPM_TAB_NAME})
        read = {c[1] for c in svc.calls if c[0] == "values.get"}
        self.assertEqual(read, {M.UPM_TAB_NAME})                   # the writer never even READS MASTER

    def test_legacy_master_47_column_schema_is_not_changed_by_this_feature(self):
        import pathlib
        src = pathlib.Path("app/google_services.py").read_text(encoding="utf-8")
        self.assertNotIn("UNIFIED_PRODUCT_MASTER", src)
        self.assertNotIn("unified_product_master", src)


if __name__ == "__main__":
    unittest.main()
