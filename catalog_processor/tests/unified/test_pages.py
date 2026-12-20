import os
import tempfile
import unittest

import pymupdf

from app.unified_pages import PageLimitError, make_page_copy, plan_pages
from tests.unified.helpers import make_pdf


class PagePlanTests(unittest.TestCase):
    def test_consecutive_ascending_from_start(self):
        self.assertEqual(plan_pages(12, 1, 5, 5), [1, 2, 3, 4, 5])

    def test_limit_enforced_not_truncated(self):
        with self.assertRaises(PageLimitError):
            plan_pages(66, 1, 6, 5)

    def test_out_of_range_rejected(self):
        with self.assertRaises(ValueError):
            plan_pages(4, 1, 5, 5)
        with self.assertRaises(ValueError):
            plan_pages(10, 0, 3, 5)

    def test_copy_keeps_original_numbers_in_map(self):
        with tempfile.TemporaryDirectory() as t:
            src = make_pdf(os.path.join(t, "cat.pdf"), pages=6)
            pc = make_page_copy(src, os.path.join(t, "copy"), first_page=3, count=3, max_pages=5)
            self.assertEqual(pc.original_pages, [3, 4, 5])
            self.assertEqual(pc.page_map, {1: 3, 2: 4, 3: 5})
            self.assertEqual(pc.original_page(2), 4)
            d = pymupdf.open(pc.copy_pdf)
            try:
                self.assertEqual(len(d), 3)
                self.assertIn("PAGE 3", d[0].get_text())      # copy page 1 IS original page 3
                self.assertIn("PAGE 5", d[2].get_text())
            finally:
                d.close()

    def test_source_never_modified(self):
        with tempfile.TemporaryDirectory() as t:
            src = make_pdf(os.path.join(t, "cat.pdf"), pages=6)
            before = os.stat(src).st_mtime_ns, os.path.getsize(src)
            make_page_copy(src, os.path.join(t, "copy"), 1, 5, 5)
            self.assertEqual((os.stat(src).st_mtime_ns, os.path.getsize(src)), before)

    def test_refuses_nonempty_destination(self):
        with tempfile.TemporaryDirectory() as t:
            src = make_pdf(os.path.join(t, "cat.pdf"), pages=6)
            os.makedirs(os.path.join(t, "copy"))
            open(os.path.join(t, "copy", "x"), "w").close()
            with self.assertRaises(FileExistsError):
                make_page_copy(src, os.path.join(t, "copy"), 1, 5, 5)


if __name__ == "__main__":
    unittest.main()
