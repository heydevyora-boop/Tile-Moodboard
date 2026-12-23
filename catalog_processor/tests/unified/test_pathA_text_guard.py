"""Command-line catalogue pipeline (app/catalog_pipeline.py, run_catalog.py, run_all_catalogs.py): legacy / Gemini-guessed
product text must never reach an output (Google Sheets row, report JSON/CSV). Unified Metadata Engine = only text source."""
import ast
import csv
import json
import os
import pathlib
import tempfile
import sys
import unittest
from unittest import mock

from app.unified_text_guard import CATALOGUE_TEXT_FIELDS, strip_catalogue_text, strip_catalogue_text_all

CP = pathlib.Path(__file__).resolve().parents[2]
LEGACY = {"processing_id": "p1", "product_id": "B-C-0001", "brand": "Seron", "catalog_name": "Cat", "pdf_name": "c.pdf",
          "page": 3, "image_index": 7, "drive_url": "https://drive/x", "status": "COMPLETE", "confidence": 0.9,
          "product_name": "GUESSED NAME", "product_code": "GUESS-1", "dimensions": "600x600", "matched_product": "OTHER"}


_BEFORE = set(sys.modules)


def tearDownModule():
    # importing the command-line pipeline loads cv2 / Google libs; do not leak them into other tests
    for name in list(sys.modules):
        if name not in _BEFORE and (name.split(".")[0] in {"google", "googleapiclient", "google_auth_oauthlib", "tenacity",
                "cv2", "imagehash", "fitz", "pymupdf"} or name.startswith("app.")):
            sys.modules.pop(name, None)


def have_pipeline():
    os.environ.setdefault("GEMINI_API_KEY", "offline-test-placeholder")     # import-time check only; no call is ever made
    try:
        import app.catalog_pipeline  # noqa: F401
        return True
    except Exception:                                   # noqa: BLE001 -- cv2/imagehash/... not installed in this venv
        return False


class Guard(unittest.TestCase):
    def test_every_text_field_is_blanked_and_original_untouched(self):
        rec = {k: "X" for k in CATALOGUE_TEXT_FIELDS}
        rec.update({"product_id": "ID", "drive_url": "U", "page": 1})
        out = strip_catalogue_text(rec)
        for k in CATALOGUE_TEXT_FIELDS:
            self.assertEqual(out[k], "", k)
        self.assertEqual((out["product_id"], out["drive_url"], out["page"]), ("ID", "U", 1))
        self.assertEqual(rec["product_name"], "X")

    def test_missing_fields_are_not_invented(self):
        self.assertNotIn("product_name", strip_catalogue_text({"product_id": "1"}))

    def test_list_helper(self):
        self.assertEqual([r["product_name"] for r in strip_catalogue_text_all([LEGACY, LEGACY])], ["", ""])


class WiredIntoEveryOutputBoundary(unittest.TestCase):
    """Static: the guard runs before the first use of the record / results in each output function."""

    def fn(self, name):
        tree = ast.parse((CP / "app" / "catalog_pipeline.py").read_text(encoding="utf-8"))
        return next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)

    def test_append_sheet_record_strips_first(self):
        src = ast.get_source_segment((CP / "app" / "catalog_pipeline.py").read_text(encoding="utf-8"), self.fn("_append_sheet_record"))
        self.assertLess(src.index("strip_catalogue_text(record)"), src.index("record.get("))

    def test_save_report_strips_before_writing(self):
        src = ast.get_source_segment((CP / "app" / "catalog_pipeline.py").read_text(encoding="utf-8"), self.fn("save_report"))
        self.assertLess(src.index("strip_catalogue_text_all(results)"), src.index("json.dumps"))
        self.assertLess(src.index("strip_catalogue_text_all(results)"), src.index("writer.writerows"))

    def test_runners_have_no_catalogue_text_writers(self):
        for f in ("run_catalog.py", "run_all_catalogs.py"):
            tree = ast.parse((CP / "app" / f).read_text(encoding="utf-8"))
            names = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
            for k in ("product_name", "tile_name", "product_code", "dimensions"):
                self.assertNotIn(k, names, f"{f} writes {k}")


