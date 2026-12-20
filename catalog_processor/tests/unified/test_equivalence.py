"""The unified runner must return exactly what the EXISTING extractor returns:
same image count, same content hashes, same per-page index mapping."""
import os
import tempfile
import unittest

from app.unified_catalog_runner import run_unified
from tests.unified.helpers import make_pdf
from tests.unified.tools.extractor_baseline import run_baseline

PICKET = os.environ.get(
    "PICKET_PDF",
    "/root/.claude/uploads/98c7702f-b9d0-528e-b142-f683355d296c/"
    "4b318eff-Morson_Picket_Series_Luxotic__600X1200_Catalogue.pdf")


def key(i):
    return (i["page"], i["image_index"], i["width"], i["height"], i["extension"], i["sha256"])


class SyntheticEquivalence(unittest.TestCase):
    def test_runner_matches_full_run_for_selected_pages(self):
        with tempfile.TemporaryDirectory() as t:
            pdf = make_pdf(os.path.join(t, "cat.pdf"), pages=6, dup_on_page=3)
            base = run_baseline(pdf, os.path.join(t, "base"))
            res = run_unified(pdf, os.path.join(t, "u"), count=4, max_pages=5)
            got = {(r["original_page"], r["image_index"], r["image_sha256"]) for r in res["records"]}
            want = {(i["page"], i["image_index"], i["sha256"]) for i in base["images"] if i["page"] <= 4}
            self.assertEqual(got, want)
            self.assertEqual(res["extractor_image_count"], len([i for i in base["images"] if i["page"] <= 4]))
            self.assertEqual(res["original_pages_processed"], [1, 2, 3, 4])
            self.assertTrue(all(p["order_ok"] for p in res["page_log"]))
            self.assertFalse(res["google_writes"])
            self.assertFalse(res["erp_sync"])

    def test_original_page_numbers_preserved_in_records_and_log(self):
        with tempfile.TemporaryDirectory() as t:
            pdf = make_pdf(os.path.join(t, "cat.pdf"), pages=8)
            res = run_unified(pdf, os.path.join(t, "u"), count=5, max_pages=5)
            self.assertEqual([p["original_page"] for p in res["page_log"]], [1, 2, 3, 4, 5])
            self.assertEqual({r["original_page"] for r in res["records"]}, {2, 3, 4, 5})   # page 1 = cover, skipped
            self.assertEqual(res["page_log"][0]["extractor_decision"], "SKIPPED (page filter)")

    def test_rejects_offset_start_and_limit_overrun(self):
        with tempfile.TemporaryDirectory() as t:
            pdf = make_pdf(os.path.join(t, "cat.pdf"), pages=8)
            with self.assertRaises(ValueError):
                run_unified(pdf, os.path.join(t, "u1"), first_page=3, count=2)
            with self.assertRaises(Exception):
                run_unified(pdf, os.path.join(t, "u2"), count=6, max_pages=5)

    def test_never_overwrites(self):
        with tempfile.TemporaryDirectory() as t:
            pdf = make_pdf(os.path.join(t, "cat.pdf"), pages=6)
            run_unified(pdf, os.path.join(t, "u"), count=3)
            with self.assertRaises(FileExistsError):
                run_unified(pdf, os.path.join(t, "u"), count=3)


@unittest.skipUnless(os.path.exists(PICKET), "Picket PDF not available")
class PicketEquivalence(unittest.TestCase):
    def test_first_5_pages_equal_full_12_page_baseline(self):
        with tempfile.TemporaryDirectory() as t:
            base = run_baseline(PICKET, os.path.join(t, "base"))
            res = run_unified(PICKET, os.path.join(t, "u"), count=5, max_pages=5)
            got = sorted((r["original_page"], r["image_index"], r["image_width"], r["image_height"], r["image_sha256"])
                         for r in res["records"])
            want = sorted((i["page"], i["image_index"], i["width"], i["height"], i["sha256"])
                          for i in base["images"] if i["page"] <= 5)
            self.assertEqual(got, want)
            self.assertEqual(res["extractor_image_count"], 16)


if __name__ == "__main__":
    unittest.main()
