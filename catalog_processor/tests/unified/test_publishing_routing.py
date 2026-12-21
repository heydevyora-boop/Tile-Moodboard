"""Regression tests for "CRITICAL FINAL FIX -- UNIFIED PRODUCT MASTER PUBLISHING ROUTING".

The failure: running ``process_drive_with_unified`` on a pen-drive folder produced rows ONLY in the legacy MASTER tab, never
created UNIFIED_PRODUCT_MASTER, and a "dry-run" still uploaded to Drive / wrote MASTER / synced the backend.

Everything below goes through the REAL hook entry point with fakes at every external boundary (no network, no credentials)."""
import contextlib
import io
import json
import os
import re
import sys
import types
import unittest

from app import unified_dry_run as DR
from app import unified_product_master as M
from app import unified_publish as PUB
from app import unified_usb_hook as H
from tests.unified.fakes_google import legacy_master_header, master_row
from tests.unified.test_publish_flow import (LIVE, LIVE_ENRICH, SHEET, Backend, LiveEnv, NoNet, last_publish, new_service,
                                              upm)
from tests.unified.test_usb_hook import CASE, PDF, Env

PDF_SPACE = "Seron_Universal_Collection_demo .pdf"           # the real-world "NAME .pdf" (space before the extension)


def run_captured(fn, *a, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            out = fn(*a, **kw)
        except BaseException as exc:  # noqa: BLE001
            return exc, buf.getvalue()
    return out, buf.getvalue()


class FakeLegacyModule(types.SimpleNamespace):
    """Stands in for main_step6_complete: the SAME boundary names, resolved at call time like persist_tile does.
    Every 'real' boundary records into ``external`` -- a dry-run must leave it empty."""

    def __init__(self):
        super().__init__(DRIVE_UPLOAD_LISTENER=None, external=[])
        ext = self.external

        def real(name, ret=None):
            def _f(*a, **k):
                ext.append(name)
                return ret
            return _f
        self.get_drive_service = real("get_drive_service", object())
        self.get_sheets_service = real("get_sheets_service", object())
        self.ensure_master_workbook = real("ensure_master_workbook")
        self.get_or_create_folder = real("get_or_create_folder", "FOLDER")
        self.append_brand = real("append_brand", True)
        self.append_catalog = real("append_catalog", True)
        self.append_product = real("append_product", True)
        self.sync_master_product_to_backend = real("sync_master_product_to_backend", {"ok": True})
        self.preflight_internal_sync = lambda *a, **k: (ext.append("preflight_internal_sync"), (True, "x"))[1]
        self.mark_processed = real("mark_processed")
        self.upload_file = lambda *a, **k: (ext.append("upload_file"), {"id": "FILEID0000001", "webViewLink":
                                            "https://drive.google.com/file/d/FILEID0000001/view"})[1]


class DryRunEnv(Env):
    """Env whose legacy run goes through the fake legacy module's boundaries, like persist_tile does."""

    def __init__(self, test, **kw):
        super().__init__(test, **kw)
        self.mod = FakeLegacyModule()
        self.pids = lambda i: f"SERON-DEMO-{i:04d}"

    def legacy(self, drive_path):
        out = super().legacy(drive_path)
        m = self.mod
        drive, sheets = m.get_drive_service(), m.get_sheets_service()
        m.preflight_internal_sync()
        m.ensure_master_workbook(sheets)
        m.get_or_create_folder(drive, "Seron")
        m.append_brand(sheets, "Seron")
        m.append_catalog(sheets, "Cat")
        d = os.path.join(self.out, os.path.splitext(os.path.basename(self.pdf))[0].strip(), "images")
        for i in range(1, self.n + 1):
            fn = f"tile_{i}.png"
            image = {"path": os.path.join(d, fn), "filename": fn, "page": 3, "image_index": i, "image_type": "BASE"}
            up = m.upload_file(drive, image["path"], "FOLDER")
            if m.DRIVE_UPLOAD_LISTENER:
                m.DRIVE_UPLOAD_LISTENER(self.pids(i), image, up)
            m.append_product(sheets, product_id=self.pids(i), drive_url=up.get("webViewLink", ""), product_name="")
            m.sync_master_product_to_backend(product_code=self.pids(i))
            m.mark_processed(fn)
        return out

    def go(self, env=CASE, **kw):
        kw.setdefault("name_runner", self.names)
        kw.setdefault("product_id_fn", lambda pdf, idx: self.pids(idx))
        kw.setdefault("brand_fn", lambda pdf: "Seron")
        kw.setdefault("spreadsheet_id", SHEET)
        return self.run(env=env, listener_module=self.mod, **kw)


def read_run(env):
    base = os.path.join(env.out, "_unified_staging")
    run = os.path.join(base, sorted(os.listdir(base))[-1])
    return run, json.load(open(os.path.join(run, "publish_report.json"), encoding="utf-8"))


class TrueDryRun(NoNet):
    def test_dry_run_performs_zero_external_writes_through_the_real_entry_point(self):
        e = DryRunEnv(self)
        originals = {n: getattr(e.mod, n) for n in DR.LEGACY_NAMES}
        result, log = run_captured(e.go)
        self.assertEqual(result, {"legacy": "result"})
        self.assertEqual(e.mod.external, [], "a dry-run reached a real external boundary")
        for n, f in originals.items():                                  # boundaries are restored afterwards
            self.assertIs(getattr(e.mod, n), f, n)
        self.assertIsNone(e.mod.DRIVE_UPLOAD_LISTENER)

    def test_dry_run_writes_the_preview_files_with_exact_55_columns_and_no_invented_drive_url(self):
        e = DryRunEnv(self)
        run_captured(e.go)
        run, rep = read_run(e)
        self.assertEqual(rep["publish_status"], "DRY_RUN")
        self.assertFalse(rep["live_writes"])
        preview = rep["preview_files"]
        for key in ("preview", "manifest", "validation_report"):
            self.assertTrue(os.path.exists(preview[key]), key)
        self.assertTrue(preview["preview"].endswith((".xlsx", ".csv")))
        if preview["preview"].endswith(".xlsx"):
            from openpyxl import load_workbook
            ws = load_workbook(preview["preview"]).active
            rows = list(ws.iter_rows(values_only=True))
            self.assertEqual(list(rows[0]), M.UPM_COLUMNS)
            self.assertEqual(len(rows[0]), len(M.UPM_COLUMNS))
            self.assertEqual(len(rows) - 1, 3)
            d = dict(zip(M.UPM_COLUMNS, rows[1]))
            self.assertEqual(d["Product Name"], "ORACLE")                       # engine text only
            self.assertFalse(d["Drive Link"])                                   # NEVER a fake URL
            self.assertEqual(d["Drive Link Status"], "DRY_RUN_PLANNED")
        man = json.load(open(preview["manifest"], encoding="utf-8"))
        self.assertEqual((man["uploaded"], man["planned"]), (0, 3))
        self.assertTrue(all(i["status"] == "DRY_RUN_PLANNED" and i["drive_url"] is None for i in man["items"]))
        self.assertIn("Rows prepared: **3**", open(preview["validation_report"], encoding="utf-8").read())

    def test_dry_run_blocks_any_stray_google_use(self):
        e = DryRunEnv(self)

        def sneaky(drive_path):
            e.mod.get_drive_service().files().create()          # a boundary the recorder does not know about
        run_captured(H.process_drive_with_unified, e.drive, legacy=sneaky, env=CASE, listener_module=e.mod,
                     find_pdfs=lambda d: [], output_root=e.out)
        with self.assertRaises(DR.DryRunViolation):
            with DR.dry_run_boundaries(e.mod, DR.DryRunRecorder()):
                e.mod.get_sheets_service().spreadsheets()

    def test_dry_run_is_the_default_and_says_so(self):
        e = DryRunEnv(self)
        _out, log = run_captured(e.go, env=CASE)                 # no UNIFIED_METADATA_DRY_RUN at all
        self.assertIn("Mode: DRY_RUN", log)
        self.assertIn("UNIFIED_METADATA_DRY_RUN=false", log)      # tells the user how to go live
        self.assertEqual(e.mod.external, [])

    def test_log_lines_are_computed_from_the_run_not_hardcoded(self):
        e = DryRunEnv(self, n=4)
        _o, log = run_captured(e.go)
        for want in ("Unified workflow started", "Image extraction completed: 4 image(s)",
                     "UME metadata extraction completed", "Metadata association completed: 4 record(s)",
                     "SKU generation completed:", "Drive upload status: DRY_RUN (planned=4, uploaded=0)",
                     "Unified rows prepared: 4", "Legacy MASTER writes for unified records: text_writes=0",
                     "Unified Product Master publish status: DRY_RUN", "Target worksheet: UNIFIED_PRODUCT_MASTER",
                     "Target spreadsheet: existing GOOGLE_SHEET_ID"):
            self.assertIn(want, log)
        e3 = DryRunEnv(self, n=2)
        _o, log3 = run_captured(e3.go)
        self.assertIn("Unified rows prepared: 2", log3)


class LiveRouting(NoNet):
    def test_live_run_publishes_to_unified_tab_in_the_existing_spreadsheet_and_legacy_master_gets_no_text(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        result, log = run_captured(e.go, backend=Backend())
        self.assertEqual(result, {"legacy": "result"})
        # the unified tab exists, was created inside the EXISTING spreadsheet, and holds the engine text
        rows = upm(svc)
        self.assertEqual(len(rows), 3)
        self.assertEqual({r["Product Name"] for r in rows}, {"ORACLE"})
        self.assertTrue(all(r["Drive Link"].startswith("https://drive.google.com/file/d/FILEID") for r in rows))
        self.assertEqual(svc.tabs[M.UPM_TAB_NAME][0], M.UPM_COLUMNS)
        self.assertFalse([c for c in svc.calls if c[0] == "SPREADSHEET_CREATE"])
        adds = [c for c in svc.calls if c[0] == "batchUpdate" and "addSheet" in json.dumps(c[1])]
        self.assertEqual(len(adds), 1)                                           # exactly one new tab
        # legacy MASTER: compatibility rows only -- the engine's text was NOT copied in
        hdr = svc.tabs["MASTER"][0]
        for row in svc.tabs["MASTER"][1:]:
            d = dict(zip(hdr, row))
            self.assertEqual(d["Product Name"], "")
            self.assertTrue(d["Drive URL"])
        rep = last_publish(e)
        self.assertEqual(rep["master_enrichment"], {"enabled": False, "text_writes": 0,
                                                    "reason": f"{PUB.ENV_MASTER_ENRICH} is not true: product text goes only to the unified tab"})
        self.assertEqual(rep["publish_status"], "SUCCESS")
        self.assertIn("Unified Product Master publish status: SUCCESS", log)
        self.assertIn("Legacy MASTER writes for unified records: text_writes=0", log)
        self.assertEqual(rep["spreadsheet"]["creates_spreadsheet"], False)

    def test_master_text_enrichment_is_opt_in_only(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        e.go(env=LIVE_ENRICH, backend=Backend())
        hdr = svc.tabs["MASTER"][0]
        self.assertTrue(all(dict(zip(hdr, r))["Product Name"] == "ORACLE" for r in svc.tabs["MASTER"][1:]))
        self.assertTrue(PUB.master_enrich_enabled({"UNIFIED_MASTER_ENRICH": "true"}))
        self.assertFalse(PUB.master_enrich_enabled({}))
        self.assertFalse(PUB.master_enrich_enabled({"UNIFIED_MASTER_ENRICH": "no"}))

    def test_repeat_run_creates_no_duplicates(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        e.go(backend=Backend())
        e.go(backend=Backend())
        self.assertEqual(len(upm(svc)), 3)
        up = last_publish(e)["unified_product_master"]
        self.assertEqual((up["inserted"], up["updated"], up["unchanged"]), (0, 0, 3))
        self.assertEqual(last_publish(e)["publish_status"], "SUCCESS")

    def test_existing_unified_tab_is_reused_not_recreated(self):
        svc = new_service()
        svc.tabs[M.UPM_TAB_NAME] = [list(M.UPM_COLUMNS)]
        e = LiveEnv(self, svc)
        e.go(backend=Backend())
        adds = [c for c in svc.calls if c[0] == "batchUpdate" and "addSheet" in json.dumps(c[1])]
        self.assertEqual(adds, [])
        self.assertEqual(len(upm(svc)), 3)

    def test_publishing_failure_is_reported_separately_from_a_successful_upload(self):
        svc = new_service()
        e = LiveEnv(self, svc)

        def boom():
            raise RuntimeError("no credentials")
        _o, log = run_captured(e.go, service_factory=boom)
        rep = last_publish(e)
        self.assertEqual(rep["publish_status"], "FAILED")
        self.assertIn("Unified Product Master publish status: FAILED", log)
        self.assertNotIn("publish status: SUCCESS", log)

    def test_live_publish_status_is_derived_from_the_writers_own_counts(self):
        f = PUB.live_publish_status
        self.assertEqual(f({"unified_product_master": {"inserted": 3, "updated": 0, "unchanged": 0, "errors": [], "rejected": []}}, 3), "SUCCESS")
        self.assertEqual(f({"unified_product_master": {"inserted": 0, "updated": 0, "unchanged": 3, "errors": [], "rejected": []}}, 3), "SUCCESS")
        self.assertEqual(f({"unified_product_master": {"inserted": 2, "errors": [{"e": 1}], "rejected": []}}, 3), "PARTIAL")
        self.assertEqual(f({"unified_product_master": {"inserted": 2, "errors": [], "rejected": []}}, 3), "PARTIAL")
        self.assertEqual(f({"unified_product_master": {"inserted": 0, "errors": [{"e": 1}], "rejected": []}}, 3), "FAILED")
        self.assertEqual(f({"unified_product_master": {"error": "x"}}, 3), "FAILED")
        self.assertEqual(f({"unified_product_master": {"written": False}}, 3), "FAILED")
        self.assertEqual(f({}, 3), "FAILED")
        self.assertEqual(f({"unified_product_master": {"inserted": 0, "unchanged": 0, "errors": [], "rejected": []}}, 0), "NOTHING_TO_PUBLISH")

    def test_missing_spreadsheet_id_is_not_configured_and_writes_nothing(self):
        svc = new_service()
        e = LiveEnv(self, svc)
        run_captured(e.go, spreadsheet_id="")
        self.assertEqual(last_publish(e)["publish_status"], "NOT_CONFIGURED")
        self.assertNotIn(M.UPM_TAB_NAME, svc.tabs)                         # no tab, no rows, no replacement spreadsheet
        self.assertEqual(svc.tabs["BRANDS"], [["Brand ID"], ["B-1"]])
        self.assertFalse([c for c in svc.calls if c[0] in ("SPREADSHEET_CREATE", "batchUpdate")])


class Routing(NoNet):
    def test_disabled_flag_says_so_and_is_pure_delegation(self):
        e = DryRunEnv(self)
        out, log = run_captured(H.process_drive_with_unified, e.drive, legacy=e.legacy, env={}, listener_module=e.mod,
                                find_pdfs=lambda d: [e.pdf], output_root=e.out)
        self.assertEqual(out, {"legacy": "result"})
        self.assertIn("DISABLED", log)
        self.assertIn("UNIFIED_METADATA_ENABLED=true", log)
        self.assertEqual(e.reports(), [])

    def test_unsupported_catalogue_keeps_images_and_gets_no_invented_metadata(self):
        e = DryRunEnv(self)
        other = os.path.join(e.drive, "Other_Brand_2031.pdf")
        open(other, "wb").close()
        d = os.path.join(e.out, "Other_Brand_2031"); os.makedirs(os.path.join(d, "images"))
        with open(os.path.join(d, "images.csv"), "w", newline="") as fh:
            fh.write("page,image_index,filename,width,height\n1,1,t1.png,100,100\n")
        open(os.path.join(d, "images", "t1.png"), "wb").write(b"zz")
        e.pdf = other
        _o, log = run_captured(e.go)
        _run, rep = read_run(e)
        self.assertIn("catalogue(s) had a profile", log)
        # the unified rows exist but carry no catalogue text for the unsupported PDF
        self.assertEqual(rep["publish_status"], "DRY_RUN")
        self.assertEqual(rep["unified_product_master"]["submitted"], 1)

    def test_trailing_space_pdf_name_uses_the_stripped_catalogue_directory(self):
        e = DryRunEnv(self)
        spaced = os.path.join(e.drive, PDF_SPACE)
        os.replace(e.pdf, spaced)
        e.pdf = spaced
        out, log = run_captured(e.go)
        self.assertEqual(out, {"legacy": "result"})
        self.assertIn("Image extraction completed: 3 image(s)", log)
        self.assertIn("Unified rows prepared: 3", log)

    def test_interrupted_legacy_run_still_publishes_what_finished_then_reraises(self):
        e = DryRunEnv(self)
        orig = e.legacy

        def interrupted(drive_path):
            orig(drive_path)
            raise KeyboardInterrupt()
        out, log = run_captured(H.process_drive_with_unified, e.drive, legacy=interrupted, env=CASE,
                                listener_module=e.mod, find_pdfs=lambda d: [e.pdf], output_root=e.out,
                                name_runner=e.names, product_id_fn=lambda p, i: e.pids(i), brand_fn=lambda p: "Seron",
                                spreadsheet_id=SHEET)
        self.assertIsInstance(out, KeyboardInterrupt)              # the interruption is NOT swallowed
        self.assertIn("legacy run ended early", log)
        _run, rep = read_run(e)
        self.assertEqual(rep["unified_product_master"]["submitted"], 3)
        self.assertEqual(e.mod.external, [])
        self.assertIsNone(e.mod.DRIVE_UPLOAD_LISTENER)

    def test_dry_run_boundary_names_exist_in_the_real_legacy_module(self):
        """Static (no import, so it also runs where cv2/Google libs are absent): every boundary the dry-run replaces is a
        real top-level name of main_step6_complete. A rename would silently bypass the guard -- this fails instead."""
        import ast
        path = os.path.join(os.path.dirname(__file__), "..", "..", "main_step6_complete.py")
        tree = ast.parse(open(path, encoding="utf-8").read())
        names = set()
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names.add(n.name)
            elif isinstance(n, ast.ImportFrom):
                names.update(a.asname or a.name for a in n.names)
        for n in DR.LEGACY_NAMES:
            self.assertIn(n, names, f"main_step6_complete.{n} was renamed: the dry-run guard would be bypassed")

    def test_the_catalogue_directory_fix_is_in_process_drive(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "..", "main_step6_complete.py"), encoding="utf-8").read()
        self.assertIn("/ pdf.stem.strip()", src)

    def test_no_legacy_master_writer_is_reachable_from_the_unified_modules(self):
        """The unified code never calls the legacy MASTER writer; only the untouched legacy persist_tile does."""
        base = os.path.join(os.path.dirname(__file__), "..", "..", "app")
        for name in sorted(os.listdir(base)):
            if name.startswith("unified_") and name.endswith(".py"):
                text = open(os.path.join(base, name), encoding="utf-8").read()
                self.assertNotRegex(text, r"\bappend_product\s*\(", name) if name != "unified_dry_run.py" else None


if __name__ == "__main__":
    unittest.main()
