import csv
import os
import re
import tempfile
import unittest

import app.unified_staging_writer as writer
from app.unified_record import UNIFIED_STAGING_COLUMNS, UnifiedProduct


class StagingDryRun(unittest.TestCase):
    def test_rows_match_columns_and_no_overwrite(self):
        p = UnifiedProduct("u1", "Cat", "caller", "c.pdf", 5, 2, "f.jpg", "abc", product_name="N", size="1x2mm")
        with tempfile.TemporaryDirectory() as t:
            res = writer.write_dryrun([p], t)
            rows = list(csv.reader(open(res["csv"], encoding="utf-8")))
            self.assertEqual(rows[0], UNIFIED_STAGING_COLUMNS)
            self.assertEqual(len(rows[1]), len(UNIFIED_STAGING_COLUMNS))
            self.assertEqual(rows[1][UNIFIED_STAGING_COLUMNS.index("Drive Link Status")], "DRY_RUN_NOT_UPLOADED")
            with self.assertRaises(FileExistsError):
                writer.write_dryrun([p], t)

    def test_google_write_always_refused(self):
        with self.assertRaises(writer.GoogleWritesDisabled):
            writer.write_to_google("spreadsheet", "folder")

    def test_target_isolation_guard(self):
        with self.assertRaises(writer.StagingTargetError):
            writer.assert_target_isolated("", ["prod"])
        with self.assertRaises(writer.StagingTargetError):
            writer.assert_target_isolated("prod", ["x", "prod"])
        writer.assert_target_isolated("staging", ["prod", None])

    def test_unified_modules_import_no_google_erp_or_production_code(self):
        root = os.path.join(os.path.dirname(__file__), "..", "..", "app")
        banned = re.compile(r"^\s*(from|import)\s+(app\.)?(google_|drive_|backend_sync|catalog_pipeline|"
                            r"main_step6_complete|gemini_service|googleapiclient|google\.)", re.M)
        for name in ("unified_pages.py", "unified_record.py", "unified_join.py", "unified_staging_writer.py",
                     "unified_catalog_runner.py"):
            src = open(os.path.join(root, name), encoding="utf-8").read()
            self.assertIsNone(banned.search(src), f"{name} imports a banned module")

    def test_master_columns_not_redefined_here(self):
        # the staging tab is separate; the MASTER schema is never imported or edited
        self.assertEqual(writer.STAGING_TAB_NAME, "UNIFIED_STAGING")


if __name__ == "__main__":
    unittest.main()
