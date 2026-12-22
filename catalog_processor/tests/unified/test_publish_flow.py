"""End-to-end through the REAL hook entry point with fakes at every Google/backend boundary (no network, no credentials).

Fake legacy = what main_step6_complete.process_drive leaves behind: images.csv + images/, a legacy MASTER row per tile
(text blank) and a call to the Drive-upload listener with the uploader's own response."""
import csv
import hashlib
import os
import socket
import types
import unittest
from unittest import mock

from app import unified_product_master as M
from app import unified_publish as PUB
from app.unified_drive_handoff import DriveResultCollector
from tests.unified.fakes_google import FakeGoogleService, forget_new_google_modules, legacy_master_header, master_row, prod
from tests.unified.test_usb_hook import CASE, Env

HEADER = legacy_master_header()
LIVE = dict(CASE, UNIFIED_METADATA_DRY_RUN="false")
LIVE_ENRICH = dict(LIVE, UNIFIED_MASTER_ENRICH="true")      # legacy-MASTER text enrichment is opt-in (default off)
SHEET = "TEST-SHEET-ID"


def file_id(i):
    return f"FILEID{i:010d}"


#: what the fake extractor "read" off the page; a test that needs a reading patches this module attribute
EXTRACTOR_NAME = ""


class LiveEnv(Env):
    """Adds the legacy side effects the hook relies on: MASTER rows and the upload listener."""

    def __init__(self, test, service, **kw):
        super().__init__(test, **kw)
        self.service = service
        self.module = types.SimpleNamespace(DRIVE_UPLOAD_LISTENER=None)
        self.extractor_name = EXTRACTOR_NAME   # what the extractor itself read for the tile (main_step6_complete fills this key)
        self.upload = True

    def legacy(self, drive_path):
        out = super().legacy(drive_path)
        d = os.path.join(self.out, os.path.splitext(os.path.basename(self.pdf))[0])
        for i in range(1, self.n + 1):
            fn = f"tile_{i}.png"
            pid = f"SERON-DEMO-{i:04d}"
            url = f"https://drive.google.com/file/d/{file_id(i)}/view"
            if not any(r and r[0] == pid for r in self.service.tabs["MASTER"][1:]):
                self.service.tabs["MASTER"].append(master_row(HEADER, **{
                    "Product ID": pid, "Brand": "Seron", "Catalog": "Cat", "PDF Name": os.path.basename(self.pdf),
                    "Page": "3", "Image Index": str(i), "Drive URL": url, "Image Filename": fn}))
            if self.upload and self.module.DRIVE_UPLOAD_LISTENER:
                image = {"path": os.path.join(d, "images", fn), "filename": fn, "page": 3, "image_index": i,
                         "image_type": "BASE", "product_name": self.extractor_name}
                self.module.DRIVE_UPLOAD_LISTENER(pid, image, {"id": file_id(i), "webViewLink": url})
        return out

    def go(self, env=LIVE, backend=None, **kw):
        kw.setdefault("name_runner", self.names)
        kw.setdefault("product_id_fn", lambda pdf, idx: f"SERON-DEMO-{idx:04d}")
        kw.setdefault("brand_fn", lambda pdf: "Seron")
        kw.setdefault("service_factory", lambda: self.service)
        kw.setdefault("spreadsheet_id", SHEET)
        kw.setdefault("backend_sync_fn", backend)
        return self.run(env=env, listener_module=self.module, **kw)


def new_service():
    return FakeGoogleService({"MASTER": [list(HEADER)], "BRANDS": [["Brand ID"], ["B-1"]], "SETTINGS": [["K"], ["v"]]})


def upm(service, tab=M.UPM_TAB_NAME):
    rows = service.tabs.get(tab, [])
    return [dict(zip(M.UPM_COLUMNS, r)) for r in rows[1:]]


def last_publish(env):
    import json
    base = os.path.join(env.out, "_unified_staging")
    run = sorted(os.listdir(base))[-1]
    with open(os.path.join(base, run, "publish_report.json"), encoding="utf-8") as fh:
        return json.load(fh)


class Backend:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def __call__(self, **kw):
        self.calls.append(kw)
        if self.fail:
            raise RuntimeError("backend down")
        return {"ok": True}


