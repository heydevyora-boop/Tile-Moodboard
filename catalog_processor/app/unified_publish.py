"""Final stage of the unified workflow: Drive hand-off -> UNIFIED_PRODUCT_MASTER -> MASTER text -> backend text.

Runs AFTER the existing pipeline finished a catalogue folder (extraction, Drive upload, MASTER row and backend Tile already
done exactly once by the legacy code) and after metadata + join + SKU. It never extracts images, never uploads to Drive
and never builds its own Google credentials.

Live behaviour needs BOTH ``UNIFIED_METADATA_ENABLED=true`` (hook) and ``UNIFIED_METADATA_DRY_RUN=false``. Otherwise it only
plans (no client is even built). Every live stage is independent and failure-isolated: an error in one stage is recorded in
the report and cannot break the legacy result or the other stages.

Stages
  1. Drive result per record: the legacy uploader's own response captured by ``DRIVE_UPLOAD_LISTENER`` (this run); for tiles
     the legacy pipeline skipped as already-uploaded, the URL is read back from the MASTER row (read-only). Strict join,
     never positional.
  2. UNIFIED_PRODUCT_MASTER (worksheet name from ``UNIFIED_PRODUCT_MASTER_WORKSHEET``): create if missing, refuse an
     incompatible header, idempotent upsert by Unified ID.
  3. MASTER: fill the engine-owned text cells of THIS run's rows (verified only; never overwrites a different value).
  4. Backend: complete the Tile text through the existing sync function (verified only; tiles uploaded in this run).
"""
from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from app.unified_backend_resync import resync_backend
from app.unified_drive_handoff import DriveResult, DriveResultCollector, index_master_rows, resolve_drive_result
from app.unified_master_enrichment import MASTER_TAB, MasterEnricher
from app.unified_product_master import WorksheetNameError, resolve_worksheet_name
from app.unified_sheets_writer import (ENV_SPREADSHEET_ID, SheetsApiClient, SpreadsheetConfigError, UnifiedSheetsWriter,
                                       check_worksheet, ensure_unified_tab, forbid_spreadsheet_creation, mask_id,
                                       resolve_spreadsheet_id)


ENV_MASTER_ENRICH = "UNIFIED_MASTER_ENRICH"
DRY_RUN_PLANNED = "DRY_RUN_PLANNED"


def master_enrich_enabled(env: Optional[Mapping[str, str]]) -> bool:
    """Writing engine text into the LEGACY MASTER tab is OFF unless explicitly requested (UNIFIED_MASTER_ENRICH=true).

    Product metadata belongs in UNIFIED_PRODUCT_MASTER. The legacy MASTER keeps only the compatibility row the existing
    pipeline always wrote (Product ID, page, image index, Drive URL, file name; text cells blank)."""
    return str((env or {}).get(ENV_MASTER_ENRICH, "")).strip().lower() in ("1", "true", "yes", "on")


def _stage(report: Dict[str, Any], name: str, fn: Callable[[], Any]) -> Any:
    try:
        out = fn()
        report[name] = out
        return out
    except Exception as exc:  # noqa: BLE001 -- isolated: one stage can never break another or the legacy result
        report[name] = {"error": f"{type(exc).__name__}: {exc}"}
        return None


def collect_drive_results(products: Sequence[Any], product_ids: Mapping[str, str], collector: Optional[DriveResultCollector],
                          master_index: Optional[Mapping[str, DriveResult]] = None, *,
                          planned_only: bool = False) -> Dict[str, DriveResult]:
    """``planned_only`` (true dry-run): nothing was uploaded, so every record is DRY_RUN_PLANNED with NO url -- a Drive URL
    is never invented."""
    out: Dict[str, DriveResult] = {}
    for p in products:
        pid = product_ids.get(p.unified_id)
        if planned_only:
            out[p.unified_id] = DriveResult(status=DRY_RUN_PLANNED, filename=getattr(p, "image_file", "") or "",
                                            source="dry-run: upload planned, not performed")
            continue
        r = resolve_drive_result(p, pid, collector) if collector is not None else DriveResult(status="DRIVE_RESULT_NOT_FOUND")
        if not r.linked and master_index:
            alt = resolve_drive_result(p, pid, dict(master_index))
            r = alt if alt.linked else r
        out[p.unified_id] = r
    return out


