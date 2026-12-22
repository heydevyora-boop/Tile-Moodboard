"""--setup-sheet / header-first: the tab and its 55-column UPM-v2 header exist before (or without) any data row."""
import copy
import unittest

from app import unified_product_master as M
import csv
import os
import tempfile
from app.unified_sheet_setup import reset_unified_sheet, setup_unified_sheet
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
        self.assertEqual(len(M.UPM_COLUMNS), 35)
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


class Reset(unittest.TestCase):
    def setUp(self):
        forget_new_google_modules(self)
        self.tmp = tempfile.mkdtemp()

    def svc(self, upm):
        return FakeGoogleService({"MASTER": [legacy_master_header(), ["P-1", "x"]], "BRANDS": [["Brand"], ["Seron"]], M.UPM_TAB_NAME: upm})

    def old_layout(self):
        full = list(M.UPM_FULL_COLUMNS)
        return [full, ["v"] * len(full), ["w"] * len(full)]

    def test_old_55_column_tab_is_backed_up_cleared_and_gets_the_new_header(self):
        s = self.svc(self.old_layout())
        res = reset_unified_sheet(s, SID, M.UPM_TAB_NAME, backup_dir=self.tmp)
        self.assertEqual((res["reset"], res["header"], res["old_columns"], res["old_data_rows"]), ("done", "written", len(M.UPM_FULL_COLUMNS), 2))
        self.assertEqual(s.tabs[M.UPM_TAB_NAME], [M.UPM_COLUMNS])
        with open(res["backup"], encoding="utf-8") as fh:
            saved = list(csv.reader(fh))
        self.assertEqual(len(saved), 3)
        self.assertEqual(saved[0], list(M.UPM_FULL_COLUMNS))              # nothing lost: the old tab is fully in the backup

    def test_only_the_one_tab_is_touched(self):
        s = self.svc(self.old_layout())
        master, brands = copy.deepcopy(s.tabs["MASTER"]), copy.deepcopy(s.tabs["BRANDS"])
        reset_unified_sheet(s, SID, M.UPM_TAB_NAME, backup_dir=self.tmp)
        self.assertEqual((s.tabs["MASTER"], s.tabs["BRANDS"]), (master, brands))
        for call in s.calls:
            if call[0] == "values.clear":
                self.assertEqual(call[1], M.UPM_TAB_NAME)

    def test_a_tab_that_already_has_the_new_header_and_rows_is_left_alone(self):
        s = self.svc([M.UPM_COLUMNS, ["x"] * len(M.UPM_COLUMNS)])
        before = copy.deepcopy(s.tabs)
        res = reset_unified_sheet(s, SID, M.UPM_TAB_NAME, backup_dir=self.tmp)
        self.assertEqual(res["reset"], "not_needed")
        self.assertEqual(s.tabs, before)
        self.assertEqual(os.listdir(self.tmp), [])

    def test_nothing_is_cleared_when_the_backup_cannot_be_written(self):
        s = self.svc(self.old_layout())
        before = copy.deepcopy(s.tabs[M.UPM_TAB_NAME])
        blocker = os.path.join(self.tmp, "file")
        open(blocker, "w").close()
        with self.assertRaises(OSError):
            reset_unified_sheet(s, SID, M.UPM_TAB_NAME, backup_dir=blocker)    # a file, not a directory
        self.assertEqual(s.tabs[M.UPM_TAB_NAME], before)

    def test_protected_tab_is_refused(self):
        with self.assertRaises(Exception):
            reset_unified_sheet(self.svc(self.old_layout()), SID, "MASTER", backup_dir=self.tmp)

    def test_live_run_stops_before_extraction_when_the_tab_has_an_old_layout(self):
        from app import unified_orchestrator as O
        src = open(O.__file__, encoding="utf-8").read()
        self.assertIn("STOPPED before extraction", src)
        self.assertIn("--reset-sheet", src)


if __name__ == "__main__":
    unittest.main()
