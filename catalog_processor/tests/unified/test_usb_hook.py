"""Step 18: USB hook tests. Fake legacy extractor + fake name runner + fake Google clients; no network, no real PDFs."""
import ast
import csv
import inspect
import os
import socket
import sys
import tempfile
import time
import unittest
from unittest import mock

import app.unified_usb_hook as H
from app.unified_record import UNIFIED_STAGING_COLUMNS as COLS
from tests.unified.test_staging_adapter import FakeDrive, FakeSheets

PDF = "Seron_Universal_Collection_demo.pdf"
CASE = {"UNIFIED_METADATA_ENABLED": "true"}


class Rec:                                    # stands in for NameRecord
    def __init__(self, d): self.d = d
    def to_dict(self): return self.d


def name_rec(rid, page, bbox, name, size="1200x1800mm", finish="Glossy", colour=None):
    return Rec(dict(record_id=rid, record_type="tile", page=page, bbox=bbox, status="verified", product_name=name,
                    size=size, flags=[], candidate_names=[], series_name=None, brand="Seron", thickness="9mm",
                    finish=finish, colour_variant=colour, method="Text", confidence=0.98, collection="Universal Collection",
                    collection_raw="Universal Collection", collection_source_page=2))


class Env:
    """A fake pen drive: legacy 'process_drive' writes images.csv + images/ the way process_pdf does."""
    def __init__(self, test, with_bbox=True, n=3, same_bytes=False):
        self.t = tempfile.TemporaryDirectory(); test.addCleanup(self.t.cleanup)
        self.root = self.t.name
        self.drive = os.path.join(self.root, "usb"); self.out = os.path.join(self.root, "output")
        os.makedirs(self.drive)
        self.pdf = os.path.join(self.drive, PDF); open(self.pdf, "wb").write(b"%PDF-fake")
        self.with_bbox, self.n, self.same = with_bbox, n, same_bytes
        self.legacy_calls = []

    def legacy(self, drive_path):
        self.legacy_calls.append(drive_path)
        d = os.path.join(self.out, os.path.splitext(PDF)[0]); os.makedirs(os.path.join(d, "images"), exist_ok=True)
        with open(os.path.join(d, "images.csv"), "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["page", "image_index", "filename", "width", "height"] + (["bbox_x0", "bbox_y0", "bbox_x1", "bbox_y1"] if self.with_bbox else []))
            for i in range(1, self.n + 1):
                fn = f"tile_{i}.png"
                open(os.path.join(d, "images", fn), "wb").write(b"same" if self.same else b"img-%d" % i)
                w.writerow([3, i, fn, 100, 100] + ([i * 100, 0, i * 100 + 90, 90] if self.with_bbox else []))
        return {"legacy": "result"}

    def names(self, pdf, profile, out_dir, pages=None, use_gemini=False, allow_full=False):
        return {"records": [name_rec(f"c:p003:t{i}", 3, [i * 100, 0, i * 100 + 90, 90], "ORACLE", colour=None)
                            for i in range(1, self.n + 1)]}

    def run(self, env=None, **kw):
        return H.process_drive_with_unified(self.drive, legacy=self.legacy, env=env if env is not None else CASE,
                                            find_pdfs=lambda d: [self.pdf], output_root=self.out, **kw)

    def reports(self):
        base = os.path.join(self.out, "_unified_staging")
        return sorted(os.listdir(base)) if os.path.isdir(base) else []


class FlagOff(unittest.TestCase):
    def test_default_and_false_values_are_pure_delegation(self):
        for env in ({}, {"UNIFIED_METADATA_ENABLED": "false"}, {"UNIFIED_METADATA_ENABLED": ""}, {"UNIFIED_METADATA_ENABLED": "0"}):
            e = Env(self)
            with mock.patch.object(H, "run_unified_staging", side_effect=AssertionError("hook must not run")):
                out = e.run(env=env)
            self.assertEqual(out, {"legacy": "result"})
            self.assertEqual(len(e.legacy_calls), 1)
            self.assertEqual(e.reports(), [])                     # nothing written anywhere

    def test_flag_and_dry_run_defaults(self):
        self.assertFalse(H.flag_enabled({})); self.assertTrue(H.dry_run_enabled({}))
        self.assertTrue(H.flag_enabled({"UNIFIED_METADATA_ENABLED": "TRUE"}))
        self.assertFalse(H.dry_run_enabled({"UNIFIED_METADATA_DRY_RUN": "false"}))
        self.assertTrue(H.dry_run_enabled({"UNIFIED_METADATA_DRY_RUN": "garbage"}))

    def test_legacy_exceptions_propagate_unchanged(self):
        def boom(_): raise RuntimeError("legacy failure")
        for env in ({}, CASE):
            with self.assertRaises(RuntimeError):
                H.process_drive_with_unified("x", legacy=boom, env=env)

    def test_usb_agent_wiring_is_a_single_gated_import(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "..", "usb_agent.py")).read()
        self.assertIn("from app.unified_usb_hook import process_drive_with_unified as process_drive", src)
        self.assertNotIn("\nfrom main_step6_complete import process_drive", src)
        tree = ast.parse(src)
        self.assertEqual([n.name for n in tree.body if isinstance(n, ast.FunctionDef)], ["get_removable_drives", "run_agent"])


