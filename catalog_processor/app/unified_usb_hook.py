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
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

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


#: env switch: read catalogues that have no profile of their own with the generic reader (default on)
ENV_GENERIC_READER = "UNIFIED_GENERIC_READER"


def generic_reader_allowed(env: Optional[Mapping[str, str]] = None) -> bool:
    return str((os.environ if env is None else env).get(ENV_GENERIC_READER, "")).strip().lower() not in _FALSE


def generic_profile(pdf_name: str) -> Dict[str, Any]:
    """The layout-free profile used for a catalogue nobody wrote a profile for.

    The owner's rule is that the product name and the tile size must be found in EVERY catalogue they run, not only
    in the families with a profile. app/product_name_generic_page.py reads them the way the owner's own marked
    catalogues are printed -- a label in the panel's corner or a caption by the swatch, the size along the bottom
    edge -- from the PDF's text layer, or from the page image when there is none. Nothing it reads is ever marked
    verified: every record carries needs_review and the flag read_without_profile.
    """
    stem = os.path.splitext(os.path.basename(str(pdf_name)))[0].strip()
    return {
        "catalog_id": stem.lower() or "catalogue",
        "description": "no profile describes this catalogue; read by the generic reader",
        "resolver": "generic_page",
        "generic": True,
        "catalogue_name": stem,
        "catalogue_name_source": "PDF file name",
        "tile": {"min_px": 250, "min_pt": 40, "max_area_frac": 0.60},
        "page_types": [{"type": "product", "when": {"tile_images_min": 1}}],
        "ocr": {"dpi": 300, "accept_confidence": 0.95, "review_confidence": 0.6},
    }


def select_profile(pdf_name: str, profile_dir: str = PROFILE_DIR,
                   env: Optional[Mapping[str, str]] = None) -> Optional[Dict[str, Any]]:
    """The profile for this PDF. Given a real file path it checks the file name AND the PDF's own text (a name that merely looks
    right is not enough); given only a name it can only check the name. Details: app/unified_profile_match.py.

    A catalogue no profile describes falls back to generic_profile(), so its printed names and sizes are still read."""
    from app.unified_profile_match import match_profile
    found = match_profile(pdf_name, profile_dir)["profile"]
    if found is None and generic_reader_allowed(env):
        return generic_profile(pdf_name)
    return found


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
    if scope["full_mode"] and scope["complete"] is False and str(scope["status"]).startswith("metadata_"):
        print(f"[unified-metadata] WARNING: full mode is on but {len(sk)} page(s) were not processed: {_page_ranges(sk)}")


def build_pdf_records(pdf_path: str, catalog_dir: str, started_ts: float, *, name_runner: Optional[Callable] = None,
                      run_dir: str, allow_full: bool = False, use_gemini: bool = False,
                      image_provider: Optional[Callable[[str], Any]] = None,
                      env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Unified records for ONE pdf from the legacy run's fresh output. No image extraction happens here.

    ``image_provider(pdf_path) -> (images, images_dir)`` lets another pipeline (the command-line catalogue pipeline) supply
    the images IT extracted; the default reads the USB pipeline's images.csv."""
    if image_provider is not None:
        images, images_dir = image_provider(pdf_path)
    else:
        images, images_dir = read_fresh_images(catalog_dir, started_ts), os.path.join(catalog_dir, "images")
    from app.unified_bbox_recovery import recover_missing_bboxes   # pure local pixel proof for bbox-less images
    bbox_report = recover_missing_bboxes(pdf_path, images, images_dir)
    profile = select_profile(str(pdf_path), env=env)
    name_dicts: List[Dict[str, Any]] = []
    # a catalogue WITH a profile but no approved/uploaded image has nothing to attach text to: say that, not "no profile"
    status = "no_profile_metadata_not_extracted" if not profile else "profile_found_no_approved_images"
    pages_report = None
    if profile and images:
        runner = name_runner
        if runner is None:
            from app.product_name_backfill import run_catalog as runner   # lazy: heavy imports only when enabled
        try:
            read_pages = use_gemini or bool(profile.get("generic"))   # no profile: the page image is the only source
            res = runner(pdf_path, profile, os.path.join(run_dir, "names"),
                         pages=None, use_gemini=read_pages, allow_full=allow_full)   # all pages: same inputs as the validated run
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
            "images_dir": images_dir, "images": len(images), "bbox_recovery": bbox_report,
            "page_scope": scope}


