"""Automated inventory: a NEW catalogue entry point cannot bypass the Unified Metadata Engine unnoticed.

Static (no heavy imports), so it runs everywhere. It fails when
  * a file with an ``if __name__ == "__main__"`` block is in neither list of app/unified_entry_points.py,
  * a registered catalogue entry point lost its routing marker,
  * a file outside the allow-list calls an extraction function directly or imports the raw pipeline entry
    (``process_catalog`` from app.catalog_pipeline, ``process_drive`` from main_step6_complete),
  * a legacy MASTER row writer (append_product ...) is called anywhere new.
"""
import ast
import fnmatch
import pathlib
import re
import unittest

from app import unified_entry_points as EP

CP = pathlib.Path(__file__).resolve().parents[2]            # .../catalog_processor
REPO = CP.parent
SKIP_DIRS = {"staging_names", "output", "__pycache__", "node_modules", "venv", ".venv", "tests", "single_catalog", "assets"}
MAIN_RE = re.compile(r'^if\s+__name__\s*==\s*["\']__main__["\']\s*:', re.M)


def iter_py(root, skip_tests=True):
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts[:-1]):
            continue
        if skip_tests and any(fnmatch.fnmatch(p.name, pat) for pat in EP.TEST_FILE_PATTERNS):
            continue
        yield p


def rel_of(p):
    try:
        return p.relative_to(CP).as_posix()
    except ValueError:
        return "../" + p.relative_to(REPO).as_posix().replace("catalog_processor/", "")


def candidates():
    files = list(iter_py(CP)) + [REPO / "backend" / "python" / "extract.py", REPO / "backend" / "python" / "unified_text.py"]
    seen = {}
    for p in files:
        seen[rel_of(p)] = p
    return seen


def unclassified(texts):
    """{rel: source} -> the entry points (files with a __main__ block) that are in neither registry list."""
    return [rel for rel, text in texts.items() if MAIN_RE.search(text)
            and rel not in EP.CATALOGUE_ENTRY_POINTS and rel not in EP.NON_CATALOGUE_ENTRY_POINTS]


class Inventory(unittest.TestCase):
    def test_a_new_unregistered_entry_point_would_be_caught(self):
        fake = {"app/run_new_catalog.py": 'def main():\n    pass\n\nif __name__ == "__main__":\n    main()\n',
                "app/helper_lib.py": "def f():\n    return 1\n",
                "usb_agent.py": 'if __name__ == "__main__":\n    pass\n'}
        self.assertEqual(unclassified(fake), ["app/run_new_catalog.py"])

    def test_every_main_block_is_classified(self):
        unknown = unclassified({rel: p.read_text(encoding="utf-8", errors="ignore") for rel, p in candidates().items()})
        self.assertEqual(unknown, [], "new entry point(s) not classified in app/unified_entry_points.py -- route catalogue "
                                      "commands through app/unified_orchestrator.py or declare them non-catalogue with a reason")

    def test_registry_has_no_stale_paths_and_no_overlap(self):
        for rel in list(EP.CATALOGUE_ENTRY_POINTS) + list(EP.NON_CATALOGUE_ENTRY_POINTS):
            self.assertTrue((CP / rel).resolve().is_file(), f"{rel} is registered but does not exist")
        self.assertEqual(set(EP.CATALOGUE_ENTRY_POINTS) & set(EP.NON_CATALOGUE_ENTRY_POINTS), set())
        for rel, reason in EP.NON_CATALOGUE_ENTRY_POINTS.items():
            self.assertGreater(len(reason), 10, rel)

    def test_every_catalogue_entry_point_keeps_its_routing_marker(self):
        for rel, (_pipeline, _how, markers) in EP.CATALOGUE_ENTRY_POINTS.items():
            text = (CP / rel).resolve().read_text(encoding="utf-8")
            for m in markers:
                self.assertIn(m, text, f"{rel} no longer routes through the unified orchestration ({m!r} missing)")

    def test_no_file_calls_an_extraction_function_directly_unless_allow_listed(self):
        names = {"process_catalog", "process_drive", "process_pdf", "extract_images_from_pdf", "extract_pdf_images"}
        offenders = []
        for rel, p in candidates().items():
            if rel in EP.DIRECT_EXTRACTION_CALLERS:
                continue
            try:
                tree = ast.parse(p.read_text(encoding="utf-8", errors="ignore"))
            except SyntaxError:
                continue
            for n in ast.walk(tree):
                if isinstance(n, ast.Call):
                    f = n.func
                    called = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else None)
                    if called in names:
                        offenders.append(f"{rel}:{n.lineno}: {called}()")
        self.assertEqual(offenders, [], "direct call of an extraction function outside the unified orchestration")

    def test_raw_pipeline_entry_points_are_never_imported_by_commands(self):
        raw = {("app.catalog_pipeline", "process_catalog"), ("main_step6_complete", "process_drive")}
        allowed = {"app/unified_orchestrator.py", "app/unified_usb_hook.py", "app/catalog_pipeline.py"}   # the wrappers import raw
        offenders = []
        for rel, p in candidates().items():
            if rel in allowed:
                continue
            try:
                tree = ast.parse(p.read_text(encoding="utf-8", errors="ignore"))
            except SyntaxError:
                continue
            for n in ast.walk(tree):
                if isinstance(n, ast.ImportFrom):
                    for a in n.names:
                        if (n.module, a.name) in raw:
                            offenders.append(f"{rel}:{n.lineno}: imports raw {a.name}")
        self.assertEqual(offenders, [])

    def test_main_step6_pipeline_mode_goes_through_the_hook_not_bare_process_drive(self):
        tree = ast.parse((CP / "main_step6_complete.py").read_text(encoding="utf-8"))
        main = [n for n in tree.body if isinstance(n, ast.If) and "__name__" in ast.dump(n.test)][-1]
        calls = [n for n in ast.walk(main) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
        names = [c.func.id for c in calls]
        self.assertIn("process_drive_with_unified", names)
        self.assertNotIn("process_drive", names, "`--pipeline` must not call the bare legacy process_drive")

    def test_legacy_master_row_writers_are_only_reachable_from_the_legacy_extractors(self):
        pat = re.compile(r"\b(append_product|append_product_row|append_brand|append_catalog)\s*\(")
        allowed = {"main_step6_complete.py": "persist_tile compatibility row (text blank, image/Drive columns only)",
                   "app/catalog_pipeline.py": "pipeline log row via _append_sheet_record (text stripped by unified_text_guard)",
                   "app/google_services.py": "the writer definitions", "app/drive_sheets.py": "the writer definitions",
                   "diagnose_sheet_write.py": "labelled connectivity test row", "app/unified_dry_run.py": "dry-run recorder"}
        offenders = []
        for rel, p in candidates().items():
            if rel in allowed:
                continue
            for i, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                code = line.split("#", 1)[0]
                if pat.search(code) and not code.lstrip().startswith(("def ", "class ", "from ", "import ")):
                    offenders.append(f"{rel}:{i}")
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
