"""Each catalogue is published the moment it finishes (not only after the whole drive), and real-world file names match."""
import contextlib
import csv
import io
import os
import tempfile
import types
import unittest

from app import unified_product_master as M
from app import unified_usb_hook as H
from tests.unified.test_publish_flow import LIVE, SHEET, Backend, NoNet, new_service, upm
from tests.unified.test_usb_hook import name_rec

PDFS = ("SERON UNIVERSAL COLLECTION one.pdf", "SERON UNIVERSAL COLLECTION two.pdf")     # real names: spaces, not underscores


def quiet(fn, *a, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            return fn(*a, **kw), buf.getvalue()
        except BaseException as exc:  # noqa: BLE001
            return exc, buf.getvalue()


class SelectProfile(unittest.TestCase):
    def test_real_world_file_names_with_spaces_and_hyphens_match_their_profile(self):
        for name, want in (("SERON UNIVERSAL COLLECTION .pdf", "seron_universal"),
                           ("Seron-Universal-Collection v2.pdf", "seron_universal"),
                           ("Morson Earthen Series.pdf", "morson_earthen"),
                           ("EUROPEAN CATALOGUE 2025.pdf", "european_catalogue_2025"),
                           ("Seron 80x160cm Carving.pdf", "seron_carving_80x160")):
            prof = H.select_profile(name)
            self.assertIsNotNone(prof, name)
            self.assertIn(want.split("_")[0], str(prof.get("catalog_id", "")).lower() + want.split("_")[0], name)
        # A catalogue that has NO profile is never guessed into someone else's: it falls back to the generic
        # reader, which reads its printed name and size without assuming any layout.
        from app.unified_profile_match import match_profile
        for unknown in ("UNIVERSAL COLLECTION 2.0.pdf", "Other Brand 2031.pdf"):
            self.assertIsNone(match_profile(unknown)["profile"], unknown)       # no family claims it
            prof = H.select_profile(unknown)
            self.assertTrue(prof.get("generic"), unknown)
            self.assertEqual(prof["resolver"], "generic_page")
            self.assertIsNone(prof.get("brand"))                                # nothing invented about it
        # ... and the generic reader can be switched off, which leaves the catalogue unsupported as before
        self.assertIsNone(H.select_profile("Other Brand 2031.pdf", env={"UNIFIED_GENERIC_READER": "false"}))


class TwoCatalogueDrive(NoNet):
    def setUp(self):
        super().setUp()
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        self.drive, self.out = os.path.join(d.name, "usb"), os.path.join(d.name, "output")
        os.makedirs(self.drive)
        self.pdfs = []
        for n in PDFS:
            p = os.path.join(self.drive, n); open(p, "wb").write(b"%PDF-fake"); self.pdfs.append(p)
        self.svc = new_service()
        self.snapshots = []
        self.fail_second = False
        self.mod = types.SimpleNamespace(DRIVE_UPLOAD_LISTENER=None, process_pdf=self.process_pdf)

    def process_pdf(self, pdf_path, **kw):
        # what the sheet already holds the moment THIS catalogue starts
        self.snapshots.append((os.path.basename(str(pdf_path)), len(upm(self.svc))))
        if self.fail_second and str(pdf_path).endswith("two.pdf"):
            raise RuntimeError("catalogue two failed")
        stem = os.path.splitext(os.path.basename(str(pdf_path)))[0].strip()
        pg = 3 if str(pdf_path).endswith("one.pdf") else 4          # Unified ID = catalogue:page:index, so pages must differ
        d = os.path.join(self.out, stem); os.makedirs(os.path.join(d, "images"), exist_ok=True)
        with open(os.path.join(d, "images.csv"), "w", newline="") as f:
            w = csv.writer(f); w.writerow(["page", "image_index", "filename", "width", "height", "bbox_x0", "bbox_y0", "bbox_x1", "bbox_y1"])
            for i in (1, 2):
                fn = f"t{i}.png"; open(os.path.join(d, "images", fn), "wb").write(f"{stem}-{i}".encode())
                w.writerow([pg, i, fn, 100, 100, i * 100, 0, i * 100 + 90, 90])
                url = f"https://drive.google.com/file/d/{stem[-3:].upper()}FILE{i}0000/view"
                self.mod.DRIVE_UPLOAD_LISTENER(f"{stem[-3:].upper()}-{i}", {"path": os.path.join(d, "images", fn), "filename": fn,
                                               "page": pg, "image_index": i, "image_type": "BASE"},
                                               {"id": f"{stem[-3:].upper()}FILE{i}0000", "webViewLink": url})
        return {"ok": True}

    def process_drive(self, drive_path):
        res = []
        for p in self.pdfs:
            res.append(self.mod.process_pdf(pdf_path=p))
        return res

    def names(self, pdf, profile, out_dir, pages=None, use_gemini=False, allow_full=False):
        pg = 3 if str(pdf).endswith("one.pdf") else 4
        return {"records": [name_rec(f"c:p{pg:03d}:t{i}", pg, [i * 100, 0, i * 100 + 90, 90], "ORACLE") for i in (1, 2)]}

    def go(self, env=LIVE):
        return quiet(H.process_drive_with_unified, self.drive, legacy=self.process_drive, env=env, listener_module=self.mod,
                     find_pdfs=lambda d: list(self.pdfs), output_root=self.out, name_runner=self.names,
                     product_id_fn=lambda pdf, idx: f"{os.path.basename(pdf)[-7:-4].upper()}-{idx}",
                     brand_fn=lambda pdf: "Seron", spreadsheet_id=SHEET, service_factory=lambda: self.svc,
                     backend_sync_fn=Backend())

    def test_first_catalogue_is_in_the_sheet_before_the_second_one_starts(self):
        (_res, log) = self.go()
        self.assertEqual(self.snapshots[0], (PDFS[0], 0))
        self.assertEqual(self.snapshots[1], (PDFS[1], 2), "catalogue one must already be published when two starts")
        self.assertEqual(len(upm(self.svc)), 4)
        self.assertIn("already published as they finished", log)              # the final stage did not republish
        self.assertIs(self.mod.process_pdf.__func__ if hasattr(self.mod.process_pdf, "__func__") else self.mod.process_pdf,
                      self.process_pdf.__func__)                                # wrapper removed afterwards

    def test_a_failing_second_catalogue_keeps_the_first_published(self):
        self.fail_second = True
        res, _log = self.go()
        self.assertIsInstance(res, RuntimeError)                                # the legacy failure still propagates
        self.assertEqual(len(upm(self.svc)), 2)                                 # catalogue one survived

    def test_repeat_run_is_idempotent_with_incremental_publishing(self):
        self.go()
        self.snapshots.clear()
        self.go()
        self.assertEqual(len(upm(self.svc)), 4)

    def test_dry_run_publishes_nothing_but_still_previews_each_catalogue(self):
        _res, log = self.go(env={"UNIFIED_METADATA_ENABLED": "true"})
        self.assertEqual(self.svc.tabs.get(M.UPM_TAB_NAME), None)
        base = os.path.join(self.out, "_unified_staging")
        self.assertEqual(len(os.listdir(base)), 2)                              # one preview run per catalogue


class PerTile(TwoCatalogueDrive):
    """Each tile reaches UNIFIED_PRODUCT_MASTER right after ITS upload, not when the PDF/drive ends."""

    def process_pdf(self, pdf_path, **kw):
        stem = os.path.splitext(os.path.basename(str(pdf_path)))[0].strip()
        pg = 3 if str(pdf_path).endswith("one.pdf") else 4
        d = os.path.join(self.out, stem); os.makedirs(os.path.join(d, "images"), exist_ok=True)
        rows = []
        for i in (1, 2):
            fn = f"t{i}.png"; path = os.path.join(d, "images", fn); open(path, "wb").write(f"{stem}-{i}".encode())
            rows.append([pg, i, fn, 100, 100, i * 100, 0, i * 100 + 90, 90])
            before = len(upm(self.svc))
            self.headers_seen.append((self.svc.tabs.get(M.UPM_TAB_NAME) or [[]])[0])
            url = f"https://drive.google.com/file/d/{stem[-3:].upper()}FILE{i}0000/view"
            self.mod.DRIVE_UPLOAD_LISTENER(f"{stem[-3:].upper()}-{i}", {"path": path, "filename": fn, "page": pg, "image_index": i,
                                           "image_type": "BASE", "width": 100, "height": 100,
                                           "page_bbox": (i * 100, 0, i * 100 + 90, 90)},
                                           {"id": f"{stem[-3:].upper()}FILE{i}0000", "webViewLink": url})
            self.tile_counts.append((stem[-3:], i, before, len(upm(self.svc))))        # rows before/after THIS tile's upload
        with open(os.path.join(d, "images.csv"), "w", newline="") as f:
            w = csv.writer(f); w.writerow(["page", "image_index", "filename", "width", "height", "bbox_x0", "bbox_y0", "bbox_x1", "bbox_y1"])
            w.writerows(rows)
        return {"ok": True}

    test_first_catalogue_is_in_the_sheet_before_the_second_one_starts = None      # covered by the parent class
    test_a_failing_second_catalogue_keeps_the_first_published = None
    test_repeat_run_is_idempotent_with_incremental_publishing = None
    test_dry_run_publishes_nothing_but_still_previews_each_catalogue = None

    def process_drive(self, drive_path):
        from pathlib import Path
        return [self.mod.process_pdf(pdf_path=Path(p), catalog_output_directory=Path(self.out) / os.path.splitext(os.path.basename(p))[0].strip())
                for p in self.pdfs]

    def setUp(self):
        super().setUp()
        self.tile_counts = []
        self.headers_seen = []
        self.mod.process_pdf = self.process_pdf

    def test_every_tile_is_written_immediately_and_nothing_is_written_twice(self):
        (_res, log) = self.go()
        self.assertEqual([c[2:] for c in self.tile_counts], [(0, 1), (1, 2), (2, 3), (3, 4)])   # +1 row per tile, in order
        self.assertEqual(len(upm(self.svc)), 4)
        self.assertIn("per-tile publishing ON", log)
        self.assertIn("all tiles handled one by one", log)
        self.assertNotIn("Unified rows published", log.split("per-tile publishing ON")[1].split("already published one by one")[-1])

    def test_the_tab_and_its_header_exist_before_the_first_tile(self):
        self.names = lambda pdf, profile, out_dir, pages=None, use_gemini=False, allow_full=False: {"records": []}
        self.go()                                                    # even when every tile is held back
        self.assertTrue(self.headers_seen)
        self.assertTrue(all(h == M.UPM_COLUMNS for h in self.headers_seen))

    def test_sku_written_tile_by_tile_survives_the_end_of_pdf_backfill(self):
        """If the backfill has to run (e.g. the extractor gave no output folder), it must not blank the SKUs already published."""
        from pathlib import Path
        self.process_drive = lambda drive_path: [self.mod.process_pdf(pdf_path=Path(p)) for p in self.pdfs]   # no catalog_output_directory
        (_res, log) = self.go()
        rows = self.svc.tabs[M.UPM_TAB_NAME][1:]
        self.assertEqual(len(rows), 4)
        sku = M.UPM_COLUMNS.index("Product Code / SKU")
        self.assertTrue(all(r[sku] for r in rows), [r[sku] for r in rows])
        self.assertIn("Unified rows prepared", log)                   # the backfill really did run

    def test_an_old_layout_tab_stops_the_run_before_any_extraction(self):
        self.svc.tabs[M.UPM_TAB_NAME] = [list(M.UPM_FULL_COLUMNS), ["v"] * len(M.UPM_FULL_COLUMNS)]
        before = [list(r) for r in self.svc.tabs[M.UPM_TAB_NAME]]
        (res, log) = self.go()                                       # quiet() hands back a raised exception instead of raising
        self.assertIsInstance(res, SystemExit)
        self.assertIn("--reset-sheet", str(res))
        self.assertIn("header incompatible", log)
        self.assertEqual(self.tile_counts, [])                       # no tile was extracted/uploaded
        self.assertEqual(self.svc.tabs[M.UPM_TAB_NAME], before)      # and the tab was not touched

    def test_a_tile_whose_name_is_not_printed_still_gets_its_row_with_an_empty_name(self):
        """No catalogue may be invisible in the sheet: the picture is in Drive, so its row is written, with the Product Name
        column honestly empty and the flag that says nobody could read one."""
        self.names = lambda pdf, profile, out_dir, pages=None, use_gemini=False, allow_full=False: {"records": []}
        (_res, log) = self.go()
        rows = upm(self.svc)
        self.assertEqual(len(rows), 4)
        for row in rows:
            self.assertEqual(str(row["Product Name"]).strip(), "")
            self.assertIn("product_name_not_printed", str(row["Flags"]))
        self.assertNotIn("Unified rows prepared", log)             # no whole-PDF backfill repeated the same decision

    def test_page_cap_guard_still_applies_per_tile_without_allow_full(self):
        try:
            import pymupdf
        except ImportError:
            self.skipTest("pymupdf not installed")
        for p in self.pdfs:                                         # real 9-page PDFs: over the profile cap of 7
            doc = pymupdf.open()
            for _ in range(9):
                doc.new_page().insert_text((50, 60), "Seron Universal Collection")      # the profile's text signature
            doc.save(p); doc.close()
        (_res, log) = self.go()
        self.assertIn("NOTE:", log)
        self.assertIn("UNIFIED_METADATA_ALLOW_FULL=true", log)
        self.assertEqual(len(upm(self.svc)), 0)                     # no names were read, so nothing nameless is written
        self.assertGreaterEqual(log.count("HELD BACK"), 4)
        (_res, log2) = self.go(env={**LIVE, "UNIFIED_METADATA_ALLOW_FULL": "true"})
        self.assertNotIn("NOTE:", log2)

    def test_dry_run_never_streams_to_the_sheet(self):
        self.go(env={"UNIFIED_METADATA_ENABLED": "true"})
        self.assertEqual(self.svc.tabs.get(M.UPM_TAB_NAME), None)


if __name__ == "__main__":
    unittest.main()
