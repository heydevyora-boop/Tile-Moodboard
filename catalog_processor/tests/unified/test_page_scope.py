"""Full-page metadata mode for the USB workflow: default cap unchanged, UNIFIED_METADATA_ALLOW_FULL processes every page,
nothing is skipped silently, and the page scope is logged. Local only: no Gemini, no network, no Google/ERP."""
import contextlib
import csv
import glob
import inspect
import io
import json
import os
import shutil
import tempfile
import unittest

import pymupdf
from PIL import Image

import app.unified_usb_hook as H

HERE = os.path.dirname(__file__)
PROFILE = os.path.join(HERE, "..", "..", "config", "name_profiles", "seron_carving_80x160.json")
CARVING_PDF = (glob.glob("/mnt/user-data/uploads/*/Seron_80x160cm_Carving_RED_MARK_TEST.pdf") or [None])[0]
FIX = os.path.join(HERE, "fixtures", "carving_bbox_recovery")


def capture(fn, *a, **k):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        res = fn(*a, **k)
    return res, buf.getvalue()


class Synthetic(unittest.TestCase):
    """A real run_catalog on a small text PDF with the real Carving profile, cap lowered to 3 pages."""
    CAP = 3

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.profile = json.load(open(PROFILE))
        self.profile["max_pages_without_approval"] = self.CAP
        H_select = H.select_profile
        H.select_profile = lambda name, profile_dir=None, env=None: self.profile
        self.addCleanup(setattr, H, "select_profile", H_select)

    def pdf(self, pages):
        path = os.path.join(self.tmp, f"demo_{pages}.pdf")
        doc = pymupdf.open()
        for n in range(1, pages + 1):
            doc.new_page(width=842, height=595).insert_text((50, 60), f"plain page {n}", fontsize=14)
        doc.save(path)
        doc.close()
        return path

    def catalog_dir(self, tag):
        d = os.path.join(self.tmp, "out_" + tag)
        os.makedirs(os.path.join(d, "images"))
        Image.new("RGB", (40, 40), (120, 90, 60)).save(os.path.join(d, "images", "t.png"))
        with open(os.path.join(d, "images.csv"), "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["page", "image_index", "filename", "width", "height"])
            w.writerow([1, 1, "t.png", 40, 40])
        return d

    def build(self, pages, allow_full, tag, name_runner=None):
        pdf = self.pdf(pages)
        return capture(H.build_pdf_records, pdf, self.catalog_dir(tag), 0.0, run_dir=os.path.join(self.tmp, "run_" + tag),
                       allow_full=allow_full, name_runner=name_runner)

    def test_default_mode_respects_the_existing_cap(self):
        res, log = self.build(8, False, "d")
        sc = res["page_scope"]
        self.assertTrue(res["status"].startswith("metadata_skipped:PageLimitError"), res["status"])
        self.assertEqual((sc["pdf_pages"], sc["profile_cap"], sc["full_mode"], sc["effective_limit"]), (8, 3, False, 3))
        self.assertEqual((sc["over_cap"], sc["cap_overridden"], sc["pages_processed"]), (True, False, 0))
        self.assertEqual(sc["pages_skipped"], list(range(1, 9)))             # reported, never truncated to the first 3
        for needle in ("pdf_pages=8", "profile_cap=3", "full_mode=False", "effective_limit=3", "processed=0", "skipped=8 (1-8)",
                       "NOTE", "UNIFIED_METADATA_ALLOW_FULL=true"):
            self.assertIn(needle, log)

    def test_pdf_within_the_cap_is_processed_completely_in_default_mode(self):
        res, log = self.build(3, False, "w")
        sc = res["page_scope"]
        self.assertEqual(res["status"], "metadata_extracted")
        self.assertEqual((sc["pages_processed"], sc["pages_skipped"], sc["complete"], sc["over_cap"]), (3, [], True, False))
        self.assertIn("skipped=0", log)
        self.assertNotIn("NOTE", log)

    def test_full_mode_processes_every_page_including_pages_beyond_the_cap(self):
        res, log = self.build(8, True, "f")
        sc = res["page_scope"]
        self.assertEqual(res["status"], "metadata_extracted")
        self.assertEqual((sc["pdf_pages"], sc["full_mode"], sc["effective_limit"], sc["cap_overridden"]), (8, True, "unlimited", True))
        self.assertEqual((sc["pages_processed"], sc["pages_skipped"], sc["complete"]), (8, [], True))
        pages = json.load(open(glob.glob(os.path.join(self.tmp, "run_f", "names", "*", "pages.json"))[0]))
        self.assertEqual([p["page"] for p in pages], list(range(1, 9)))      # pages 4-8 are beyond the cap of 3
        for needle in ("pdf_pages=8", "profile_cap=3", "full_mode=True", "effective_limit=unlimited", "processed=8", "skipped=0"):
            self.assertIn(needle, log)
        self.assertNotIn("WARNING", log)
        self.assertEqual(json.load(open(os.path.join(self.tmp, "run_f", "page_scope.json")))["pages_processed"], 8)

    def test_a_partial_run_in_full_mode_is_never_silent(self):
        def partial(pdf, profile, out_dir, pages=None, use_gemini=False, allow_full=False):
            return {"records": [], "pages": [{"page": p} for p in (1, 2, 3, 4, 6, 7, 8)]}      # engine "forgot" page 5
        res, log = self.build(8, True, "p", name_runner=partial)
        sc = res["page_scope"]
        self.assertEqual((sc["pages_processed"], sc["pages_skipped"], sc["complete"]), (7, [5], False))
        self.assertIn("WARNING", log)
        self.assertIn("5", log.split("WARNING")[1])

    def test_unreadable_pdf_reports_unknown_not_a_crash(self):
        pdf = os.path.join(self.tmp, "stub.pdf")
        open(pdf, "wb").write(b"%PDF-fake")
        fake = lambda *a, **k: {"records": []}
        res, log = capture(H.build_pdf_records, pdf, self.catalog_dir("u"), 0.0, run_dir=os.path.join(self.tmp, "run_u"),
                           allow_full=False, name_runner=fake)
        self.assertIsNone(res["page_scope"]["pdf_pages"])
        self.assertIn("pdf_pages=None", log)


class Backward(unittest.TestCase):
    def test_flag_parsing_and_signatures_are_unchanged(self):
        self.assertEqual(H.ENV_ALLOW_FULL, "UNIFIED_METADATA_ALLOW_FULL")
        sig = inspect.signature(H.process_drive_with_unified)
        self.assertEqual(list(sig.parameters)[:1], ["drive_path"])
        self.assertTrue({"legacy", "env", "find_pdfs", "output_root"} <= set(sig.parameters))
        self.assertEqual(inspect.signature(H.build_pdf_records).parameters["allow_full"].default, False)
        self.assertEqual(H.compute_page_scope.__module__, "app.unified_usb_hook")
        # only an explicit true value switches full mode on
        for v, expect in (("", False), ("false", False), ("0", False), ("no", False), ("true", True), ("1", True)):
            got = str({"X": v}.get("X", "")).strip().lower() in H._TRUE
            self.assertEqual(got, expect, v)


@unittest.skipUnless(CARVING_PDF and os.path.isdir(FIX), "Seron Carving reference PDF / fixtures not available")
class CarvingFiftyPagePdf(unittest.TestCase):
    """The real 50-page Seron Carving PDF through the USB hook, dry run, fake legacy extractor writing the saved crops."""
    NAMES = {"p08_i59.webp": (8, 59), "p09_i62.webp": (9, 62), "p11_i66.webp": (11, 66)}

    def run_hook(self, env):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        out = os.path.join(tmp, "output")
        stem = "Seron_80x160cm_Carving_RED_MARK_TEST"

        def legacy(_drive):
            d = os.path.join(out, stem)
            os.makedirs(os.path.join(d, "images"))
            with open(os.path.join(d, "images.csv"), "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["page", "image_index", "filename", "width", "height", "bbox_x0", "bbox_y0", "bbox_x1", "bbox_y1"])
                for name, (pg, ix) in self.NAMES.items():
                    shutil.copy(os.path.join(FIX, name), os.path.join(d, "images", name))
                    im = Image.open(os.path.join(FIX, name))
                    w.writerow([pg, ix, name, im.width, im.height, "", "", "", ""])
            return {"legacy": "result"}

        def go():
            return H.process_drive_with_unified(tmp, legacy=legacy, env=env, find_pdfs=lambda d: [CARVING_PDF], output_root=out)

        result, log = capture(go)
        base = os.path.join(out, "_unified_staging")
        run = os.path.join(base, sorted(os.listdir(base))[0])
        return result, log, run

    def test_default_mode_keeps_the_cap_and_the_legacy_result(self):
        result, log, run = self.run_hook({"UNIFIED_METADATA_ENABLED": "true"})
        self.assertEqual(result, {"legacy": "result"})
        sc = json.load(open(os.path.join(run, "Seron_80x160cm_Carving_RED_MARK_TEST", "page_scope.json")))
        self.assertEqual((sc["pdf_pages"], sc["profile_cap"], sc["full_mode"], sc["effective_limit"]), (50, 5, False, 5))
        self.assertEqual((sc["pages_processed"], len(sc["pages_skipped"]), sc["complete"]), (0, 50, False))
        self.assertTrue(sc["status"].startswith("metadata_skipped:PageLimitError"))
        rows = list(csv.DictReader(open(os.path.join(run, "staging_dryrun", "UNIFIED_STAGING.dryrun.csv"), encoding="utf-8")))
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["Product Name"] == "" and r["Product Code / SKU"] == "" and r["Verification Status"] == "needs_review"
                            for r in rows))                                  # no names invented when the cap blocks metadata
        for needle in ("pdf_pages=50", "profile_cap=5", "full_mode=False", "effective_limit=5", "processed=0", "skipped=50 (1-50)", "NOTE"):
            self.assertIn(needle, log)

    def test_full_mode_processes_all_fifty_pages_and_keeps_the_approved_corrections(self):
        result, log, run = self.run_hook({"UNIFIED_METADATA_ENABLED": "true", "UNIFIED_METADATA_ALLOW_FULL": "true"})
        self.assertEqual(result, {"legacy": "result"})
        sc = json.load(open(os.path.join(run, "Seron_80x160cm_Carving_RED_MARK_TEST", "page_scope.json")))
        self.assertEqual((sc["pdf_pages"], sc["full_mode"], sc["effective_limit"], sc["cap_overridden"]), (50, True, "unlimited", True))
        self.assertEqual((sc["pages_processed"], sc["pages_skipped"], sc["complete"]), (50, [], True))
        pages = json.load(open(glob.glob(os.path.join(run, "Seron_80x160cm_Carving_RED_MARK_TEST", "names", "*", "pages.json"))[0]))
        self.assertEqual([p["page"] for p in pages], list(range(1, 51)))
        rows = {r["Original Page"]: r for r in csv.DictReader(open(os.path.join(run, "staging_dryrun", "UNIFIED_STAGING.dryrun.csv"), encoding="utf-8"))}
        self.assertEqual((rows["8"]["Product Name"], rows["8"]["Product Code / SKU"]), ("Craft Dior Thunder", "SE-DIO-CR-800X1600-MAT"))
        self.assertEqual((rows["9"]["Product Name"], rows["9"]["Product Code / SKU"]), ("Craft Iris Grey", "SE-IRI-CR-800X1600-MAT-GRY"))
        self.assertEqual((rows["11"]["Product Name"], rows["11"]["Product Code / SKU"]), ("Craft Amazon Crema", "SE-AMA-CR-800X1600-MAT-CRM"))
        for needle in ("pdf_pages=50", "full_mode=True", "effective_limit=unlimited", "processed=50", "skipped=0"):
            self.assertIn(needle, log)
        self.assertNotIn("WARNING", log)


if __name__ == "__main__":
    unittest.main()
