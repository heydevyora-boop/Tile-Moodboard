"""`run_folder.py --check`: read-only diagnosis (switches, sheet tab, profile + names per PDF) before a long live run."""
import os
import tempfile
import types
import unittest

import run_folder as R
from app import unified_product_master as M
from tests.unified.fakes_google import FakeGoogleService, forget_new_google_modules, legacy_master_header


def rec(page, name):
    return types.SimpleNamespace(record_type="tile", page=page, product_name=name)


class Check(unittest.TestCase):
    def setUp(self):
        forget_new_google_modules(self)
        self.d = tempfile.mkdtemp()
        for n in ("SERON_UNIVERSAL_COLLECTION.pdf", "Some Unknown Catalogue.pdf"):
            open(os.path.join(self.d, n), "wb").write(b"%PDF-x")
        self.lines = []

    def run_check(self, tab, env=None, names=None):
        tabs = {"MASTER": [legacy_master_header()]}
        if tab is not None:
            tabs[M.UPM_TAB_NAME] = tab
        svc = FakeGoogleService(tabs)
        out = R.check_folder(self.d, environ={"GOOGLE_SHEET_ID": "S" * 44, **(env or {})}, service_factory=lambda: svc,
                             name_runner=(lambda pdf, prof, od, **k: {"records": names if names is not None else [rec(5, "ORACLE CREMA")]}),
                             say=self.lines.append)
        return out, svc, "\n".join(self.lines)

    def test_ready_when_names_exist_and_the_tab_is_fine(self):
        out, svc, text = self.run_check([M.UPM_COLUMNS])
        self.assertTrue(out["ready"])
        self.assertIn("1 tile(s) with a printed Product Name on pages 5..5", text)
        self.assertIn("UNSUPPORTED", text)                       # the unknown PDF: images only, no invented text
        self.assertIn("UNIFIED_METADATA_ALLOW_FULL = true", text)

    def test_old_layout_is_reported_with_the_fix(self):
        out, svc, text = self.run_check([list(M.UPM_FULL_COLUMNS)])
        self.assertFalse(out["ready"])
        self.assertIn("--reset-sheet", text)

    def test_nothing_is_ever_written(self):
        _o, svc, _t = self.run_check([M.UPM_COLUMNS])
        self.assertEqual([c for c in svc.calls if c[0] not in ("values.get", "sheets.get")], [])      # reads only
        _o, svc, _t = self.run_check(None)
        self.assertNotIn(M.UPM_TAB_NAME, svc.tabs)                         # a missing tab is NOT created by --check

    def test_missing_names_is_a_problem(self):
        out, _s, text = self.run_check([M.UPM_COLUMNS], names=[])
        self.assertFalse(out["ready"])
        self.assertIn("no product name", text)

    def test_cap_without_allow_full_is_called_out(self):
        pymupdf = None
        try:
            import pymupdf
        except ImportError:
            self.skipTest("pymupdf not installed")
        doc = pymupdf.open()
        for _ in range(9):
            doc.new_page().insert_text((50, 60), "Seron Universal Collection")
        doc.save(os.path.join(self.d, "SERON_UNIVERSAL_COLLECTION.pdf")); doc.close()
        _o, _s, text = self.run_check([M.UPM_COLUMNS], env={"UNIFIED_METADATA_ALLOW_FULL": "false"})
        self.assertIn("NO names would be read", text)


class Samples(unittest.TestCase):
    def test_pick_pages_keeps_head_last_and_the_most_product_like(self):
        scores = [0] * 40
        scores[20], scores[25], scores[30] = 9, 7, 5
        got = R.pick_sample_pages(scores, 40, head=3, extra=2)
        self.assertEqual(got, [0, 1, 2, 20, 25, 39])

    def test_sample_is_made_only_for_unsupported_pdfs_and_originals_are_untouched(self):
        try:
            import pymupdf
        except ImportError:
            self.skipTest("pymupdf not installed")
        d, out = tempfile.mkdtemp(), tempfile.mkdtemp()
        doc = pymupdf.open()
        for i in range(30):
            doc.new_page().insert_text((50, 60), f"Unknown brand page {i} 1200x1800")
        p = os.path.join(d, "Mystery Catalogue.pdf")
        doc.save(p); doc.close()
        size = os.path.getsize(p)
        lines = []
        made = R.make_samples(d, out, say=lines.append)
        self.assertEqual(len(made), 1)
        with pymupdf.open(made[0]["sample"]) as s:
            self.assertEqual(len(s), 17)                                   # 8 head + 8 best + last
        self.assertEqual(os.path.getsize(p), size)


class Layouts(unittest.TestCase):
    def test_layout_has_text_positions_and_picture_rects_but_no_picture_data(self):
        try:
            import pymupdf
        except ImportError:
            self.skipTest("pymupdf not installed")
        import json
        import zipfile
        d, out = tempfile.mkdtemp(), tempfile.mkdtemp()
        doc = pymupdf.open()
        pg = doc.new_page()
        pg.insert_text((60, 80), "AMAZON GRANDE", fontsize=18)
        pg.insert_text((60, 110), "1200x1800mm", fontsize=9)
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40), False)
        pg.insert_image(pymupdf.Rect(100, 200, 300, 500), pixmap=pix)
        p = os.path.join(d, "Unknown Family.pdf")
        doc.save(p); doc.close()
        made = R.make_layouts(d, out, say=lambda *_: None)
        self.assertEqual(len(made), 1)
        data = json.load(open(made[0]["file"], encoding="utf-8"))
        page = data["pages"][0]
        big = [ln for ln in page["lines"] if ln["t"] == "AMAZON GRANDE"][0]
        self.assertEqual(big["sz"], 18.0)
        self.assertEqual(len(page["images"]), 1)
        self.assertEqual(page["images"][0], [100.0, 200.0, 300.0, 500.0])
        self.assertTrue(zipfile.is_zipfile(os.path.join(out, "seron_layouts.zip")))
        self.assertLess(made[0]["kb"], 50)


if __name__ == "__main__":
    unittest.main()