def publish_unified(products: Sequence[Any], product_ids: Mapping[str, str], *, collector: Optional[DriveResultCollector] = None,
                    env: Optional[Mapping[str, str]] = None, dry_run: bool = True, spreadsheet_id: Optional[str] = None,
                    service_factory: Optional[Callable[[], Any]] = None, backend_sync_fn: Optional[Callable[..., Any]] = None,
                    brand_by_uid: Optional[Mapping[str, str]] = None, extracted_at: Optional[str] = None,
                    planned_drive: bool = False) -> Dict[str, Any]:
    env = os.environ if env is None else env
    rep: Dict[str, Any] = {"dry_run": dry_run, "live_writes": False}
    try:
        worksheet = resolve_worksheet_name(env)
    except WorksheetNameError as exc:
        rep["worksheet"] = {"error": str(exc)}
        rep["publish_status"] = "FAILED"
        return rep                                   # a bad worksheet name must stop every Sheets write
    rep["worksheet"] = worksheet
    rep["spreadsheet"] = {"source": ENV_SPREADSHEET_ID + " (same id the existing MASTER writer uses)",
                          "id": mask_id(spreadsheet_id or ""), "tab_only": True, "creates_spreadsheet": False}
    if not dry_run:                                 # live: the existing spreadsheet MUST be identifiable, else stop
        try:
            spreadsheet_id = resolve_spreadsheet_id(env, spreadsheet_id)
            rep["spreadsheet"]["id"] = mask_id(spreadsheet_id)
        except SpreadsheetConfigError as exc:
            rep["configuration_error"] = str(exc)
            rep["live_writes"] = False
            rep["publish_status"] = "NOT_CONFIGURED"
            return rep                              # no client built, no Sheets/backend write, no replacement spreadsheet
    items = [(product_ids.get(p.unified_id), (brand_by_uid or {}).get(p.unified_id, ""), p) for p in products]

    if dry_run or not spreadsheet_id or service_factory is None:
        drive = collect_drive_results(products, product_ids, collector, planned_only=planned_drive)
        rep["drive_links"] = _count(r.status for r in drive.values())
        writer = UnifiedSheetsWriter()
        valid, rejected_rows = writer.prepare(products, product_ids=product_ids, drive_results=drive, extracted_at=extracted_at)
        rep["prepared_rows"] = [row for _uid, row in valid]          # the exact 55-column rows a live run would write
        rep["unified_product_master"] = writer.upsert(products, product_ids=product_ids, drive_results=drive,
                                                      extracted_at=extracted_at)
        rep["master_enrichment"] = plan_master_enrichment(items, enabled=master_enrich_enabled(env))
        rep["publish_status"] = "DRY_RUN"
        rep["backend_resync"] = resync_backend([(pid, b, p, drive.get(p.unified_id)) for pid, b, p in items], None, dry_run=True)
        if not dry_run:
            rep["note"] = "live requested but no spreadsheet id / service factory: stayed dry-run"
        return rep

    service = None
    try:
        service = service_factory()                 # the existing authentication path (app.google_services)
    except Exception as exc:  # noqa: BLE001
        rep["auth"] = {"error": f"{type(exc).__name__}: {exc}"}
        rep["publish_status"] = "FAILED"
        return rep
    service = forbid_spreadsheet_creation(service)   # the only structural change allowed is ONE new tab
    rep["live_writes"] = True

    master_index = _stage(rep, "master_readback", lambda: _readback(service, spreadsheet_id))
    drive = collect_drive_results(products, product_ids, collector, master_index if isinstance(master_index, dict) else None)
    rep["drive_links"] = _count(r.status for r in drive.values())

    def write_master_tab():
        plan = ensure_unified_tab(service, spreadsheet_id, tab=worksheet, create=True, allow_live_google=True)
        rep["worksheet_plan"] = plan
        if plan.get("schema") == "incompatible":
            return {"written": False, "reason": "worksheet header is incompatible; no rows were written", **plan}
        if plan.get("schema") in ("empty", "upgradable"):   # a new/empty tab gets its header; the 34-column one gets ONE new cell
            from app.unified_sheet_setup import ensure_header
            rep["header"] = ensure_header(service, spreadsheet_id, worksheet)
        writer = UnifiedSheetsWriter(SheetsApiClient(service, spreadsheet_id, worksheet), dry_run=False,
                                     spreadsheet_id=spreadsheet_id, production_ids=(), allow_live_google=True, delay=1)
        return writer.upsert(products, product_ids=product_ids, drive_results=drive, extracted_at=extracted_at)

    _stage(rep, "unified_product_master", write_master_tab)
    if master_enrich_enabled(env):                   # opt-in only: default keeps product text OUT of the legacy MASTER
        _stage(rep, "master_enrichment", lambda: MasterEnricher(service, spreadsheet_id, dry_run=False, allow_live_google=True,
                                                                delay=1).enrich([(pid, p) for pid, _b, p in items]))
    else:
        rep["master_enrichment"] = {"enabled": False, "text_writes": 0,
                                    "reason": f"{ENV_MASTER_ENRICH} is not true: product text goes only to the unified tab"}
    _stage(rep, "backend_resync", lambda: resync_backend([(pid, b, p, drive.get(p.unified_id)) for pid, b, p in items],
                                                         backend_sync_fn, dry_run=backend_sync_fn is None))
    rep["publish_status"] = live_publish_status(rep, len(products))
    return rep


