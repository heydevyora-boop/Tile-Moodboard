"""Inventory of every Python entry point of the catalogue processor, and how each one reaches the Unified Metadata Engine.

tests/unified/test_entry_point_inventory.py discovers every file with an ``if __name__ == "__main__"`` block (and every
direct caller of an extraction function) and FAILS when one is missing here -- so a new catalogue command cannot be added
without being routed through app/unified_orchestrator.py (or explicitly declared a non-catalogue tool with a reason).

Paths are relative to ``catalog_processor/`` (the web-upload script lives in ``../backend/python``).
"""
from typing import Dict, Tuple

# path -> (pipeline, how it is routed, source markers that must ALL be present)
CATALOGUE_ENTRY_POINTS: Dict[str, Tuple[str, str, Tuple[str, ...]]] = {
    "usb_agent.py": ("usb", "pen-drive watcher -> process_drive_with_unified",
                     ("from app.unified_usb_hook import process_drive_with_unified as process_drive",)),
    "run_folder.py": ("usb", "any folder -> process_drive_with_unified",
                      ("from app.unified_usb_hook import process_drive_with_unified",)),
    "main_step6_complete.py": ("usb", "`--pipeline` mode -> process_drive_with_unified (default mode is the FastAPI service)",
                               ("from app.unified_usb_hook import process_drive_with_unified", "legacy=process_drive")),
    "run_catalog.py": ("cli", "`python run_catalog.py` -> runs app/run_catalog.py (process_catalog_with_unified)",
                       ('runpy.run_module("app.run_catalog"',)),
    "run_all_catalogs.py": ("cli", "`python run_all_catalogs.py` -> runs app/run_all_catalogs.py (process_catalog_with_unified)",
                            ('runpy.run_module("app.run_all_catalogs"',)),
    "app/run_catalog.py": ("cli", "single PDF -> process_catalog_with_unified",
                           ("process_catalog_with_unified as process_catalog",)),
    "app/run_all_catalogs.py": ("cli", "every PDF -> process_catalog_with_unified",
                                ("process_catalog_with_unified as process_catalog",)),
    "app/run_production.py": ("cli", "runs `app.run_all_catalogs` (routed) then app.product_master (sheet/header setup only)",
                              ("app.run_all_catalogs",)),
    "../backend/python/extract.py": ("web", "web upload -> engine-only text (backend/python/unified_text.py)",
                                     ("unified_text",)),
    "app/product_name_backfill.py": ("ume", "the Unified Metadata Engine's own CLI", ()),
}

# path -> reason it is NOT a catalogue extraction workflow (behaviour preserved unchanged)
NON_CATALOGUE_ENTRY_POINTS: Dict[str, str] = {
    "api/index.py": "ASGI re-export of the visualization FastAPI app (Vercel); no catalogue processing",
    "app/check_scenes.py": "scene/visualization diagnostics",
    "app/drive_folders.py": "prints the expected Drive hierarchy; no writes",
    "app/drive_sheets.py": "Google connection self-test",
    "app/inheritance.py": "demo of the Finish/Budget inheritance resolver; no I/O",
    "app/master_pipeline_integration.py": "self-test that READS the MASTER context; writes nothing",
    "app/pdf_scanner.py": "lists PDFs on a drive; no extraction",
    "app/product_identification_test.py": "manual identification test script",
    "app/product_master.py": "creates/verifies sheet tabs and headers only; writes no product rows or text",
    "app/production_check.py": "environment variable check",
    "app/scene_angle_engine.py": "scene/visualization engine",
    "app/scene_image_generator.py": "scene/visualization engine",
    "app/scene_product_ai.py": "scene/visualization engine",
    "app/scene_product_cropper.py": "scene/visualization engine",
    "app/scene_product_detector.py": "scene/visualization engine",
    "diagnose_sheet_write.py": "connectivity diagnostic: writes ONE clearly labelled test row to prove Sheets access; "
                               "not a catalogue run, never invoked by any extraction command",
    "diagnostics/make_proof_sheets.py": "local proof-sheet generator",
    "diagnostics/stage_harness.py": "local stage harness",
    "v2_test.py": "obsolete Google connectivity test (imports a module that no longer exists at the root)",
}

# Test scripts that have a __main__ block are never entry points.
TEST_FILE_PATTERNS = ("test_*.py", "*_test.py")

# Files that may call an extraction function directly (everything else must go through the shared orchestrator).
DIRECT_EXTRACTION_CALLERS = {
    "main_step6_complete.py": "defines/calls the USB extractor (wrapped by process_drive_with_unified everywhere it is run)",
    "app/catalog_pipeline.py": "defines/calls the command-line extractor (wrapped by process_catalog_with_unified)",
    "app/unified_catalog_runner.py": "phase-1 LOCAL dry-run library (no Google/ERP call anywhere)",
    "app/run_all_catalogs.py": "calls process_catalog, which is the unified wrapper (import alias)",
    "app/run_catalog.py": "calls process_catalog, which is the unified wrapper (import alias)",
    "usb_agent.py": "calls process_drive, which is the unified wrapper (import alias)",
}