class FlagOn(unittest.TestCase):
    def test_single_extraction_and_no_second_extractor(self):
        e = Env(self); out = e.run(name_runner=e.names)
        self.assertEqual(out, {"legacy": "result"})
        self.assertEqual(len(e.legacy_calls), 1)
        for n in ast.walk(ast.parse(inspect.getsource(H))):
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                self.assertFalse(any("image_extractor" in x for x in [getattr(n, "module", None) or ""] + [a.name for a in n.names]))
            if isinstance(n, ast.Name):
                self.assertNotIn(n.id, ("extract_pdf_images", "extract_images_from_pdf"))

    def test_fresh_records_are_enriched_and_staged_dry_run(self):
        e = Env(self); e.run(name_runner=e.names, product_id_fn=lambda pdf, idx: f"SERON-DEMO-{idx:04d}")
        run_dir = os.path.join(e.out, "_unified_staging", e.reports()[0])
        rows = list(csv.reader(open(os.path.join(run_dir, "staging_dryrun", "UNIFIED_STAGING.dryrun.csv"), encoding="utf-8")))
        self.assertEqual(rows[0], COLS); self.assertEqual(len(rows) - 1, 3)
        g = lambda r, c: r[COLS.index(c)]
        for r in rows[1:]:
            self.assertEqual(g(r, "Product Name"), "ORACLE"); self.assertEqual(g(r, "Brand"), "Seron")
            self.assertEqual(g(r, "Collection"), "Universal Collection")
            self.assertEqual(g(r, "Catalogue"), "Seron Universal Collection")
            self.assertEqual(g(r, "Drive Link Status"), "DRY_RUN_NOT_UPLOADED")
            self.assertEqual(g(r, "Product Code / SKU"), "SE-ORA-UN-1200X1800-GLO")

    def test_unified_id_product_id_and_sku_stay_separate_and_shared_sku_keeps_records(self):
        e = Env(self); e.run(name_runner=e.names, product_id_fn=lambda pdf, idx: f"SERON-DEMO-{idx:04d}")
        run_dir = os.path.join(e.out, "_unified_staging", e.reports()[0])
        import json
        cw = json.load(open(os.path.join(run_dir, "product_id_crosswalk.json")))
        self.assertEqual(len(cw), 3)
        self.assertEqual(len({c["sku"] for c in cw}), 1)                   # one SKU ...
        self.assertEqual(len({c["unified_id"] for c in cw}), 3)            # ... three separate image records
        self.assertEqual(len({c["product_id"] for c in cw}), 3)
        for c in cw:
            self.assertEqual(len({c["sku"], c["unified_id"], c["product_id"]}), 3)
            self.assertRegex(c["unified_id"], r"^seron_universal:p003:i0[1-3]$")
            self.assertRegex(c["product_id"], r"^SERON-DEMO-000[1-3]$")

    def test_no_geometry_means_no_guessed_names(self):
        e = Env(self, with_bbox=False); e.run(name_runner=e.names)
        run_dir = os.path.join(e.out, "_unified_staging", e.reports()[0])
        rows = list(csv.reader(open(os.path.join(run_dir, "staging_dryrun", "UNIFIED_STAGING.dryrun.csv"), encoding="utf-8")))
        for r in rows[1:]:
            self.assertEqual(r[COLS.index("Product Name")], "")
            self.assertEqual(r[COLS.index("Product Code / SKU")], "")
            self.assertEqual(r[COLS.index("Verification Status")], "needs_review")

    def test_stale_output_is_refused(self):
        e = Env(self); e.legacy(e.drive)
        d = os.path.join(e.out, os.path.splitext(PDF)[0], "images.csv")
        os.utime(d, (time.time() - 3600, time.time() - 3600))
        rep = H.run_unified_staging([e.pdf], e.out, time.time(), env=CASE, name_runner=e.names)
        self.assertIn("skipped:RuntimeError", rep["per_pdf"][PDF]["status"]); self.assertEqual(rep["records"], 0)

    def test_hook_failures_never_break_legacy(self):
        e = Env(self)
        with mock.patch.object(H, "run_unified_staging", side_effect=ValueError("hook bug")):
            self.assertEqual(e.run(), {"legacy": "result"})
        e2 = Env(self); rep = e2.run(name_runner=mock.Mock(side_effect=RuntimeError("names down")))
        self.assertEqual(rep, {"legacy": "result"})

    def test_profile_page_cap_is_reported_not_bypassed(self):
        e = Env(self)
        def capped(*a, **k): raise RuntimeError("PageLimitError: approved scope")
        rep = H.run_unified_staging([e.pdf], e.out, 0, env=CASE, name_runner=capped) if e.legacy(e.drive) else None
        self.assertTrue(rep["per_pdf"][PDF]["status"].startswith("metadata_skipped"))
        self.assertEqual(rep["records"], 3)                                # images still become (unnamed) records