def live_publish_status(rep: Mapping[str, Any], submitted: int) -> str:
    """SUCCESS only when the Sheets write is CONFIRMED by the writer's own counts -- never inferred from extraction or
    from the image upload succeeding. FAILED / PARTIAL / NOT_WRITTEN otherwise."""
    u = rep.get("unified_product_master")
    if not isinstance(u, Mapping) or u.get("error") or u.get("written") is False:
        return "FAILED"
    ok = int(u.get("inserted", 0)) + int(u.get("updated", 0)) + int(u.get("unchanged", 0))
    if u.get("errors"):
        return "PARTIAL" if ok else "FAILED"
    if u.get("rejected"):
        return "PARTIAL" if ok else "FAILED"
    return "SUCCESS" if (ok == submitted and submitted > 0) else ("NOTHING_TO_PUBLISH" if submitted == 0 else "PARTIAL")


def plan_master_enrichment(items, *, enabled: bool = False) -> Dict[str, Any]:
    """Dry-run MASTER plan without any client. Default (enrichment off): no legacy MASTER text write is planned."""
    from app.unified_master_enrichment import engine_values
    would = [pid for pid, _b, p in items if pid and engine_values(p)] if enabled else []
    return {"dry_run": True, "tab": MASTER_TAB, "enabled": enabled, "text_writes": 0,
            "records_with_approved_text": len(would)}


def _readback(service: Any, spreadsheet_id: str) -> Dict[str, DriveResult]:
    got = service.spreadsheets().values().get(spreadsheetId=spreadsheet_id, range=f"'{MASTER_TAB}'!A1:AU").execute()
    rows = got.get("values", [])
    return index_master_rows(rows[0], rows[1:]) if rows else {}


def _count(it) -> Dict[str, int]:
    d: Dict[str, int] = {}
    for x in it:
        d[x] = d.get(x, 0) + 1
    return d