class NoNet(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(socket.socket, "connect", side_effect=AssertionError("network used"))
        p.start()
        self.addCleanup(p.stop)
        forget_new_google_modules(self)


class LiveFlow(NoNet):
    def test_full_chain_writes_every_destination_correctly(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        be = Backend()
        result = e.go(env=LIVE_ENRICH, backend=be)
        self.assertEqual(result, {"legacy": "result"})
        self.assertEqual(len(e.legacy_calls), 1)                                   # extraction ran exactly once
        # --- UNIFIED_PRODUCT_MASTER: created, header exact, one row per image
        self.assertEqual(svc.tabs[M.UPM_TAB_NAME][0], M.UPM_COLUMNS)
        rows = upm(svc)
        self.assertEqual(len(rows), 3)
        for r in rows:
            i = int(r["Product ID"].rsplit("-", 1)[1])
            self.assertEqual(int(r["Catalogue Page"]), 3)
            self.assertNotIn("Unified ID", r)
            self.assertNotIn("Image Index", r)
            self.assertEqual(r["Product ID"], f"SERON-DEMO-{i:04d}")
            self.assertEqual(r["Drive Link"], f"https://drive.google.com/file/d/{file_id(i)}/view")   # ITS OWN url
            self.assertEqual(r["Drive File ID"], file_id(i))
            self.assertEqual(r["Image File"], f"tile_{i}.png")
            self.assertEqual(r["Image SHA256"], hashlib.sha256(b"img-%d" % i).hexdigest())
            self.assertEqual(r["Product Name"], "ORACLE")
            self.assertEqual(r["Brand"], "Seron")
            self.assertEqual(r["Collection"], "Universal Collection")
            self.assertEqual(r["Method"], "Text")
            self.assertNotEqual(r["Product ID"], r["Product Code / SKU"])
        # --- MASTER: text cells filled, schema + everything else untouched
        self.assertEqual(svc.tabs["MASTER"][0], HEADER)
        self.assertEqual(len(HEADER), 47)
        for row in svc.tabs["MASTER"][1:]:
            d = dict(zip(HEADER, row))
            self.assertEqual(d["Product Name"], "ORACLE")
            self.assertTrue(d["Drive URL"].startswith("https://drive.google.com/file/d/FILEID"))
            self.assertEqual(d["Resolved Finish"], "UNKNOWN")                       # resolution columns untouched
        self.assertEqual(svc.tabs["BRANDS"], [["Brand ID"], ["B-1"]])
        self.assertEqual(svc.tabs["SETTINGS"], [["K"], ["v"]])
        # --- backend: legacy productCode, engine text, extractor's tile type
        self.assertEqual(sorted(c["product_code"] for c in be.calls), [f"SERON-DEMO-{i:04d}" for i in (1, 2, 3)])
        self.assertTrue(all(c["product_name"] == "ORACLE" and c["image_type"] == "BASE" and c["brand"] == "Seron"
                            for c in be.calls))
        rep = last_publish(e)
        self.assertTrue(rep["live_writes"])
        self.assertEqual(rep["drive_links"], {"UPLOADED": 3})
        self.assertEqual(self.module_listener_restored(e), None)

    def module_listener_restored(self, e):
        return e.module.DRIVE_UPLOAD_LISTENER

    def test_rerun_creates_no_duplicates_and_changes_nothing(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        e.go(env=LIVE_ENRICH, backend=Backend())
        snap = {k: [list(r) for r in v] for k, v in svc.tabs.items()}
        # second run of the same catalogue: legacy re-uploads (replace-by-name) -> same file ids, same data
        e.go(env=LIVE_ENRICH, backend=Backend())
        for tab in snap:
            self.assertEqual(len(svc.tabs[tab]), len(snap[tab]), tab)
            if tab != M.UPM_TAB_NAME:
                self.assertEqual(svc.tabs[tab], snap[tab], tab)
        self.assertEqual([M.comparable(r) for r in svc.tabs[M.UPM_TAB_NAME][1:]],
                         [M.comparable(r) for r in snap[M.UPM_TAB_NAME][1:]])
        rep = last_publish(e)
        self.assertEqual((rep["unified_product_master"]["inserted"], rep["unified_product_master"]["updated"]), (0, 0))
        self.assertEqual(rep["master_enrichment"]["cells_written"], 0)

    def test_rerun_that_skips_uploads_keeps_the_drive_links(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        e.go(backend=Backend())
        links = [r["Drive Link"] for r in upm(svc)]
        e.upload = False                                   # legacy skipped every tile: no listener calls this run
        be = Backend()
        e.go(backend=be)
        self.assertEqual([r["Drive Link"] for r in upm(svc)], links)
        self.assertEqual(len(upm(svc)), 3)
        rep = last_publish(e)
        self.assertEqual(rep["drive_links"], {"LINKED_FROM_MASTER": 3})             # recovered by strict read-back
        self.assertEqual(be.calls, [])                                              # no tile type known -> no backend rewrite

    def test_configured_worksheet_name_is_used_and_default_is_not_created(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        e.go(env=dict(LIVE, UNIFIED_PRODUCT_MASTER_WORKSHEET="PM_FINAL"))
        self.assertEqual(len(upm(svc, "PM_FINAL")), 3)
        self.assertNotIn(M.UPM_TAB_NAME, svc.tabs)

    def test_protected_or_invalid_worksheet_name_stops_all_sheet_writes(self):
        for bad in ("MASTER", "brands", "bad!name", "a/b"):
            svc = new_service()
            before = {k: [list(r) for r in v] for k, v in svc.tabs.items()}
            e = LiveEnv(self, svc)
            result = e.go(env=dict(LIVE, UNIFIED_PRODUCT_MASTER_WORKSHEET=bad))
            self.assertEqual(result, {"legacy": "result"})
            self.assertEqual({k: v for k, v in svc.tabs.items() if k != "MASTER"},
                             {k: v for k, v in before.items() if k != "MASTER"}, bad)
            self.assertEqual([c for c in svc.calls if c[0] in ("batchUpdate", "values.batchUpdate", "values.append")], [], bad)
            self.assertIn("error", last_publish(e)["worksheet"], bad)

    def test_incompatible_existing_worksheet_is_reported_and_not_written(self):
        svc = new_service()
        svc.tabs[M.UPM_TAB_NAME] = [["Some", "Other", "Header"], ["x", "y", "z"]]
        e = LiveEnv(self, svc)
        e.go(env=dict(LIVE, UNIFIED_STOP_ON_OLD_SHEET_LAYOUT="false"))          # writer-level refusal (the run-level stop is tested elsewhere)
        self.assertEqual(svc.tabs[M.UPM_TAB_NAME], [["Some", "Other", "Header"], ["x", "y", "z"]])
        rep = last_publish(e)["unified_product_master"]
        self.assertFalse(rep["written"])
        self.assertEqual(rep["schema"], "incompatible")

    def test_a_failing_backend_does_not_stop_the_sheet_writes(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        self.assertEqual(e.go(backend=Backend(fail=True)), {"legacy": "result"})
        self.assertEqual(len(upm(svc)), 3)
        self.assertEqual(last_publish(e)["backend_resync"]["failed"], 3)

    def test_auth_failure_never_breaks_the_legacy_result(self):
        svc = new_service()
        e = LiveEnv(self, svc)

        def boom():
            raise RuntimeError("no credentials")
        self.assertEqual(e.go(service_factory=boom), {"legacy": "result"})
        self.assertEqual(svc.tabs.get(M.UPM_TAB_NAME), None)
        self.assertIn("error", last_publish(e)["auth"])

    def test_listener_is_restored_even_if_legacy_raises(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        sentinel = object()
        e.module.DRIVE_UPLOAD_LISTENER = sentinel

        def boom(_):
            raise RuntimeError("legacy failure")
        import app.unified_usb_hook as H
        with self.assertRaises(RuntimeError):
            H.process_drive_with_unified("x", legacy=boom, env=LIVE, listener_module=e.module)
        self.assertIs(e.module.DRIVE_UPLOAD_LISTENER, sentinel)


class DryRunDefault(NoNet):
    def test_default_dry_run_builds_no_client_and_writes_nothing(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        factory = mock.Mock(side_effect=AssertionError("service must not be built in dry-run"))
        backend = Backend()
        e.go(env=CASE, service_factory=factory, backend=backend)
        factory.assert_not_called()
        self.assertEqual(backend.calls, [])
        self.assertNotIn(M.UPM_TAB_NAME, svc.tabs)
        rep = last_publish(e)
        self.assertFalse(rep["live_writes"])
        self.assertEqual(rep["unified_product_master"]["inserted"], 3)             # planned only
        self.assertEqual(rep["unified_product_master"]["dry_run"], True)

    def test_live_requested_without_spreadsheet_id_stays_dry(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        e.go(spreadsheet_id="")
        self.assertNotIn(M.UPM_TAB_NAME, svc.tabs)
        self.assertFalse(last_publish(e)["live_writes"])


if __name__ == "__main__":
    unittest.main()
