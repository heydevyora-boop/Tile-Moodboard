"""True local dry-run for the unified catalogue workflow.

The legacy pipeline (main_step6_complete.process_drive) writes to the outside world on its own: Drive folders and
uploads, the MASTER / BRANDS / CATALOGS tabs, the backend Tile table and the processed-files table. Skipping only the
final UNIFIED_PRODUCT_MASTER writer therefore does NOT make a run safe -- that is exactly how a "dry-run" still uploaded
images and filled MASTER.

``dry_run_boundaries`` swaps every one of those external boundaries, ON THE LEGACY MODULE ITSELF and for the duration
of one call, for a recorder. The extraction algorithm (PDF reading, Gemini image validation, cropping, quality filters,
duplicate detection, image files on local disk) runs unchanged; only what leaves the machine is replaced:

  * Drive / Sheets service getters  -> an object that raises on ANY use (so a stray call is loud, never silent)
  * ensure_master_workbook, append_brand, append_catalog, append_product, get_or_create_folder -> recorded no-ops
  * upload_file -> recorded; returns NO url (a fake URL is never invented)
  * backend master-sync, preflight, processed-files table -> recorded no-ops
  * the same functions on app.google_services / app.backend_sync and googleapiclient's ``build`` -> raise

Gemini image validation (a read-only API call the extractor already makes) is deliberately NOT replaced.
"""
from __future__ import annotations

import contextlib
from collections import Counter
from typing import Any, Dict, Iterator, List


class DryRunViolation(RuntimeError):
    """Something tried to reach Google / the backend during a dry-run."""


class _Blocked:
    def __init__(self, what: str):
        self._what = what

    def __getattr__(self, name: str) -> Any:
        raise DryRunViolation(f"dry-run: {self._what}.{name} was used; no external service may be touched")

    def __bool__(self) -> bool:      # keep `if service:` style checks working
        return True


class DryRunRecorder:
    def __init__(self) -> None:
        self.suppressed: Counter = Counter()
        self.uploads: List[Dict[str, Any]] = []
        self.master_rows: int = 0

    def hit(self, name: str) -> None:
        self.suppressed[name] += 1

    def summary(self) -> Dict[str, Any]:
        return {"suppressed_external_calls": dict(self.suppressed), "planned_uploads": len(self.uploads),
                "planned_master_compat_rows": self.master_rows}


def _raiser(name: str):
    def _fn(*args: Any, **kwargs: Any):
        raise DryRunViolation(f"dry-run: {name}() is blocked; no external write is allowed")
    _fn.__name__ = f"blocked_{name}"
    return _fn


LEGACY_NAMES = ("get_drive_service", "get_sheets_service", "ensure_master_workbook", "get_or_create_folder", "upload_file",
                "append_brand", "append_catalog", "append_product", "sync_master_product_to_backend",
                "preflight_internal_sync", "mark_processed")
# app.catalog_pipeline (run_catalog.py / run_all_catalogs.py): its Drive/Sheets entry points and persistent registries
CLI_PIPELINE_NAMES = ("get_drive_service", "get_sheets_service", "_get_cached_drive_service", "_get_cached_sheets_service",
                      "ensure_drive_catalog_structure", "_remove_empty_legacy_drive_status_folders", "_find_or_create_drive_folder",
                      "_drive_upload_file", "_upload_catalog_source_manifest", "_append_sheet_record", "append_product_row")
CLI_PIPELINE_REGISTRY_CONSTANTS = ("DUPLICATE_REGISTRY_FILE", "OLD_DUPLICATE_REGISTRY_FILE", "PRODUCT_REGISTRY_FILE",
                                   "SOURCE_HASH_REGISTRY_FILE", "SOURCE_REFERENCE_REGISTRY_FILE", "DRIVE_FOLDER_REGISTRY_FILE")
GOOGLE_SERVICES_NAMES = ("get_drive_service", "get_sheets_service", "ensure_master_workbook", "get_or_create_folder",
                         "upload_file", "append_brand", "append_catalog", "append_product", "append_unique_row")
