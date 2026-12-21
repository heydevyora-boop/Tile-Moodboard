"""--setup-sheet / header-first: the tab and its 55-column UPM-v2 header exist before (or without) any data row."""
import copy
import unittest

from app import unified_product_master as M
from app.unified_sheet_setup import setup_unified_sheet
from tests.unified.fakes_google import FakeGoogleService, forget_new_google_modules, legacy_master_header

SID = "TEST"
OLD_HEADER = ["Unified ID", "Catalogue", "Original Page", "Image Index"]


class Setup(unittest.TestCase):
    def setUp(self):
        forget_new_google_modules(self)           # lazy reuse of the legacy Google helpers must not leak into other tests

    def svc(self, upm=None):
        tabs = {"MASTER": [legacy_master_header(), ["P-1", "x"]], "BRANDS": [["Brand"], ["Seron"]]}
        if upm is not None:
            tabs[M.UPM_TAB_NAME] = upm
        return FakeGoogleService(tabs)

    def test_missing_tab_is_created_with_the_exact_header_and_no_data_rows(self):
        s = self.svc()
        res = setup_unified_sheet(s, SID, M.UPM_TAB_NAME)
        self.assertTrue(res["created"])
        self.assertEqual(res["header"], "written")
        self.assertEqual(s.tabs[M.UPM_TAB_NAME], [M.UPM_COLUMNS])
        self.assertEqual(len(M.UPM_COLUMNS), 55)
        self.assertNotIn("Unified ID", s.tabs[M.UPM_TAB_NAME][0])

    def test_a_tab_the_owner_emptied_gets_the_header_back(self):
        s = self.svc(upm=[])
        res = setup_unified_sheet(s, SID, M.UPM_TAB_NAME)
        self.assertFalse(res["created"])
        self.assertEqual(res["header"], "written")
        self.assertEqual(s.tabs[M.UPM_TAB_NAME][0], M.UPM_COLUMNS)

    def test_running_it_twice_changes_nothing(self):
        s = self.svc()
        setup_unified_sheet(s, SID, M.UPM_TAB_NAME)
        before = copy.deepcopy(s.tabs)
        res = setup_unified_sheet(s, SID, M.UPM_TAB_NAME)
        self.assertEqual(res["header"], "already_ok")
        self.assertEqual(s.tabs, before)

    def test_an_older_header_is_reported_and_never_overwritten(self):
        s = self.svc(upm=[OLD_HEADER, ["a", "b", "1", "2"]])
        before = copy.deepcopy(s.tabs[M.UPM_TAB_NAME])
        res = setup_unified_sheet(s, SID, M.UPM_TAB_NAME)
        self.assertEqual(res["header"], "incompatible")
        self.assertEqual(s.tabs[M.UPM_TAB_NAME], before)

    def test_other_tabs_are_never_touched(self):
        s = self.svc()
        master, brands = copy.deepcopy(s.tabs["MASTER"]), copy.deepcopy(s.tabs["BRANDS"])
        setup_unified_sheet(s, SID, M.UPM_TAB_NAME)
        self.assertEqual((s.tabs["MASTER"], s.tabs["BRANDS"]), (master, brands))

    def test_a_protected_tab_name_is_refused(self):
        with self.assertRaises(Exception):
            setup_unified_sheet(self.svc(), SID, "MASTER")


if __name__ == "__main__":
    unittest.main()
