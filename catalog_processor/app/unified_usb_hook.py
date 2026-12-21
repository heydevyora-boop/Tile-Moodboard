"""USB hook: unified metadata + SKU + staging, bolted onto the EXISTING USB workflow (opt-in, default OFF).

Live USB path (traced, not assumed): usb_agent.run_agent -> main_step6_complete.process_drive -> process_pdf ->
extract_images_from_pdf (its own extractor + Gemini + Drive/MASTER/backend sync). That is NOT app.image_extractor.

`process_drive_with_unified` wraps the legacy ``process_drive``:
  * UNIFIED_METADATA_ENABLED not true (default)  -> returns ``legacy(drive_path)`` and nothing else. Identical behaviour.
  * enabled -> the legacy run happens ONCE, unchanged. Afterwards, for each PDF, the hook reads that run's FRESH
    output (<OUTPUT_DIR>/<pdf stem>/images.csv + images/) -- it never extracts images again, so no PDF goes through two
    extraction pipelines. It adds metadata (product_name_* modules read the ORIGINAL PDF text), joins by page+geometry,
    applies the approved SKU rules over the whole drive, writes local dry-run files and calls ``stage_records``.
  * Any hook error is logged and swallowed: the legacy result is always returned.
Staging is dry-run unless UNIFIED_METADATA_DRY_RUN is explicitly false AND mock/test clients are injected; no real
Google client is ever built here. The ERP/backend mapping (productCode = legacy Product ID) is not touched; the
Unified ID <-> Product ID <-> SKU link is only written to ``product_id_crosswalk.json``.
Known limit: the live extractor does not report where on the page a tile was cut, so without bbox evidence the join
leaves names unassigned (``needs_review``) rather than guess. See STEP18_USB_INTEGRATION_REPORT.md.
"""
from __future__ import annotations

import csv
import datetime
import hashlib
import json
import os
import re
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

from app.unified_drive_handoff import DriveResultCollector
from app.unified_join import ExtractedImage, join
from app.unified_publish import publish_unified
from app.unified_record import UnifiedProduct, catalogue_from_pdf_name
from app.unified_sku_wiring import apply_skus_to_products
from app.unified_staging_adapter import StagingSheetsAdapter
from app.unified_staging_drive import StagingDriveAdapter
from app.unified_staging_pipeline import stage_records
from app.unified_staging_writer import write_dryrun

ENV_ENABLED = "UNIFIED_METADATA_ENABLED"
ENV_DRY_RUN = "UNIFIED_METADATA_DRY_RUN"
ENV_OUT = "UNIFIED_METADATA_OUT"
ENV_ALLOW_FULL = "UNIFIED_METADATA_ALLOW_FULL"
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}
PROFILE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "name_profiles")


def flag_enabled(env: Optional[Dict[str, str]] = None) -> bool:
    return str((os.environ if env is None else env).get(ENV_ENABLED, "")).strip().lower() in _TRUE


def dry_run_enabled(env: Optional[Dict[str, str]] = None) -> bool:
    """Dry-run unless explicitly switched off."""
    return str((os.environ if env is None else env).get(ENV_DRY_RUN, "")).strip().lower() not in _FALSE


