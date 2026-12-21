"""Inventory of every place that writes catalogue product text to Google Sheets / the backend. A NEW call site fails this
test until it is reviewed against the rule 'Unified Metadata Engine is the only source of catalogue product text'."""
import ast
import pathlib
import unittest

CP = pathlib.Path(__file__).resolve().parents[2]
SINKS = {"append_product", "append_product_row", "sync_master_product_to_backend", "_append_sheet_record"}
SKIP_DIRS = {"tests", "staging_names", ".venv", "venv", "__pycache__", "api"}

# (file relative to catalog_processor, enclosing function) -> why it is safe
REVIEWED = {
    ("main_step6_complete.py", "process_pdf"): "encloses persist_tile (nested function)",
    ("main_step6_complete.py", "persist_tile"): "USB path: product_name/size/collection sent blank (test_extractor_preservation)",
    ("app/catalog_pipeline.py", "_append_sheet_record"): "command-line path: record stripped by unified_text_guard first",
    ("app/catalog_pipeline.py", "_save_and_sheet"): "calls guarded _append_sheet_record",
    ("app/catalog_pipeline.py", "process_primary_product"): "calls guarded _append_sheet_record",
    ("app/catalog_pipeline.py", "process_catalog"): "calls guarded _append_sheet_record",
    ("diagnose_sheet_write.py", "main"): "manual diagnostic that writes one fixed 'DIAGNOSTIC TEST ROW'; not a catalogue run",
}


def call_sites():
    found = {}
    for path in CP.rglob("*.py"):
        rel = path.relative_to(CP)
        if set(rel.parts) & SKIP_DIRS or path.name.startswith("test_") or "unified_" in path.name:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            for node in ast.walk(fn):
                if isinstance(node, ast.Call):
                    f = node.func
                    name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
                    if name in SINKS and node.lineno >= fn.lineno:
                        found.setdefault((rel.as_posix(), fn.name), set()).add(name)
    return found


class SinkInventory(unittest.TestCase):
    def test_every_catalogue_sink_call_site_has_been_reviewed(self):
        sites = call_sites()
        unreviewed = {k: v for k, v in sites.items() if k not in REVIEWED and k[0] != "app/google_services.py"
                      and k[0] != "app/drive_sheets.py"}
        self.assertEqual(unreviewed, {}, "new catalogue writer call site(s): review for the engine-only text rule")

    def test_reviewed_entries_still_exist(self):
        sites = call_sites()
        for key in REVIEWED:
            if key[0] in ("diagnose_sheet_write.py",):
                continue
            self.assertIn(key, sites, f"stale inventory entry {key}")


if __name__ == "__main__":
    unittest.main()