BACKEND_SYNC_NAMES = ("sync_master_product_to_backend",)


@contextlib.contextmanager
def dry_run_boundaries(legacy_mod: Any, rec: DryRunRecorder, kind: str = "usb") -> Iterator[DryRunRecorder]:
    """``kind`` = "usb" (main_step6_complete) or "cli" (app.catalog_pipeline)."""
    def noop(name: str, ret: Any = None):
        def _fn(*args: Any, **kwargs: Any):
            rec.hit(name)
            return ret
        return _fn

    def upload(drive_service: Any, path: Any, folder_id: Any = None, *args: Any, **kwargs: Any):
        rec.hit("upload_file")
        rec.uploads.append({"local_path": str(path), "planned_folder": "DRY_RUN"})
        return {"id": "", "webViewLink": ""}        # NO url: nothing was uploaded, nothing is invented

    def append_product(*args: Any, **kwargs: Any):
        rec.hit("append_product")
        rec.master_rows += 1
        return True

    replacements = {
        "get_drive_service": lambda *a, **k: _Blocked("drive_service"),
        "get_sheets_service": lambda *a, **k: _Blocked("sheets_service"),
        "ensure_master_workbook": noop("ensure_master_workbook"),
        "get_or_create_folder": noop("get_or_create_folder", "DRY_RUN_FOLDER"),
        "upload_file": upload,
        "append_brand": noop("append_brand", True),
        "append_catalog": noop("append_catalog", True),
        "append_product": append_product,
        "sync_master_product_to_backend": noop("sync_master_product_to_backend", {"dry_run": True}),
        "preflight_internal_sync": lambda *a, **k: (True, "Tile sync : DRY-RUN -- backend sync is disabled"),
        "mark_processed": noop("mark_processed"),
    }
    def folders(*a: Any, **k: Any):
        rec.hit("ensure_drive_catalog_structure")
        return {key: "DRY_RUN_FOLDER" for key in ("brand_folder_id", "catalog_folder_id", "approved_folder_id",
                                                   "review_folder_id", "rejected_folder_id", "source_folder_id")}

    def cli_upload(file_path: Any, folder_id: Any = None, drive_service: Any = None, force_unique_name: bool = False):
        import os
        rec.hit("_drive_upload_file")
        rec.uploads.append({"local_path": str(file_path), "planned_folder": "DRY_RUN"})
        return {"id": "", "name": os.path.basename(str(file_path)), "url": "", "folder_id": folder_id}   # NO url

    def cli_row(*a: Any, **k: Any):
        rec.hit("_append_sheet_record")
        rec.master_rows += 1
        return True

    cli_replacements = {
        "get_drive_service": lambda *a, **k: _Blocked("drive_service"),
        "get_sheets_service": lambda *a, **k: _Blocked("sheets_service"),
        "_get_cached_drive_service": lambda *a, **k: _Blocked("drive_service"),
        "_get_cached_sheets_service": lambda *a, **k: _Blocked("sheets_service"),
        "ensure_drive_catalog_structure": folders,
        "_remove_empty_legacy_drive_status_folders": noop("_remove_empty_legacy_drive_status_folders"),
        "_find_or_create_drive_folder": noop("_find_or_create_drive_folder", "DRY_RUN_FOLDER"),
        "_drive_upload_file": cli_upload,
        "_upload_catalog_source_manifest": noop("_upload_catalog_source_manifest"),
        "_append_sheet_record": cli_row,
        "append_product_row": noop("append_product_row", True),
    }
    saved: List[Any] = []

    def swap(obj: Any, name: str, value: Any) -> None:
        if hasattr(obj, name):
            saved.append((obj, name, getattr(obj, name)))
            setattr(obj, name, value)

    scratch = None
    if kind == "cli":
        import os
        import shutil
        import tempfile
        # persistent duplicate/product/source registries: the run reads the REAL state but writes only to a scratch copy,
        # so a dry-run can never make a later live run think its images are "already seen"
        scratch = tempfile.mkdtemp(prefix="unified_dryrun_registries_")
        for const in CLI_PIPELINE_REGISTRY_CONSTANTS:
            cur = getattr(legacy_mod, const, None)
            if cur is None:
                continue
            target = os.path.join(scratch, os.path.basename(str(cur)))
            if os.path.isfile(str(cur)):
                shutil.copy2(str(cur), target)
            swap(legacy_mod, const, type(cur)(target) if not isinstance(cur, str) else target)
        replacements = cli_replacements
    for name, repl in replacements.items():
        swap(legacy_mod, name, repl)
    # any OTHER already-loaded module reaching for the same functions must fail loudly, never write. Modules that are not
    # loaded are NOT imported here (importing Google libraries just to block them would defeat the point).
    import sys
    for modname, names in (("app.google_services", GOOGLE_SERVICES_NAMES), ("app.backend_sync", BACKEND_SYNC_NAMES)):
        mod = sys.modules.get(modname)
        if mod is None:
            continue
        for name in names:
            swap(mod, name, _raiser(f"{modname}.{name}"))
    disc = sys.modules.get("googleapiclient.discovery")
    if disc is not None:
        swap(disc, "build", _raiser("googleapiclient.discovery.build"))
    try:
        yield rec
    finally:
        for obj, name, original in reversed(saved):
            setattr(obj, name, original)
        if scratch:
            import shutil
            shutil.rmtree(scratch, ignore_errors=True)