def extractor_names_allowed(env: Optional[Dict[str, str]] = None) -> bool:
    """Whether a catalogue with no profile may publish the Product Name the image extractor read (default yes).

    UNIFIED_EXTRACTOR_NAMES=false restores the stricter behaviour: only a name the engine itself read is ever written, and a
    catalogue with no profile keeps its images in Drive without a row.
    """
    e = os.environ if env is None else env
    return str(e.get("UNIFIED_EXTRACTOR_NAMES", "true")).strip().lower() not in ("0", "false", "no", "off")


def rows_without_name_allowed(env: Optional[Dict[str, str]] = None) -> bool:
    """Whether a picture nobody could name still gets its row (default yes), so no catalogue is invisible in the sheet.

    UNIFIED_ROWS_WITHOUT_NAME=false holds those rows back again (the image stays in Drive without a row).
    """
    e = os.environ if env is None else env
    return str(e.get("UNIFIED_ROWS_WITHOUT_NAME", "true")).strip().lower() not in ("0", "false", "no", "off")


def run_unified_staging(pdfs: Sequence[Any], output_root: str, started_ts: float, *, out_root: Optional[str] = None,
                        env: Optional[Dict[str, str]] = None, name_runner: Optional[Callable] = None,
                        product_id_fn: Optional[Callable[[str, int], str]] = None,   # (pdf_path, image_index) -> legacy Product ID
                        sheets_client: Any = None, drive_client: Any = None,
                        staging_sheet_id: Optional[str] = None, staging_folder_id: Optional[str] = None,
                        production_ids: Sequence[Optional[str]] = (), collector: Optional[DriveResultCollector] = None,
                        service_factory: Optional[Callable[[], Any]] = None, spreadsheet_id: Optional[str] = None,
                        backend_sync_fn: Optional[Callable[..., Any]] = None,
                        brand_fn: Optional[Callable[[str], str]] = None,
                        dry_recorder: Any = None, existing_skus: Optional[Dict[str, Any]] = None, image_provider: Optional[Callable[[str], Any]] = None,
                        product_id_for: Optional[Callable[[str, Any], Optional[str]]] = None,
                        extractor_names: Optional[Dict[Any, Dict[str, Any]]] = None) -> Dict[str, Any]:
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
                                  run_dir=os.path.join(run_dir, stem), allow_full=allow_full,
                                  image_provider=image_provider, env=env)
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
    from app.unified_extractor_names import apply_extractor_names   # catalogues with no profile: the extractor's own reading
    def _brand_of(product: Any) -> Optional[str]:
        if not brand_fn:
            return None
        try:
            return brand_fn(pdf_of.get(getattr(product, "unified_id", None), ""))
        except Exception:  # noqa: BLE001 -- a brand we cannot resolve is left empty, never guessed
            return None

    fill = {"filled": 0, "unnamed": 0, "brand_from_catalogue": 0, "brand_unverified": 0}
    for _p in all_products:          # per product: each PDF of this run has its own brand folder
        one = apply_extractor_names([_p], extractor_names or {}, enabled=extractor_names_allowed(env),
                                    mark_unnamed=rows_without_name_allowed(env), catalogue_brand=_brand_of(_p))
        for k in fill:
            fill[k] += one[k]
    if fill["filled"]:
        print(f"[unified-metadata] Product Name taken from the image extractor's reading for {fill['filled']} record(s) "
              f"(Method 'extractor', Verification Status 'needs_review')")
    if fill["unnamed"]:
        print(f"[unified-metadata] {fill['unnamed']} picture(s) no one could name: the row is still written with the Product "
              f"Name empty and the flag 'product_name_not_printed' (nothing is invented)")
    sku_report = apply_skus_to_products(all_products, existing=existing_skus)   # collisions across the whole drive
    if existing_skus is not None:                              # running map across catalogues published one by one
        from app.unified_sku_wiring import sku_identity
        for p in all_products:
            if p.product_code:
                existing_skus[p.product_code] = sku_identity(p)
    crosswalk = [{"unified_id": p.unified_id, "product_id": (product_id_for(pdf_of[p.unified_id], p) if product_id_for
                                                             else (product_id_fn(pdf_of[p.unified_id], p.image_index)
                                                                   if product_id_fn else None)),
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
                               listener_module: Any = None, legacy_module: Any = None, **kwargs):
    """Drop-in replacement for ``main_step6_complete.process_drive`` (used by usb_agent / run_folder / --pipeline).

    A thin adapter over the ONE shared flow in app.unified_orchestrator.run_unified_flow. Flag off = pure delegation."""
    from app.unified_orchestrator import run_unified_flow
    if legacy is None:
        from main_step6_complete import process_drive as legacy      # noqa: N813
        if listener_module is None:
            import main_step6_complete as listener_module            # noqa: N813
    can_stage = not ((find_pdfs is None or output_root is None) and legacy_module is None
                     and "main_step6_complete" not in sys.modules)

    def prepare(result, collector, dry):
        fp, root, kw = find_pdfs, output_root, dict(kwargs)
        if fp is None or root is None:
            if legacy_module is not None:
                legacy_mod = legacy_module                            # already-running module (python main_step6_complete.py)
            else:
                import main_step6_complete as legacy_mod
            fp = fp or legacy_mod.find_pdfs
            root = root or str(legacy_mod.OUTPUT_DIR)
            from pathlib import Path
            kw.setdefault("product_id_fn", lambda pdf, idx: legacy_mod.make_product_id(
                legacy_mod.get_brand_from_pdf(Path(pdf)), legacy_mod.get_catalog_from_pdf(Path(pdf)), idx))
            kw.setdefault("brand_fn", lambda pdf: legacy_mod.get_brand_from_pdf(Path(pdf)))
            kw.setdefault("spreadsheet_id", legacy_mod.GOOGLE_SHEET_ID)
            if not dry:                                       # live only on an explicit UNIFIED_METADATA_DRY_RUN=false
                if "service_factory" not in kw:
                    from app.google_services import get_sheets_service   # the existing Google auth path
                    kw["service_factory"] = get_sheets_service
                if "backend_sync_fn" not in kw:
                    from app.backend_sync import sync_master_product_to_backend
                    kw["backend_sync_fn"] = sync_master_product_to_backend
        return {"pdfs": fp(drive_path), "output_root": root, **kw}

    return run_unified_flow(lambda: legacy(drive_path), env=env, listener_module=listener_module,
                            boundary_module=listener_module, boundary_kind="usb", prepare_stage=prepare,
                            can_stage_after_failure=can_stage, incremental=True, tile_stream=True)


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
    legacy_sheet = (e.get("GOOGLE_SPREADSHEET_ID") or e.get("SPREADSHEET_ID") or "").strip()
    if legacy_sheet and e.get("GOOGLE_SHEET_ID", "").strip() and legacy_sheet != e.get("GOOGLE_SHEET_ID", "").strip():
        print(f"[unified-metadata] WARNING: GOOGLE_SPREADSHEET_ID ({mask_id(legacy_sheet)}) differs from GOOGLE_SHEET_ID. The "
              "command-line pipeline logs its own image rows to the first; unified catalogue metadata is published ONLY to "
              "GOOGLE_SHEET_ID. Point both at the same existing spreadsheet unless that is intended.")
    if dry:
        print("[unified-metadata] This run only PREVIEWS. For the real run set UNIFIED_METADATA_DRY_RUN=false in .env "
              "(or pass --live to run_folder.py).")


def _log_report(report: Dict[str, Any], collector: DriveResultCollector, recorder: Any, dry: bool) -> None:
    pub = report.get("publish") or {}
    sku = report.get("sku_report") or {}
    per_pdf = report.get("per_pdf") or {}
    images = sum(int(v.get("images", 0) or 0) for v in per_pdf.values())
    with_meta = sum(1 for v in per_pdf.values() if v.get("profile"))          # catalogues whose profile was recognised
    for name, info in per_pdf.items():
        print(f"[unified-metadata]   {name}: {info.get('status')} | images={info.get('images', 0)} | "
              f"records={info.get('records', 0)}")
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
    for rej in (upm.get("rejected") or [])[:3]:
        where = f" (page {rej['page']}, {rej['image_file']})" if rej.get("page") else ""
        print(f"[unified-metadata]   row rejected {rej.get('record') or rej.get('unified_id')}{where}: "
              f"{'; '.join(rej.get('reasons', []))[:200]}")
    if (upm.get("rejected") or []) and len(upm["rejected"]) > 3:
        print(f"[unified-metadata]   ... and {len(upm['rejected']) - 3} more rejected row(s) (see publish_report.json)")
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
