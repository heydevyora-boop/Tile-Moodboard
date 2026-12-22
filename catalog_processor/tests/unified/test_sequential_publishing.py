"""Product-wise, real-time sequential publishing on the command-line route (run_catalog / run_all_catalogs):

    product 1: extract -> Drive upload -> row in UNIFIED_PRODUCT_MASTER -> confirmed   THEN
    product 2: ... (never "upload everything, publish everything at the end")

Same contract the USB route (run_folder / --pipeline) already proves in test_incremental_publish.PerTile."""
import os
import re
import unittest
from unittest import mock

from app import unified_orchestrator as ORCH
from app import unified_product_master as M
from tests.unified.fakes_google import TransientError
from tests.unified.test_cross_entry_points import DRY, FakeCli, LIVE, NoNet, SHEET, fake_recover, name_rec, new_service, quiet, upm
from tests.unified.test_cross_entry_points import PDF
import tempfile

IST = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+05:30$")


class Cli(FakeCli):
    """FakeCli that logs, at every Drive upload and every per-product sheet write, how many rows the sheet holds right then."""

    def __init__(self, *a, svc=None, **k):
        super().__init__(*a, **k)
        self.svc, self.timeline, self.uploads = svc, [], 0

    def _drive_upload_file(self, file_path, folder_id, drive_service=None, force_unique_name=False):
        self.uploads += 1
        self.timeline.append(("upload", len(upm(self.svc)), os.path.basename(str(file_path))))
        return super()._drive_upload_file(file_path, folder_id, drive_service, force_unique_name)