class LiveExtractorEmitsGeometry(unittest.TestCase):
    """main_step6_complete cannot be imported here (cv2/fastapi/google libs are not installed), so the additive edit is
    checked statically: the tile record carries page_bbox and images.csv appends the four bbox columns LAST."""
    SRC = open(os.path.join(os.path.dirname(__file__), "..", "..", "main_step6_complete.py"), encoding="utf-8").read()

    def test_record_and_csv_changes_are_additive(self):
        tree = ast.parse(self.SRC)
        keys = [k.value for n in ast.walk(tree) if isinstance(n, ast.Dict) for k in n.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)]
        self.assertIn("page_bbox", keys)
        lists = [[e.value for e in n.elts if isinstance(e, ast.Constant)] for n in ast.walk(tree) if isinstance(n, ast.List)]
        hdr = [l for l in lists if l[:5] == ["page", "image_index", "filename", "width", "height"]]
        self.assertEqual(len(hdr), 1)
        self.assertEqual(hdr[0], ["page", "image_index", "filename", "width", "height", "bbox_x0", "bbox_y0", "bbox_x1", "bbox_y1"])

    def test_hook_reads_the_columns_the_live_extractor_writes(self):
        e = Env(self, with_bbox=True); e.legacy(e.drive)
        imgs = H.read_fresh_images(os.path.join(e.out, os.path.splitext(PDF)[0]), 0)
        self.assertTrue(all(len(i.bboxes) == 1 for i in imgs))
        e2 = Env(self, with_bbox=False); e2.legacy(e2.drive)           # region-recovered tiles: blank bbox -> no guess
        self.assertTrue(all(i.bboxes == [] for i in H.read_fresh_images(os.path.join(e2.out, os.path.splitext(PDF)[0]), 0)))


