"""The test-only reference override must not weaken the production page-limit guards."""
import os
import tempfile
import unittest

import pymupdf

from app.product_name_backfill import PageLimitError as NamePageLimitError, run_catalog
from app.unified_catalog_runner import run_unified
from app.unified_pages import DEFAULT_MAX_PAGES, PageLimitError, plan_pages
from tests.unified.tools.reference_full_validation import REFERENCE_RANGES, RangeError, validate_range


def make_pdf(path, pages):
    d = pymupdf.open()
    for i in range(pages):
        d.new_page().insert_text((72, 72), f"page {i + 1}")
    d.save(path)
    d.close()


class Guards(unittest.TestCase):
    def test_default_limit_unchanged_and_still_raises(self):
        self.assertEqual(DEFAULT_MAX_PAGES, 5)
        with self.assertRaises(PageLimitError):
            plan_pages(66, 1, 6)
        with self.assertRaises(PageLimitError):
            plan_pages(66, 1, 50)

    def test_run_unified_default_refuses_over_limit(self):
        with tempfile.TemporaryDirectory() as t:
            pdf = os.path.join(t, "a.pdf")
            make_pdf(pdf, 8)
            with self.assertRaises(PageLimitError):
                run_unified(pdf, os.path.join(t, "o"), count=6)

    def test_name_guard_default_off_and_override_is_explicit(self):
        with tempfile.TemporaryDirectory() as t:
            pdf = os.path.join(t, "a.pdf")
            make_pdf(pdf, 4)
            prof = {"catalog_id": "x", "max_pages_without_approval": 2, "resolver": "nope"}
            with self.assertRaises(NamePageLimitError):
                run_catalog(pdf, prof, os.path.join(t, "n1"))                    # default: guard intact
            with self.assertRaises(NamePageLimitError):
                run_catalog(pdf, prof, os.path.join(t, "n2"), allow_full=False)
            with self.assertRaises(KeyError):                                    # guard lifted -> proceeds (fails later on the fake resolver)
                run_catalog(pdf, prof, os.path.join(t, "n3"), allow_full=True)

    def test_run_unified_name_override_defaults_to_false(self):
        import inspect
        self.assertFalse(inspect.signature(run_unified).parameters["name_allow_full"].default)


class ReferenceRanges(unittest.TestCase):
    def test_exact_ranges_only(self):
        self.assertEqual({k: v["pages"] for k, v in REFERENCE_RANGES.items()},
                         {"seron_carving_80x160": (1, 50), "seron_universal": (1, 66), "morson_earthen": (1, 62),
                          "european_catalogue_2025": (1, 273)})
        self.assertEqual(validate_range("seron_universal", 66), 66)

    def test_wrong_page_count_or_unknown_catalogue_refused(self):
        with self.assertRaises(RangeError):
            validate_range("seron_universal", 65)
        with self.assertRaises(RangeError):
            validate_range("european_catalogue_2025", 274)
        with self.assertRaises(RangeError):
            validate_range("some_other_catalogue", 10)


if __name__ == "__main__":
    unittest.main()



class CatalogueNameSource(unittest.TestCase):
    def test_resolution_order(self):
        from app.unified_catalog_runner import resolve_catalogue_name as r
        prof = {"catalogue_name": "Seron Universal Collection", "catalogue_name_source": "PDF title", "collection": "X"}
        self.assertEqual(r("/a/My_Cat.pdf", None), ("My Cat", "pdf_file_name"))
        self.assertEqual(r("/a/My_Cat.pdf", {"collection": "X"}), ("My Cat", "pdf_file_name"))   # never the collection
        self.assertEqual(r("/a/My_Cat.pdf", prof), ("Seron Universal Collection", "profile:PDF title"))
        self.assertEqual(r("/a/My_Cat.pdf", prof, "Caller"), ("Caller", "caller"))