class Sequential(NoNet):
    def run_cli(self, n=3, fail=None, names=None):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        root = d.name
        drive = os.path.join(root, "usb"); os.makedirs(drive)
        pdf_path = os.path.join(drive, PDF); open(pdf_path, "wb").close()
        out = os.path.join(root, "output")
        svc = new_service()
        if fail:
            svc.fail_once.extend(fail)
        fake = Cli(os.path.join(root, "reg"), os.path.splitext(PDF)[0], n=n, svc=svc)
        os.makedirs(fake.root)
        runner = names or (lambda pdf, profile, out_dir, pages=None, use_gemini=False, allow_full=False: {"records": [
            name_rec(f"c:p003:t{i}", 3, [i * 100, 0, i * 100 + 90, 90], f"Product {i}") for i in range(1, n + 1)]})
        with mock.patch("app.unified_bbox_recovery.recover_missing_bboxes", fake_recover):
            res, log = quiet(ORCH.process_catalog_with_unified, pdf_path, out, legacy=fake.process_catalog, boundary_module=fake,
                             env=LIVE, name_runner=runner, spreadsheet_id=SHEET, service_factory=lambda: svc)
        return svc, fake, log, res

    def test_the_next_product_is_not_uploaded_before_the_previous_row_is_in_the_sheet(self):
        svc, fake, log, _res = self.run_cli(n=3)
        # at the moment product i is uploaded, the sheet already holds the i-1 rows of the earlier products
        self.assertEqual([t[1] for t in fake.timeline if t[0] == "upload"], [0, 1, 2])
        self.assertEqual(len(upm(svc)), 3)
        self.assertEqual(log.count("-> UNIFIED_PRODUCT_MASTER written"), 3)
        self.assertIn("per-tile publishing ON", log)
        self.assertIn("published one by one", log)
        self.assertNotIn("Unified rows prepared", log)                 # no end-of-PDF bulk publish stage ran

    def test_each_row_has_its_own_drive_url_product_id_and_ist_timestamp(self):
        svc, fake, _log, _res = self.run_cli(n=3)
        rows = upm(svc)
        self.assertEqual([r["Product Name"] for r in rows], ["Product 1", "Product 2", "Product 3"])
        for i, r in enumerate(rows, 1):
            self.assertEqual(r["Drive Link"], f"https://drive.google.com/file/d/CLIFILE{i:03d}00000/view")
            self.assertEqual(r["Product ID"], f"SERON-CLI-{i:04d}")
            self.assertRegex(r["Extracted At"], IST)
        self.assertEqual(len(upm(svc)), len({r["Product ID"] for r in rows}))        # no duplicate rows

    def test_a_publish_that_fails_is_retried_at_the_end_without_uploading_again(self):
        class Denied(Exception):
            status_code = 403                                                          # permanent: not retried in place
        svc, fake, log, _res = self.run_cli(n=3, fail=[("append", Denied("denied"), False)])
        self.assertIn("NOT written", log)                                              # reported, not silently skipped
        self.assertEqual(fake.uploads, 3)                                              # nothing uploaded twice
        rows = upm(svc)
        self.assertEqual(sorted(r["Product ID"] for r in rows), ["SERON-CLI-0001", "SERON-CLI-0002", "SERON-CLI-0003"])
        self.assertEqual(len(rows), 3)                                                 # no duplicates after the retry
        self.assertTrue(all(r["Drive Link"].startswith("https://drive.google.com/file/d/CLIFILE") for r in rows))

    def test_a_transient_error_after_the_write_landed_does_not_duplicate_the_row(self):
        svc, fake, log, _res = self.run_cli(n=3, fail=[("append", TransientError("503"), True)])
        self.assertEqual(len(upm(svc)), 3)
        self.assertEqual(len({r["Product ID"] for r in upm(svc)}), 3)
        self.assertEqual(fake.uploads, 3)

    def test_an_unnamed_product_is_held_back_but_the_run_continues_to_the_next(self):
        def runner(pdf, profile, out_dir, pages=None, use_gemini=False, allow_full=False):
            return {"records": [name_rec("c:p003:t1", 3, [100, 0, 190, 90], "Product 1"),
                                name_rec("c:p003:t3", 3, [300, 0, 390, 90], "Product 3")]}      # product 2 has no printed name
        svc, fake, log, _res = self.run_cli(n=3, names=runner)
        rows = {r["Product Name"]: r for r in upm(svc)}
        self.assertEqual(sorted(rows), ["GUESSED-NAME", "Product 1", "Product 3"])   # product 2 keeps the extractor's reading
        for engine in ("Product 1", "Product 3"):
            self.assertNotEqual(rows[engine]["Method"], "extractor")                 # the engine's own reading is untouched
            self.assertEqual(rows[engine]["Verification Status"], "verified")
        self.assertEqual(rows["GUESSED-NAME"]["Method"], "extractor")                # and is marked as the extractor's
        self.assertEqual(rows["GUESSED-NAME"]["Verification Status"], "needs_review")
        self.assertEqual(fake.uploads, 3)

    def unnamed_runner(self):
        def runner(pdf, profile, out_dir, pages=None, use_gemini=False, allow_full=False):
            return {"records": [name_rec("c:p003:t1", 3, [100, 0, 190, 90], "Product 1"),
                                name_rec("c:p003:t3", 3, [300, 0, 390, 90], "Product 3")]}
        return runner

    def test_a_product_no_one_can_name_still_gets_its_row_with_an_empty_name(self):
        """Nothing is invented and nothing disappears: the picture is in Drive, so its row is in the sheet with the Product
        Name column honestly empty and the flag saying why."""
        with mock.patch("app.unified_extractor_names.usable_name", return_value=None):   # the extractor read nothing usable
            svc, fake, log, _res = self.run_cli(n=3, names=self.unnamed_runner())
        rows = upm(svc)
        self.assertEqual(sorted(r["Product Name"] for r in rows), ["", "Product 1", "Product 3"])
        blank = [r for r in rows if not r["Product Name"]][0]
        self.assertIn("product_name_not_printed", str(blank["Flags"]))
        self.assertTrue(str(blank["Drive Link"]).startswith("https://drive.google.com/"))
        self.assertEqual(str(blank["Product Code / SKU"]).strip(), "")                   # no SKU without a name
        self.assertEqual(fake.uploads, 3)

    def test_the_switch_holds_a_nameless_row_back_again(self):
        with mock.patch("app.unified_extractor_names.usable_name", return_value=None), \
             mock.patch.dict(LIVE, {"UNIFIED_ROWS_WITHOUT_NAME": "false"}):
            svc, fake, log, _res = self.run_cli(n=3, names=self.unnamed_runner())
        self.assertEqual([r["Product Name"] for r in upm(svc)], ["Product 1", "Product 3"])
        self.assertIn("HELD BACK", log)
        self.assertIn("UPLOAD WITHOUT ROW", log)                                         # reconciliation names it
        self.assertEqual(fake.uploads, 3)

    def test_dry_run_still_publishes_nothing(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        drive = os.path.join(d.name, "usb"); os.makedirs(drive)
        pdf_path = os.path.join(drive, PDF); open(pdf_path, "wb").close()
        fake = Cli(os.path.join(d.name, "reg"), os.path.splitext(PDF)[0], n=2, svc=new_service())
        os.makedirs(fake.root)
        def forbid():
            raise AssertionError("dry-run built a Google client")
        with mock.patch("app.unified_bbox_recovery.recover_missing_bboxes", fake_recover):
            _res, log = quiet(ORCH.process_catalog_with_unified, pdf_path, os.path.join(d.name, "out"), legacy=fake.process_catalog,
                              boundary_module=fake, env=DRY, name_runner=lambda *a, **k: {"records": []},
                              spreadsheet_id=SHEET, service_factory=forbid)
        self.assertNotIn("per-tile publishing ON", log)
        self.assertNotIn("-> UNIFIED_PRODUCT_MASTER written", log)


if __name__ == "__main__":
    unittest.main()