class OnlyTheOutputBoundariesChanged(unittest.TestCase):
    BASE = "b739284a"      # last commit before the command-line pipeline guard

    def test_all_other_catalog_pipeline_functions_are_identical(self):
        import shutil
        import subprocess
        if not shutil.which("git"):
            self.skipTest("git not available")
        out = subprocess.run(["git", "show", f"{self.BASE}:catalog_processor/app/catalog_pipeline.py"], capture_output=True,
                             text=True, cwd=CP.parent)
        if out.returncode != 0:
            self.skipTest("base commit not available")
        old = {n.name: ast.dump(n) for n in ast.parse(out.stdout).body if isinstance(n, ast.FunctionDef)}
        new = {n.name: ast.dump(n) for n in ast.parse((CP / "app" / "catalog_pipeline.py").read_text(encoding="utf-8")).body
               if isinstance(n, ast.FunctionDef)}
        # added: one numpy-safe JSON fallback (a numpy int64 page index made every finished product fail after its Drive upload) and
        # four small helpers of the product-identity check (a size is not a product code; a series title is not a product name;
        # the brand is not a product name -- it made every nameless page of one brand a DUPLICATE_PRODUCT matched_by=BRAND_NAME)
        self.assertEqual(set(new) - set(old), {"_json_default", "_identity_words", "is_size_only_code", "is_catalogue_title_name",
                                               "is_brand_as_product_name", "printed_product_at"})
        self.assertEqual(set(old) - set(new), set())
        self.assertEqual(sorted(k for k in old if old[k] != new[k]),
                         sorted(["_append_sheet_record", "_append_source_reference", "_save_page_duplicate_reference",
                                 "_save_json_file", "_upload_catalog_source_manifest", "build_identity_keys",
                                 "find_existing_product", "process_primary_product", "save_report"]))
        for name in ("_save_json_file", "_append_source_reference", "_upload_catalog_source_manifest", "save_report"):
            self.assertIn("_json_default", new[name], name)       # the ONLY change in those four: json writers take default=_json_default

    def base_and_now(self):
        import shutil
        import subprocess
        if not shutil.which("git"):
            self.skipTest("git not available")
        out = subprocess.run(["git", "show", f"{self.BASE}:catalog_processor/app/catalog_pipeline.py"], capture_output=True,
                             text=True, cwd=CP.parent)
        if out.returncode != 0:
            self.skipTest("base commit not available")
        return out.stdout, (CP / "app" / "catalog_pipeline.py").read_text(encoding="utf-8")

    @staticmethod
    def _calls(src, name):
        import collections
        node = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == name)
        c: "collections.Counter[str]" = collections.Counter()
        for n in ast.walk(node):
            if isinstance(n, ast.Call):
                c[ast.unparse(n.func)] += 1
        return c

    def test_nothing_the_extractor_did_was_taken_away(self):
        """Every call the two changed extractor functions made at the base is still made, and the additions are exactly the
        catalogue title passed to the identity check and the printed-name question asked before a picture is thrown away."""
        old_src, new_src = self.base_and_now()
        added = {"process_primary_product": {"_print_candidate_status": 1, "hierarchy.get": 2, "printed_product_at": 1},
                 "_save_page_duplicate_reference": {"hierarchy.get": 1},
                 "build_identity_keys": {"is_size_only_code": 1, "is_catalogue_title_name": 1,
                                         "is_brand_as_product_name": 1},
                 "find_existing_product": {}}
        for name, expect in added.items():
            a, b = self._calls(old_src, name), self._calls(new_src, name)
            self.assertEqual({k: b[k] - a.get(k, 0) for k in b if b[k] > a.get(k, 0)}, expect, name)
            self.assertEqual({k: a[k] - b.get(k, 0) for k in a if a[k] > b.get(k, 0)}, {}, f"{name}: calls removed")

    def test_a_picture_is_kept_only_when_the_catalogue_prints_a_name_at_its_place(self):
        _, new_src = self.base_and_now()
        node = next(n for n in ast.parse(new_src).body if isinstance(n, ast.FunctionDef) and n.name == "process_primary_product")
        src = ast.get_source_segment(new_src, node)
        self.assertLess(src.index("printed_name = printed_product_at"), src.index("if not printed_name:"))
        self.assertIn("STATUS_GEMINI_REJECTED", src.split("if not printed_name:")[1].split("\"KEPT\"")[0])
        # the lookup is off unless the metadata engine sets it, and it can never raise into the extractor
        reader = next(n for n in ast.parse(new_src).body if isinstance(n, ast.FunctionDef) and n.name == "printed_product_at")
        body = ast.get_source_segment(new_src, reader)
        self.assertIn("if lookup is None:", body)
        self.assertIn("except Exception:", body)
        self.assertIn("UNIFIED_PRINTED_PRODUCT_AT = None", new_src)

    def test_the_identity_helpers_keep_their_guards(self):
        _, new_src = self.base_and_now()

        def seg(name):
            node = next(n for n in ast.parse(new_src).body if isinstance(n, ast.FunctionDef) and n.name == name)
            return ast.get_source_segment(new_src, node)
        keys = seg("build_identity_keys")
        self.assertIn("catalogue_text=None", keys)
        self.assertIn("is_size_only_code(product_code)", keys)
        self.assertIn("is_catalogue_title_name(product_name, catalogue_text)", keys)
        self.assertIn("catalogue_text=None", seg("find_existing_product"))