# --------------------------------------------------------------------------- local preview artifacts
def write_preview_artifacts(run_dir: str, header: List[str], rows: List[List[Any]], rejected: List[Dict[str, Any]],
                            rec: DryRunRecorder, summary: Dict[str, Any]) -> Dict[str, str]:
    """Local files a person can inspect instead of the Sheet. Same rows/validation a live run uses; nothing is uploaded."""
    import json
    import os
    os.makedirs(run_dir, exist_ok=True)
    out: Dict[str, str] = {}
    # 1) the exact 55-column rows
    xlsx = os.path.join(run_dir, "UNIFIED_PRODUCT_MASTER_PREVIEW.xlsx")
    try:
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = "UNIFIED_PRODUCT_MASTER"
        ws.append(list(header))
        for r in rows:
            ws.append(["" if v is None else v for v in r])
        wb.save(xlsx)
        out["preview"] = xlsx
    except ImportError:                                   # openpyxl missing: same rows as CSV, stated plainly
        import csv
        path = os.path.join(run_dir, "UNIFIED_PRODUCT_MASTER_PREVIEW.csv")
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(list(header))
            w.writerows(rows)
        out["preview"] = path
    # 2) what a live run would upload
    manifest = os.path.join(run_dir, "drive_upload_manifest.json")
    with open(manifest, "w", encoding="utf-8") as fh:
        json.dump({"mode": "DRY_RUN", "uploaded": 0, "planned": len(rec.uploads),
                   "note": "Nothing was uploaded. Drive URLs are unavailable in a dry-run and are never invented.",
                   "items": [{**u, "status": "DRY_RUN_PLANNED", "drive_url": None} for u in rec.uploads]}, fh, indent=1)
    out["manifest"] = manifest
    # 3) human-readable validation
    report = os.path.join(run_dir, "validation_report.md")
    lines = ["# Unified dry-run validation", "", f"- Mode: **DRY_RUN** (no Drive / Sheets / backend / database write)",
             f"- Rows prepared: **{len(rows)}** x {len(header)} columns", f"- Rows rejected: **{len(rejected)}**",
             f"- Planned Drive uploads: {len(rec.uploads)} (uploaded: 0)",
             f"- Suppressed external calls: {dict(rec.suppressed) or 'none'}",
             f"- Legacy MASTER compatibility rows suppressed: {rec.master_rows}", ""]
    for k, v in summary.items():
        lines.append(f"- {k}: {v}")
    if rejected:
        lines += ["", "## Rejected rows"] + [f"- {r.get('unified_id')}: {'; '.join(r.get('reasons', []))}" for r in rejected]
    with open(report, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    out["validation_report"] = report
    return out
