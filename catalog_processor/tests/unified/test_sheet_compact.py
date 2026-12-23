"""Rows cleared by hand leave EMPTY rows behind, and new products land in that gap.

The owner's tab: a block of rows, hundreds of empty rows, then more rows to 773. Their run reported
PUBLISH_VERIFIED at row 34 -- true, and invisible to anyone looking at the end of the sheet.
"""
import os
import tempfile
import unittest

from app.unified_product_master import UPM_COLUMNS, UPM_TAB_NAME
from app.unified_sheet_compact import blank_runs, compact_unified_sheet, plan_compaction
from tests.unified.fakes_google import FakeGoogleService


def row(uid):
    r = [""] * len(UPM_COLUMNS)
    r[0] = uid
    return r


def owners_tab(head=32, gap=727, tail=13):
    """header, `head` rows of data, `gap` empty rows, `tail` rows of data."""
    return [list(UPM_COLUMNS)] + [row(f"PROD-A{i}") for i in range(head)] + \
           [[] for _ in range(gap)] + [row(f"PROD-B{i}") for i in range(tail)]


class Runs(unittest.TestCase):
    def test_the_gap_is_found_with_its_physical_row_numbers(self):
        body = owners_tab()[1:]
        self.assertEqual(blank_runs(body), [(34, 760)])          # row 1 is the header, data starts at row 2

    def test_a_row_with_one_character_anywhere_is_not_empty(self):
        self.assertEqual(blank_runs([[], ["", " x "], []]), [(2, 2), (4, 4)])

    def test_whitespace_only_counts_as_empty(self):
        self.assertEqual(blank_runs([["  ", "\t"]]), [(2, 2)])

    def test_a_tab_with_no_gap_has_no_runs(self):
        self.assertEqual(blank_runs([row("A"), row("B")]), [])


class Compact(unittest.TestCase):
    def setUp(self):
        self.svc = FakeGoogleService({UPM_TAB_NAME: owners_tab()})
        self.dir = tempfile.mkdtemp()

    def test_the_plan_reports_the_shape_of_the_owners_tab_and_writes_nothing(self):
        before = [list(r) for r in self.svc.tabs[UPM_TAB_NAME]]
        p = plan_compaction(self.svc, "TEST", UPM_TAB_NAME)
        self.assertEqual(p["rows_with_data"], 45)                # 32 + 13
        self.assertEqual(p["last_row"], 773)
        self.assertEqual(p["blank_rows"], 727)
        self.assertEqual(p["blank_runs"], [(34, 760)])
        self.assertEqual(self.svc.tabs[UPM_TAB_NAME], before)    # read-only
        self.assertFalse(any(c[0] == "values.update" for c in self.svc.calls))

    def test_only_the_empty_rows_are_deleted_and_every_product_id_survives(self):
        before = [r[0] for r in self.svc.tabs[UPM_TAB_NAME][1:] if r and str(r[0]).strip()]
        res = compact_unified_sheet(self.svc, "TEST", UPM_TAB_NAME, backup_dir=self.dir)
        self.assertEqual(res["compacted"], "done")
        self.assertEqual(res["deleted_rows"], 727)
        after = [r[0] for r in self.svc.tabs[UPM_TAB_NAME][1:] if r and str(r[0]).strip()]
        self.assertEqual(after, before)                          # same products, same order, nothing rewritten
        self.assertEqual(len(self.svc.tabs[UPM_TAB_NAME]), 46)   # header + 45 rows, no gap
        self.assertEqual(res["next_row"], 47)

    def test_a_backup_of_the_whole_tab_is_written_before_anything_is_deleted(self):
        res = compact_unified_sheet(self.svc, "TEST", UPM_TAB_NAME, backup_dir=self.dir)
        self.assertTrue(os.path.isfile(res["backup"]))
        with open(res["backup"], encoding="utf-8") as fh:
            self.assertIn("PROD-A0", fh.read())

    def test_nothing_happens_when_there_is_no_gap(self):
        svc = FakeGoogleService({UPM_TAB_NAME: [list(UPM_COLUMNS), row("PROD-1"), row("PROD-2")]})
        res = compact_unified_sheet(svc, "TEST", UPM_TAB_NAME, backup_dir=self.dir)
        self.assertEqual(res["compacted"], "not_needed")
        self.assertEqual(res["deleted_rows"], 0)
        self.assertEqual(res["backup"], "")
        self.assertEqual(len(svc.tabs[UPM_TAB_NAME]), 3)

    def test_no_other_tab_is_read_or_written(self):
        svc = FakeGoogleService({"MASTER": [["x"]], UPM_TAB_NAME: owners_tab(head=2, gap=3, tail=2)})
        compact_unified_sheet(svc, "TEST", UPM_TAB_NAME, backup_dir=self.dir)
        self.assertEqual(svc.tabs["MASTER"], [["x"]])
        touched = {c[1] for c in svc.calls if c[0].startswith("values.")}
        self.assertNotIn("MASTER", touched)

    def test_no_spreadsheet_is_ever_created(self):
        compact_unified_sheet(self.svc, "TEST", UPM_TAB_NAME, backup_dir=self.dir)
        self.assertFalse(any(c[0] == "SPREADSHEET_CREATE" for c in self.svc.calls))


if __name__ == "__main__":
    unittest.main()