def select_profile(pdf_name: str, profile_dir: str = PROFILE_DIR) -> Optional[Dict[str, Any]]:
    stem = os.path.basename(pdf_name)
    if not os.path.isdir(profile_dir):
        return None
    for fn in sorted(os.listdir(profile_dir)):
        if fn.endswith(".json"):
            with open(os.path.join(profile_dir, fn), encoding="utf-8") as f:
                prof = json.load(f)
            if any(re.search(p, stem, re.I) for p in prof.get("pdf_name_patterns", [])):
                return prof
    return None


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_fresh_images(catalog_dir: str, started_ts: float) -> List[ExtractedImage]:
    """Images the legacy run just wrote (images.csv + images/). Stale output (older than the run) is refused."""
    csv_path = os.path.join(catalog_dir, "images.csv")
    if not os.path.isfile(csv_path):
        raise FileNotFoundError(f"legacy run left no images.csv in {catalog_dir}")
    if os.path.getmtime(csv_path) < started_ts:
        raise RuntimeError(f"images.csv predates this run (stale output, not used): {csv_path}")
    out: List[ExtractedImage] = []
    with open(csv_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            path = os.path.join(catalog_dir, "images", row["filename"])
            if not os.path.isfile(path):
                continue
            bbox = []
            if all(row.get(k) not in (None, "") for k in ("bbox_x0", "bbox_y0", "bbox_x1", "bbox_y1")):
                bbox = [tuple(float(row[k]) for k in ("bbox_x0", "bbox_y0", "bbox_x1", "bbox_y1"))]
            out.append(ExtractedImage(original_page=int(row["page"]), image_index=int(row["image_index"]),
                                      file=row["filename"], sha256=_sha256(path), width=int(row["width"]),
                                      height=int(row["height"]), xref=None, bboxes=bbox))
    out.sort(key=lambda i: (i.original_page, i.image_index))
    return out


def _page_ranges(pages: Sequence[int]) -> str:
    """[1,2,3,7] -> '1-3,7' (log readability only)."""
    pages = sorted(set(pages))
    out, i = [], 0
    while i < len(pages):
        j = i
        while j + 1 < len(pages) and pages[j + 1] == pages[j] + 1:
            j += 1
        out.append(str(pages[i]) if i == j else f"{pages[i]}-{pages[j]}")
        i = j + 1
    return ",".join(out) or "none"


def compute_page_scope(pdf_path: str, profile: Optional[Dict[str, Any]], allow_full: bool,
                       pages_report: Optional[Sequence[Dict[str, Any]]], status: str) -> Dict[str, Any]:
    """What the metadata engine was allowed to read and what it actually read. Read-only; changes no behaviour.

    effective_limit: the profile's `max_pages_without_approval` in default mode, "unlimited" in full mode or when the
    profile has no cap. pages_skipped lists every page of the PDF the engine did not process (so nothing is skipped
    silently): in default mode with a PDF over the cap the engine refuses the whole PDF (PageLimitError), so all pages
    are skipped; it never silently truncates to the first N pages.
    """
    total: Optional[int] = None
    try:
        import pymupdf
        with pymupdf.open(pdf_path) as doc:
            total = len(doc)
    except Exception:  # noqa: BLE001 - a file pymupdf cannot open (e.g. a test stub) just means "unknown"
        pass
    cap = (profile or {}).get("max_pages_without_approval") or None
    full = bool(allow_full)
    processed = None if pages_report is None else sorted({int(p["page"]) for p in pages_report})
    if processed is None and not status.startswith("metadata_extracted"):
        processed = []                                       # the engine did not run or refused: nothing was processed
    skipped = None if (total is None or processed is None) else [p for p in range(1, total + 1) if p not in set(processed)]
    return {"pdf_pages": total, "profile_cap": cap, "full_mode": full,
            "effective_limit": "unlimited" if (full or not cap) else cap,
            "cap_overridden": bool(full and cap and total and total > cap),
            "over_cap": bool(cap and total and total > cap),
            "pages_processed": None if processed is None else len(processed),
            "pages_skipped": skipped, "complete": None if skipped is None else (not skipped), "status": status}


def log_page_scope(pdf_name: str, scope: Dict[str, Any]) -> None:
    sk = scope["pages_skipped"]
    print(f"[unified-metadata] pages | {pdf_name} | pdf_pages={scope['pdf_pages']} | profile_cap={scope['profile_cap']} | "
          f"full_mode={scope['full_mode']} | effective_limit={scope['effective_limit']} | "
          f"processed={scope['pages_processed']} | skipped={'unknown' if sk is None else len(sk)}"
          f"{'' if not sk else ' (' + _page_ranges(sk) + ')'} | {scope['status'].split(':')[0]}")
    if scope["over_cap"] and not scope["full_mode"]:
        print(f"[unified-metadata] NOTE: {pdf_name} has {scope['pdf_pages']} pages, over the profile cap of {scope['profile_cap']}: "
              f"metadata was NOT read (images are unaffected). Set {ENV_ALLOW_FULL}=true to process every page.")
    if scope["full_mode"] and scope["complete"] is False:
        print(f"[unified-metadata] WARNING: full mode is on but {len(sk)} page(s) were not processed: {_page_ranges(sk)}")


def build_pdf_records(pdf_path: str, catalog_dir: str, started_ts: float, *, name_runner: Optional[Callable] = None,
                      run_dir: str, allow_full: bool = False, use_gemini: bool = False) -> Dict[str, Any]:
    """Unified records for ONE pdf from the legacy run's fresh output. No image extraction happens here."""
    images = read_fresh_images(catalog_dir, started_ts)
    from app.unified_bbox_recovery import recover_missing_bboxes   # pure local pixel proof for bbox-less images
    bbox_report = recover_missing_bboxes(pdf_path, images, os.path.join(catalog_dir, "images"))
    profile = select_profile(os.path.basename(pdf_path))
    name_dicts: List[Dict[str, Any]] = []
    status = "no_profile_metadata_not_extracted"
    pages_report = None
    if profile and images:
        runner = name_runner
        if runner is None:
            from app.product_name_backfill import run_catalog as runner   # lazy: heavy imports only when enabled
        try:
            res = runner(pdf_path, profile, os.path.join(run_dir, "names"),
                         pages=None, use_gemini=use_gemini, allow_full=allow_full)   # all pages: same inputs as the validated run
            name_dicts = [r.to_dict() for r in res["records"]]
            pages_report = res.get("pages")
            status = "metadata_extracted"
        except Exception as exc:  # noqa: BLE001  (e.g. PageLimitError guard) -> reported, never fatal
            status = f"metadata_skipped:{type(exc).__name__}:{exc}"
    scope = compute_page_scope(pdf_path, profile, allow_full, pages_report, status)
    log_page_scope(os.path.basename(pdf_path), scope)
    try:                                                      # a small local record of the same facts, next to the run's names/ dir
        os.makedirs(run_dir, exist_ok=True)
        with open(os.path.join(run_dir, "page_scope.json"), "w", encoding="utf-8") as f:
            json.dump(scope, f, indent=1)
    except OSError:
        pass
    catalog_id = (profile or {}).get("catalog_id") or re.sub(r"[^a-z0-9]+", "_", os.path.splitext(
        os.path.basename(pdf_path))[0].lower()).strip("_")[:40]
    cat_name = (profile or {}).get("catalogue_name") or catalogue_from_pdf_name(pdf_path)
    cat_src = f"profile:{(profile or {}).get('catalogue_name_source') or 'catalogue_name'}" if (profile or {}).get(
        "catalogue_name") else "pdf_file_name"
    products, jr = join(images, name_dicts, catalog_id=catalog_id, pdf_name=os.path.basename(pdf_path),
                        catalogue_name=cat_name, catalogue_source=cat_src,
                        profile_collection_hint=(profile or {}).get("collection"))
    return {"products": products, "join": jr, "profile": (profile or {}).get("catalog_id"), "status": status,
            "images_dir": os.path.join(catalog_dir, "images"), "images": len(images), "bbox_recovery": bbox_report,
            "page_scope": scope}


def run_unified_staging(pdfs: Sequence[Any], output_root: str, started_ts: float, *, out_root: Optional[str] = None,
                        env: Optional[Dict[str, str]] = None, name_runner: Optional[Callable] = None,
                        product_id_fn: Optional[Callable[[str, int], str]] = None,   # (pdf_path, image_index) -> legacy Product ID
                        sheets_client: Any = None, drive_client: Any = None,
                        staging_sheet_id: Optional[str] = None, staging_folder_id: Optional[str] = None,
                        production_ids: Sequence[Optional[str]] = (), collector: Optional[DriveResultCollector] = None,
                        service_factory: Optional[Callable[[], Any]] = None, spreadsheet_id: Optional[str] = None,
                        backend_sync_fn: Optional[Callable[..., Any]] = None,
                        brand_fn: Optional[Callable[[str], str]] = None,
                        dry_recorder: Any = None) -> Dict[str, Any]:
    env = os.environ if env is None else env
    dry = dry_run_enabled(env)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    base = out_root or env.get(ENV_OUT) or os.path.join(output_root, "_unified_staging")
    run_dir = os.path.join(base, stamp)
    os.makedirs(run_dir, exist_ok=False)                      # never reuse / overwrite an earlier run
    allow_full = str(env.get(ENV_ALLOW_FULL, "")).strip().lower() in _TRUE
    per_pdf: Dict[str, Any] = {}
    all_products: List[UnifiedProduct] = []
    dirs: Dict[str, str] = {}
    pdf_of: Dict[str, str] = {}
    for pdf in pdfs:
        pdf = str(pdf)
        stem = os.path.splitext(os.path.basename(pdf))[0].strip()     # same directory name the legacy run created
        try:
            r = build_pdf_records(pdf, os.path.join(output_root, stem), started_ts, name_runner=name_runner,
                                  run_dir=os.path.join(run_dir, stem), allow_full=allow_full)
        except Exception as exc:  # noqa: BLE001
            per_pdf[os.path.basename(pdf)] = {"status": f"skipped:{type(exc).__name__}:{exc}", "records": 0}
            continue
        for p in r["products"]:
            dirs[p.unified_id] = r["images_dir"]
            pdf_of[p.unified_id] = pdf
        all_products += r["products"]
        per_pdf[os.path.basename(pdf)] = {"status": r["status"], "profile": r["profile"], "images": r["images"],
                                          "records": len(r["products"]), "join": r["join"],
                                          "page_scope": r["page_scope"]}
    sku_report = apply_skus_to_products(all_products)          # one dataset-wide pass: collisions across the whole drive
    crosswalk = [{"unified_id": p.unified_id, "product_id": (product_id_fn(pdf_of[p.unified_id], p.image_index)
                                                             if product_id_fn else None),
                  "sku": p.product_code or "", "sku_status": p.sku_status, "image_file": p.image_file,
                  "image_sha256": p.image_sha256} for p in all_products]
    with open(os.path.join(run_dir, "product_id_crosswalk.json"), "w", encoding="utf-8") as f:
        json.dump(crosswalk, f, indent=1)
    local = write_dryrun(all_products, os.path.join(run_dir, "staging_dryrun"))
    live_ok = (not dry) and sheets_client is not None and drive_client is not None
    sheets = StagingSheetsAdapter(sheets_client, dry_run=not live_ok, staging_id=staging_sheet_id,
                                  production_ids=production_ids, delay=0) if live_ok else StagingSheetsAdapter()
    drive = StagingDriveAdapter(drive_client, dry_run=False, staging_folder_id=staging_folder_id,
                                production_folder_ids=production_ids, delay=0) if live_ok else StagingDriveAdapter()
    stage_reports = []
    by_dir: Dict[str, List[UnifiedProduct]] = {}
    for p in all_products:
        by_dir.setdefault(dirs[p.unified_id], []).append(p)
    for d, ps in by_dir.items():
        stage_reports.append(stage_records(ps, d, sheets, drive))
    note = None if (dry or live_ok) else "dry_run=false requested but no mock clients injected: stayed dry-run"
    product_ids = {c["unified_id"]: c["product_id"] for c in crosswalk if c.get("product_id")}
    brand_by_uid = {u: brand_fn(pdf_of[u]) for u in product_ids} if brand_fn else {}
    publish = publish_unified(all_products, product_ids, collector=collector, env=env, dry_run=dry,
                              spreadsheet_id=spreadsheet_id or env.get("GOOGLE_SHEET_ID"), service_factory=service_factory,
                              backend_sync_fn=backend_sync_fn, brand_by_uid=brand_by_uid,
                              planned_drive=bool(dry and dry_recorder is not None))
    prepared = publish.pop("prepared_rows", None)
    preview = None
    if dry and dry_recorder is not None and prepared is not None:       # true dry-run: inspectable local files only
        from app.unified_dry_run import write_preview_artifacts
        from app.unified_product_master import UPM_COLUMNS
        preview = write_preview_artifacts(
            run_dir, list(UPM_COLUMNS), prepared,
            ((publish.get("unified_product_master") or {}).get("rejected") or []), dry_recorder,
            {"records": len(all_products), "skus_generated": sku_report.get("skus_accepted"),
             "skus_withheld": (sku_report.get("rows", 0) or 0) - (sku_report.get("skus_accepted", 0) or 0)})
        publish["preview_files"] = preview
    with open(os.path.join(run_dir, "publish_report.json"), "w", encoding="utf-8") as f:
        json.dump(publish, f, indent=1, default=str)
    return {"run_dir": run_dir, "dry_run": not live_ok, "note": note, "records": len(all_products), "publish": publish,
            "per_pdf": per_pdf, "sku_report": sku_report, "local_staging": local,
            "staged": [{"sheets": {k: (v if not isinstance(v, list) else len(v)) for k, v in s["sheets"].items()
                                   if k != "planned"}, "drive_counts": s["drive_counts"]} for s in stage_reports],
            "preview": preview, "prepared_rows": len(prepared) if prepared is not None else None,
            "google_writes": bool(live_ok or publish.get("live_writes")),
            "erp_sync": bool((publish.get("backend_resync") or {}).get("synced"))}


def process_drive_with_unified(drive_path, *, legacy: Optional[Callable] = None, env: Optional[Dict[str, str]] = None,
                               find_pdfs: Optional[Callable] = None, output_root: Optional[str] = None,
                               listener_module: Any = None, **kwargs):
    """Drop-in replacement for ``main_step6_complete.process_drive`` (used by usb_agent). Flag off = pure delegation."""
    if legacy is None:
        from main_step6_complete import process_drive as legacy      # noqa: N813
        if listener_module is None:
            import main_step6_complete as listener_module            # noqa: N813
    if not flag_enabled(env):
        print(f"[unified-metadata] DISABLED ({ENV_ENABLED} is not true): running the legacy pipeline only. Nothing is written to "
              "UNIFIED_PRODUCT_MASTER. Set UNIFIED_METADATA_ENABLED=true in .env to use the unified workflow.")
        return legacy(drive_path)
    started = time.time() - 2.0
    dry = dry_run_enabled(env)
    _banner(env, dry)
    collector = DriveResultCollector()
    recorder = None
    if dry:
        from app.unified_dry_run import DryRunRecorder
        recorder = DryRunRecorder()
    previous = getattr(listener_module, "DRIVE_UPLOAD_LISTENER", None) if listener_module is not None else None
    if listener_module is not None:
        listener_module.DRIVE_UPLOAD_LISTENER = collector.record   # the legacy uploader's own result, per tile, this run
    result, interrupted = None, None
    try:
        if dry and listener_module is not None:
            from app.unified_dry_run import dry_run_boundaries      # true dry-run: Drive/Sheets/backend/DB writes replaced
            with dry_run_boundaries(listener_module, recorder):
                result = legacy(drive_path)                         # the ONE extraction run
        else:
            result = legacy(drive_path)                             # the ONE extraction run (live legacy writes)
    except BaseException as exc:  # noqa: BLE001 -- Ctrl+C / crash: publish what finished, then re-raise unchanged
        interrupted = exc
    finally:
        if listener_module is not None:
            listener_module.DRIVE_UPLOAD_LISTENER = previous
    if interrupted is not None:
        print(f"[unified-metadata] legacy run ended early ({type(interrupted).__name__}); unified stage will still process "
              "the catalogues that finished")
    if interrupted is not None and (find_pdfs is None or output_root is None) and "main_step6_complete" not in sys.modules:
        raise interrupted                    # nothing to publish from: the legacy module never even loaded
    try:
        if find_pdfs is None or output_root is None:
            import main_step6_complete as legacy_mod
            find_pdfs = find_pdfs or legacy_mod.find_pdfs
            output_root = output_root or str(legacy_mod.OUTPUT_DIR)
            from pathlib import Path
            kwargs.setdefault("product_id_fn", lambda pdf, idx: legacy_mod.make_product_id(
                legacy_mod.get_brand_from_pdf(Path(pdf)), legacy_mod.get_catalog_from_pdf(Path(pdf)), idx))
            kwargs.setdefault("brand_fn", lambda pdf: legacy_mod.get_brand_from_pdf(Path(pdf)))
            kwargs.setdefault("spreadsheet_id", legacy_mod.GOOGLE_SHEET_ID)
            if not dry:                                       # live only on an explicit UNIFIED_METADATA_DRY_RUN=false
                from app.google_services import get_sheets_service       # the existing Google auth path
                from app.backend_sync import sync_master_product_to_backend
                kwargs.setdefault("service_factory", get_sheets_service)
                kwargs.setdefault("backend_sync_fn", sync_master_product_to_backend)
        report = run_unified_staging(find_pdfs(drive_path), output_root, started, env=env, collector=collector,
                                     dry_recorder=recorder, **kwargs)
        _log_report(report, collector, recorder, dry)
    except Exception as exc:  # noqa: BLE001 -- never break the production run
        print(f"[unified-metadata] hook failed, legacy result unaffected: {type(exc).__name__}: {exc}")
    if interrupted is not None:
        raise interrupted
    return result


def _banner(env: Optional[Dict[str, str]], dry: bool) -> None:
    from app.unified_product_master import resolve_worksheet_name
    from app.unified_sheets_writer import mask_id
    e = os.environ if env is None else env
    try:
        tab = resolve_worksheet_name(e)
    except Exception as exc:  # noqa: BLE001
        tab = f"INVALID ({exc})"
    print("[unified-metadata] Unified workflow started")
    print(f"[unified-metadata] Mode: {'DRY_RUN -- no Drive upload, no Sheets write, no backend/database write' if dry else 'LIVE'}")
    print(f"[unified-metadata] Target spreadsheet: existing GOOGLE_SHEET_ID {mask_id(e.get('GOOGLE_SHEET_ID', ''))} "
          "(no new spreadsheet is ever created)")
    print(f"[unified-metadata] Target worksheet: {tab}")
    if dry:
        print("[unified-metadata] This run only PREVIEWS. For the real run set UNIFIED_METADATA_DRY_RUN=false in .env "
              "(or pass --live to run_folder.py).")


def _log_report(report: Dict[str, Any], collector: DriveResultCollector, recorder: Any, dry: bool) -> None:
    pub = report.get("publish") or {}
    sku = report.get("sku_report") or {}
    per_pdf = report.get("per_pdf") or {}
    images = sum(int(v.get("images", 0) or 0) for v in per_pdf.values())
    with_meta = sum(1 for v in per_pdf.values() if str(v.get("status")) == "metadata_extracted")
    print(f"[unified-metadata] Image extraction completed: {images} image(s) across {len(per_pdf)} catalogue(s)")
    print(f"[unified-metadata] UME metadata extraction completed: {with_meta} of {len(per_pdf)} catalogue(s) had a profile; "
          f"unsupported catalogues keep their images and are marked metadata_not_extracted (no text invented)")
    print(f"[unified-metadata] Metadata association completed: {report['records']} record(s)")
    rows_n, accepted = int(sku.get("rows", 0) or 0), int(sku.get("skus_accepted", 0) or 0)
    print(f"[unified-metadata] SKU generation completed: generated={accepted} unique={sku.get('unique_skus_accepted', 0)} "
          f"withheld={rows_n - accepted} of {rows_n} record(s)")
    links = pub.get("drive_links") or {}
    if dry:
        print(f"[unified-metadata] Drive upload status: DRY_RUN (planned={len((recorder.uploads) if recorder else [])}, "
              "uploaded=0)")
    else:
        print(f"[unified-metadata] Drive upload status: {links or 'no links recorded'} "
              f"(uploads captured this run: {len(collector)})")
    rows = report.get("prepared_rows")
    upm = pub.get("unified_product_master") or {}
    print(f"[unified-metadata] Unified rows prepared: {rows if rows is not None else upm.get('submitted')}")
    enr = pub.get("master_enrichment") or {}
    compat = recorder.master_rows if (dry and recorder is not None) else len(collector)
    print(f"[unified-metadata] Legacy MASTER writes for unified records: text_writes={enr.get('text_writes', 'n/a') if not enr.get('enabled') else 'enabled'}"
          f" (compatibility rows only: {compat}{' suppressed in dry-run' if dry else ''})")
    print(f"[unified-metadata] Unified Product Master publish status: {pub.get('publish_status') or pub.get('configuration_error') or 'NOT_PUBLISHED'}")
    print(f"[unified-metadata] staged {report['records']} record(s) (dry_run={report['dry_run']}) -> {report['run_dir']}")
    print(f"[unified-metadata] publish worksheet={pub.get('worksheet')} live_writes={pub.get('live_writes')} "
          f"drive_links={pub.get('drive_links')}")
    if report.get("preview"):
        print(f"[unified-metadata] Preview files: {report['preview']}")
