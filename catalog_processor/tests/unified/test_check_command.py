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


if __name__ == "__main__":
    unittest.main()