class StagingModes(unittest.TestCase):
    def test_dry_run_default_touches_no_client(self):
        e = Env(self); fs, fd = FakeSheets(), FakeDrive()
        e.run(name_runner=e.names, sheets_client=fs, drive_client=fd)       # clients passed but dry-run default
        self.assertEqual((fs.rows, fd.files, fd.calls, fs.calls), ([], [], [], []))

    def test_dry_run_false_without_clients_stays_dry(self):
        e = Env(self); e.legacy(e.drive)
        rep = H.run_unified_staging([e.pdf], e.out, 0, env={**CASE, "UNIFIED_METADATA_DRY_RUN": "false"}, name_runner=e.names)
        self.assertTrue(rep["dry_run"]); self.assertIn("stayed dry-run", rep["note"]); self.assertFalse(rep["google_writes"])

    def test_mock_live_staging_is_idempotent_and_keeps_shared_sku_rows(self):
        e = Env(self); fs, fd = FakeSheets(), FakeDrive(); e.legacy(e.drive)
        kw = dict(env={**CASE, "UNIFIED_METADATA_DRY_RUN": "false"}, name_runner=e.names, sheets_client=fs, drive_client=fd,
                  staging_sheet_id="stg", staging_folder_id="stgf", production_ids=["prod"])
        r1 = H.run_unified_staging([e.pdf], e.out, 0, **kw)
        self.assertFalse(r1["dry_run"]); self.assertEqual(len(fs.rows), 3)
        self.assertEqual(len({r[COLS.index("Product Code / SKU")] for r in fs.rows}), 1)
        self.assertEqual(len({r[0] for r in fs.rows}), 3)
        before = [list(r) for r in fs.rows]
        r2 = H.run_unified_staging([e.pdf], e.out, 0, **kw)                 # second run, new local run dir
        self.assertEqual(fs.rows, before); self.assertEqual(r2["staged"][0]["sheets"]["unchanged"], 3)
        self.assertEqual(r2["staged"][0]["sheets"]["inserted"], 0)
        self.assertNotEqual(r1["run_dir"], r2["run_dir"])
        self.assertEqual({c[0] for c in fd.calls}, {"find", "create"})        # create-only

    def test_no_network_and_no_google_modules(self):
        e = Env(self)
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network used")):
            e.run(name_runner=e.names)
        for m in ("googleapiclient", "app.google_services", "app.backend_sync", "app.gemini_service", "main_step6_complete"):
            self.assertNotIn(m, sys.modules, m)

    def test_unknown_catalogue_still_staged_without_invented_metadata(self):
        e = Env(self); e.legacy(e.drive)
        other = os.path.join(e.drive, "Other_Brand_2031.pdf"); open(other, "wb").write(b"x")
        d = os.path.join(e.out, "Other_Brand_2031"); os.makedirs(os.path.join(d, "images"))
        open(os.path.join(d, "images", "a.png"), "wb").write(b"zz")
        with open(os.path.join(d, "images.csv"), "w", newline="") as f:
            csv.writer(f).writerows([["page", "image_index", "filename", "width", "height"], [2, 1, "a.png", 10, 10]])
        rep = H.run_unified_staging([other], e.out, 0, env=dict(CASE, UNIFIED_GENERIC_READER="false"))
        self.assertEqual(rep["records"], 1)
        self.assertEqual(rep["per_pdf"]["Other_Brand_2031.pdf"]["status"], "no_profile_metadata_not_extracted")

    def test_an_unknown_catalogue_is_read_by_the_generic_reader_by_default(self):
        """No profile is no longer a reason to read nothing: the generic reader reads the page itself."""
        e = Env(self); e.legacy(e.drive)
        other = os.path.join(e.drive, "Other_Brand_2031.pdf"); open(other, "wb").write(b"x")
        d = os.path.join(e.out, "Other_Brand_2031"); os.makedirs(os.path.join(d, "images"))
        open(os.path.join(d, "images", "a.png"), "wb").write(b"zz")
        with open(os.path.join(d, "images.csv"), "w", newline="") as f:
            csv.writer(f).writerows([["page", "image_index", "filename", "width", "height"], [2, 1, "a.png", 10, 10]])
        rep = H.run_unified_staging([other], e.out, 0, env=CASE)
        self.assertEqual(rep["records"], 1)                                    # the picture still gets its row
        status = rep["per_pdf"]["Other_Brand_2031.pdf"]["status"]
        self.assertNotEqual(status, "no_profile_metadata_not_extracted")       # it was read, not skipped
        self.assertTrue(H.select_profile(other, env=CASE).get("generic"))


if __name__ == "__main__":
    unittest.main()