@unittest.skipUnless(have_pipeline(), "app.catalog_pipeline is not importable in this venv (cv2 / imagehash / ...)")
class Behaviour(unittest.TestCase):
    def test_report_json_and_csv_carry_no_legacy_text(self):
        import app.catalog_pipeline as cp
        with tempfile.TemporaryDirectory() as t:
            jp, cpath = cp.save_report([dict(LEGACY)], t)
            row = json.loads(pathlib.Path(jp).read_text(encoding="utf-8"))[0]
            with open(cpath, newline="", encoding="utf-8-sig") as f:
                crow = next(csv.DictReader(f))
        for k in ("product_name", "product_code", "dimensions", "matched_product"):
            self.assertEqual(row[k], "", k)
            self.assertEqual(crow.get(k, ""), "", k)
        self.assertEqual((row["product_id"], row["drive_url"], crow["product_id"]), ("B-C-0001", "https://drive/x", "B-C-0001"))

    def test_sheet_row_has_no_legacy_text_and_keeps_ids(self):
        import app.catalog_pipeline as cp
        captured = {}

        class Exec:
            def __init__(self, v=None): self.v = v
            def execute(self): return self.v or {"values": [["h"]]}

        class Values:
            def get(self, **kw): return Exec()
            def update(self, **kw): return Exec()
            def append(self, **kw):
                captured["row"] = kw["body"]["values"][0]
                return Exec()

        class Svc:
            def spreadsheets(self): return self
            def values(self): return Values()

        with mock.patch.object(cp, "SPREADSHEET_ID", "sheet-id"), mock.patch.object(cp, "get_sheets_service", lambda: Svc()), \
                mock.patch.object(cp, "_get_cached_sheets_service", lambda: Svc()):
            self.assertTrue(cp._append_sheet_record(dict(LEGACY)))
        row = captured["row"]
        for bad in ("GUESSED NAME", "GUESS-1", "600x600"):
            self.assertNotIn(bad, row)
        self.assertIn("B-C-0001", row)
        self.assertIn("https://drive/x", row)

    def test_old_drive_sheets_path_gets_blank_tile_name(self):
        import app.catalog_pipeline as cp
        seen = {}
        with mock.patch.object(cp, "SPREADSHEET_ID", ""), mock.patch.object(cp, "append_product_row", lambda **kw: seen.update(kw)):
            cp._append_sheet_record(dict(LEGACY))
        self.assertEqual(seen["tile_name"], "")
        self.assertEqual(seen["product_id"], "B-C-0001")


if __name__ == "__main__":
    unittest.main()
