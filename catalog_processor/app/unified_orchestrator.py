"""THE shared orchestration layer: every catalogue extraction command runs through ``run_unified_flow``.

    catalogue discovery -> EXISTING image extraction/validation/cropping -> Drive upload + real URL capture
      -> Unified Metadata Engine -> image/metadata association -> SKU generation -> row validation
      -> publish to UNIFIED_PRODUCT_MASTER (existing spreadsheet, one tab)

There is exactly ONE implementation of that flow. The commands differ only in the *legacy extraction* they wrap:

  * USB / pen-drive pipeline  (main_step6_complete.process_drive)  <- usb_agent.py, run_folder.py,
                                                                     ``main_step6_complete.py --pipeline``, ``python -c`` hook
  * command-line pipeline     (app.catalog_pipeline.process_catalog) <- app/run_catalog.py, app/run_all_catalogs.py,
                                                                     app/run_production.py (via run_all_catalogs)

Activation is ONE mechanism for all of them (``UNIFIED_METADATA_ENABLED``, ``UNIFIED_METADATA_DRY_RUN`` -- see
app.unified_usb_hook.flag_enabled / dry_run_enabled). A fresh installation has the flag OFF (extraction only, no catalogue
text anywhere); once it is on, every command uses the Unified Metadata Engine and publishes ONLY to UNIFIED_PRODUCT_MASTER.
No command falls back to guessed legacy product text: the legacy pipelines' own text is blank/stripped at their output
boundaries (app.unified_text_guard, persist_tile) and the engine is the only source.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import sys
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from app.unified_drive_handoff import DriveResultCollector, file_id_from_url
from app.unified_join import ExtractedImage

COMPLETE = "COMPLETE"        # app.catalog_pipeline.STATUS_COMPLETE: approved, uploaded, logged


def load_env_once() -> None:
    """Every command reads the same .env the same way (never overriding variables already set in the process)."""
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass


ENV_LEGACY_MASTER_WRITES = "UNIFIED_LEGACY_MASTER_WRITES"
_LEGACY_MASTER_WRITERS = {"usb": ("append_product",), "cli": ("_append_sheet_record", "append_product_row")}


def legacy_master_writes_allowed(env: Optional[Dict[str, str]] = None) -> bool:
    """Default FALSE: with the unified workflow on, the extractor's own rows (blank name, no metadata) must not be written
    to the legacy MASTER tab. Only an explicit ``UNIFIED_LEGACY_MASTER_WRITES=true`` restores them."""
    raw = (os.environ if env is None else env).get(ENV_LEGACY_MASTER_WRITES, "")
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


@contextlib.contextmanager
def legacy_master_suppressed(module: Any, kind: str, counter: Dict[str, int]) -> Iterator[None]:
    """Replace ONLY the extractor's legacy product-row writers (MASTER tab) by a counted no-op. Drive uploads, image
    extraction, BRANDS/CATALOGS and the backend sync are untouched; restored on exit even after an exception."""
    saved = []

    def skip(name: str):
        def _fn(*a: Any, **k: Any) -> bool:
            counter[name] = counter.get(name, 0) + 1
            return True
        _fn.__name__ = f"suppressed_{name}"
        return _fn
    for name in _LEGACY_MASTER_WRITERS.get(kind, ()):
        if module is not None and hasattr(module, name):
            saved.append((name, getattr(module, name)))
            setattr(module, name, skip(name))
    try:
        yield
    finally:
        for name, fn in saved:
            setattr(module, name, fn)


class _PreflightOwnsHeader(Exception):
    """Internal: skip the streamer's own header set-up because the command-line route already did it (sheet_preflight)."""


_CLI_PUBLISHABLE = ("DRIVE_UPLOADED", "COMPLETE")


def cli_product_event(streamer: Any, collector: DriveResultCollector, record: Any) -> None:
    """One finished product of the command-line extractor (its per-product sheet record, written right after its Drive upload):
    publish THAT product to UNIFIED_PRODUCT_MASTER now, before the extractor starts the next one. Never raises into the extractor."""
    try:
        if not isinstance(record, dict):
            return
        url, pid, src = str(record.get("drive_url") or ""), str(record.get("product_id") or ""), str(record.get("source_image") or "")
        if not (url and pid and src and record.get("status") in _CLI_PUBLISHABLE and os.path.isfile(src)):
            return                                        # rejected / duplicate / failed upload: no Drive URL, no row
        if src in streamer.sources_seen:                  # several products cut from ONE source image cannot be told apart by
            streamer.multi.add(src)                       # page geometry: the end-of-PDF stage decides (no URL is guessed)
            return
        streamer.sources_seen.add(src)
        w, h = _size(src)
        image = {"path": src, "filename": os.path.basename(src), "page": int(record["page"]),
                 "image_index": int(record["image_index"]), "image_type": record.get("image_type", ""), "width": w, "height": h,
                 # what the extractor itself read off this page: used ONLY when the engine has no profile for the catalogue
                 "product_name": record.get("product_name"), "brand": record.get("brand"),
                 "dimensions": record.get("dimensions"), "confidence": record.get("confidence")}
        uploaded = {"id": file_id_from_url(url), "webViewLink": url}
        collector.record(pid, image, uploaded)            # the actual Drive result is kept: a failed publish is retried without re-upload
        streamer.tile(pid, image, uploaded)
    except Exception as exc:  # noqa: BLE001
        print(f"[unified-metadata] product publish failed ({type(exc).__name__}: {exc}); it is retried when the PDF ends")


@contextlib.contextmanager
def cli_product_listener(module: Any, streamer: Any, collector: DriveResultCollector) -> Iterator[None]:
    """Wrap the extractor's per-product sheet writer (whatever it currently is: the legacy writer or its suppressed no-op) so that
    every finished product is also published to UNIFIED_PRODUCT_MASTER at that moment. Restored on exit."""
    original = getattr(module, "_append_sheet_record", None)
    if original is None:
        yield
        return

    def wrapped(record: Any, *a: Any, **k: Any) -> Any:
        out = original(record, *a, **k)                    # the extractor's own behaviour first, unchanged
        cli_product_event(streamer, collector, record)
        return out
    module._append_sheet_record = wrapped
    # ... and let the extractor ask the printed catalogue before it throws a picture away (a panel the catalogue labels with a
    # product name is a product). The extractor keeps every other decision.
    had_lookup = hasattr(module, "UNIFIED_PRINTED_PRODUCT_AT")
    previous = getattr(module, "UNIFIED_PRINTED_PRODUCT_AT", None)
    if had_lookup:
        module.UNIFIED_PRINTED_PRODUCT_AT = streamer.printed_product_at
    try:
        yield
    finally:
        module._append_sheet_record = original
        if had_lookup:
            module.UNIFIED_PRINTED_PRODUCT_AT = previous


def cli_results_all_streamed(result: Any, streamer: Any) -> bool:
    """True only when every approved+uploaded product of the extractor's result was handled one by one (nothing left for the
    end-of-PDF stage): no shared source image, no failed publish."""
    if streamer is None or streamer.failed or streamer.multi or not isinstance(result, (list, tuple)):
        return False
    keys = set()
    for r in result:
        if isinstance(r, dict) and r.get("status") == COMPLETE and r.get("source_image"):
            try:
                keys.add((int(r["page"]), int(r["image_index"])))
            except (TypeError, ValueError, KeyError):
                return False
    return bool(keys) and keys <= streamer.done


def run_unified_flow(legacy_call: Callable[[], Any], *, env: Optional[Dict[str, str]] = None, listener_module: Any = None,
                     boundary_module: Any = None, boundary_kind: str = "usb",
                     prepare_stage: Optional[Callable[[Any, DriveResultCollector, bool], Optional[Dict[str, Any]]]] = None,
                     can_stage_after_failure: bool = True, incremental: bool = False,
                     tile_stream: bool = False, preflight: Optional[Callable[[], None]] = None,
                     record_stream: Optional[Callable[[], Dict[str, Any]]] = None, stream_pdf: Optional[str] = None) -> Any:
    """Run ONE legacy extraction under the unified workflow and return the legacy result unchanged.

    * flag off  -> ``legacy_call()`` and nothing else (a DISABLED notice says so).
    * dry-run   -> the legacy call runs with every Drive/Sheets/backend/DB/registry write replaced (``boundary_module``).
    * ``record_stream`` (command-line route): each finished product is published to UNIFIED_PRODUCT_MASTER the moment the extractor
      hands over its per-product record (right after its Drive upload), exactly like the per-tile USB route.
    * after the call (also after Ctrl+C / a crash) ``prepare_stage(result, collector, dry)`` supplies the pdfs, output root and
      image/Drive providers; the metadata engine, association, SKU, validation and publish stages then run once.
    """
    from app.console_utf8 import ensure_utf8_console
    ensure_utf8_console()                               # every route (USB, folder, CLI, all-catalogues): same as `python -X utf8`
    from app import unified_usb_hook as hook            # late: hook delegates here, never the other way at import time
    if not hook.flag_enabled(env):
        print(f"[unified-metadata] DISABLED ({hook.ENV_ENABLED} is not true): running the legacy pipeline only. Nothing is "
              "written to UNIFIED_PRODUCT_MASTER. Set UNIFIED_METADATA_ENABLED=true in .env to use the unified workflow.")
        return legacy_call()
    started = time.time() - 2.0
    dry = hook.dry_run_enabled(env)
    hook._banner(env, dry)
    collector = DriveResultCollector()
    recorder = None
    if dry:
        from app.unified_dry_run import DryRunRecorder
        recorder = DryRunRecorder()
    previous = getattr(listener_module, "DRIVE_UPLOAD_LISTENER", None) if listener_module is not None else None
    if listener_module is not None:
        listener_module.DRIVE_UPLOAD_LISTENER = collector.record   # the legacy uploader's own result, per tile, this run
    staged: set = set()                     # catalogues already published, one by one, while the legacy run was going
    running_skus: Dict[str, Any] = {}       # SKUs accepted so far: later catalogues are collision-checked against them

    streamer: Any = None
    cli_stream = bool(record_stream is not None and stream_pdf and not dry and boundary_module is not None
                      and boundary_kind == "cli")
    if cli_stream or (tile_stream and incremental and not dry and prepare_stage is not None and listener_module is not None
                      and can_stage_after_failure):          # never import the legacy module just to set streaming up
        try:
            from app.unified_tile_stream import TileStreamer
            sk = dict(record_stream() if cli_stream else prepare_stage(None, collector, dry))
            sk.pop("pdfs", None)
            out_root = sk.pop("output_root")
            import datetime
            tile_run = os.path.join(out_root, "_unified_staging", "tiles_" + datetime.datetime.now(
                datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
            streamer = TileStreamer(hook, collector, env if env is not None else dict(os.environ), dry, sk, tile_run,
                                    running_skus, name_runner=sk.get("name_runner"))
            if cli_stream:
                streamer.begin(stream_pdf)         # the PDF being extracted: profile, page cap, names cache
            try:                                   # the tab and its header are visible BEFORE the first tile
                if preflight is not None:
                    raise _PreflightOwnsHeader()   # the command-line route prepares the header itself (below)
                from app.unified_product_master import resolve_worksheet_name
                from app.unified_sheet_setup import setup_unified_sheet
                from app.unified_sheets_writer import resolve_spreadsheet_id
                factory = sk.get("service_factory")
                sid = resolve_spreadsheet_id(env if env is not None else os.environ, sk.get("spreadsheet_id"))   # refuses a tab name
                if factory is not None and sid:
                    res = setup_unified_sheet(factory(), sid, resolve_worksheet_name(env if env is not None else os.environ))
                    print(f"[unified-metadata] sheet tab {res['tab']}: header {res['header']}"
                          + (f" ({res['columns']} columns)" if res.get("columns") else "")
                          + (f" -- {res['note']}" if res.get("note") else ""))
                    e_ = env if env is not None else os.environ
                    if res.get("header") == "incompatible" and str(e_.get("UNIFIED_STOP_ON_OLD_SHEET_LAYOUT", "true")).strip().lower() \
                            not in ("0", "false", "no", "off"):
                        # stop BEFORE extraction: otherwise every tile would upload to Drive and then fail to publish (wasted run + Gemini cost)
                        raise SystemExit(
                            f"[unified-metadata] STOPPED before extraction: the {res['tab']} tab still has an older layout, so no row "
                            "could be written. Fix it once with:  python run_folder.py --reset-sheet   (saves a CSV backup first, "
                            "touches only this tab), then run the same command again.")
            except _PreflightOwnsHeader:
                pass
            except Exception as exc:  # noqa: BLE001 -- the run goes on; the first publish repeats the same check
                print(f"[unified-metadata] sheet header setup skipped ({type(exc).__name__}: {exc})")
            print("[unified-metadata] per-tile publishing ON: every tile goes to UNIFIED_PRODUCT_MASTER right after its upload")
        except Exception as exc:  # noqa: BLE001
            streamer = None
            print(f"[unified-metadata] per-tile publishing unavailable ({type(exc).__name__}: {exc}); publishing per catalogue")
    if preflight is not None and not dry:
        preflight()                         # e.g. the command-line route: tab + header ready (or stop) BEFORE any extraction
    if streamer is not None and listener_module is not None:
        def tile_listener(product_id: str, image: Any, uploaded: Any) -> None:
            collector.record(product_id, image, uploaded)
            streamer.tile(product_id, image, uploaded)
        listener_module.DRIVE_UPLOAD_LISTENER = tile_listener

    def stage_pdf(pdf: Any) -> None:
        try:
            stage = dict(prepare_stage(None, collector, dry))
            stage.pop("pdfs", None)
            root = stage.pop("output_root")
            stage.setdefault("extractor_names", collector.readings or None)   # a catalogue with no profile: see unified_extractor_names
            report = hook.run_unified_staging([pdf], root, started, env=env, collector=collector, dry_recorder=recorder,
                                              existing_skus=running_skus, **stage)
            hook._log_report(report, collector, recorder, dry)
            staged.add(os.path.normcase(os.path.abspath(str(pdf))))
        except Exception as exc:  # noqa: BLE001 -- a publishing problem never stops the extraction of the next catalogue
            print(f"[unified-metadata] could not publish {os.path.basename(str(pdf))} yet: {type(exc).__name__}: {exc}")

    wrapped_target, original_process_pdf = None, None
    if incremental and prepare_stage is not None and listener_module is not None and hasattr(listener_module, "process_pdf"):
        wrapped_target, original_process_pdf = listener_module, listener_module.process_pdf

        def process_pdf_then_publish(*a: Any, **k: Any) -> Any:
            pdf = k.get("pdf_path", a[0] if a else None)
            if streamer is not None and pdf is not None:
                streamer.begin(pdf)
            out = original_process_pdf(*a, **k)
            if pdf is not None:
                if streamer is not None:
                    try:
                        streamer.reconcile_pdf()
                    except Exception as exc:  # noqa: BLE001 -- bookkeeping only; never stops the run
                        print(f"[unified-metadata]   reconciliation skipped ({type(exc).__name__}: {exc})")
                if streamer is not None and streamer.covers_all_images(str(k.get("catalog_output_directory") or "")):
                    staged.add(os.path.normcase(os.path.abspath(str(pdf))))
                    print(f"[unified-metadata] {os.path.basename(str(pdf))}: all tiles handled one by one "
                          f"({len(streamer.done) - streamer.held} written, {streamer.held} held back: no printed Product Name)")
                else:
                    stage_pdf(pdf)              # the catalogue just finished: its rows appear in the sheet NOW, not at the very end
            return out
        wrapped_target.process_pdf = process_pdf_then_publish
    master_skipped: Dict[str, int] = {}
    result, interrupted = None, None

    def run_legacy() -> Any:
        if streamer is not None and cli_stream:
            with cli_product_listener(boundary_module, streamer, collector):
                return legacy_call()                                # each finished product is published inside this call
        return legacy_call()
    try:
        if dry and boundary_module is not None:
            from app.unified_dry_run import dry_run_boundaries      # true dry-run: external writes replaced
            with dry_run_boundaries(boundary_module, recorder, boundary_kind):
                result = run_legacy()                               # the ONE extraction run
        elif boundary_module is not None and not legacy_master_writes_allowed(env):
            with legacy_master_suppressed(boundary_module, boundary_kind, master_skipped):
                result = run_legacy()                               # live: Drive + images as before, NO legacy MASTER rows
        else:
            result = run_legacy()                                   # the ONE extraction run (live legacy writes)
    except BaseException as exc:  # noqa: BLE001 -- Ctrl+C / crash: publish what finished, then re-raise unchanged
        interrupted = exc
    finally:
        if wrapped_target is not None:
            wrapped_target.process_pdf = original_process_pdf
        if listener_module is not None:
            listener_module.DRIVE_UPLOAD_LISTENER = previous
    if streamer is not None and cli_stream:
        try:
            streamer.reconcile_pdf()
        except Exception as exc:  # noqa: BLE001 -- bookkeeping only
            print(f"[unified-metadata]   reconciliation skipped ({type(exc).__name__}: {exc})")
        if cli_results_all_streamed(result, streamer):
            staged.add(os.path.normcase(os.path.abspath(str(stream_pdf))))
            print(f"[unified-metadata] {os.path.basename(str(stream_pdf))}: all products were published one by one "
                  f"({len(streamer.done) - streamer.held} written, {streamer.held} held back: no printed Product Name)")
    if master_skipped:
        print(f"[unified-metadata] legacy MASTER tab: {sum(master_skipped.values())} extractor row(s) NOT written "
              f"(UNIFIED_PRODUCT_MASTER is the only destination; set {ENV_LEGACY_MASTER_WRITES}=true to restore them)")
    if interrupted is not None:
        print(f"[unified-metadata] legacy run ended early ({type(interrupted).__name__}); unified stage will still process "
              "the catalogues that finished")
        if not can_stage_after_failure:
            raise interrupted                # nothing to publish from: the legacy module never even loaded
    try:
        stage = prepare_stage(result, collector, dry) if prepare_stage is not None else None
        if stage is None:
            print("[unified-metadata] no extraction result to publish from; unified stage skipped")
        else:
            stage = dict(stage)
            pdfs, output_root = stage.pop("pdfs"), stage.pop("output_root")
            pdfs = [p for p in pdfs if os.path.normcase(os.path.abspath(str(p))) not in staged]
            if staged and not pdfs:
                print(f"[unified-metadata] all {len(staged)} catalogue(s) were already published as they finished")
            else:
                stage.setdefault("extractor_names", collector.readings or None)
                report = hook.run_unified_staging(pdfs, output_root, started, env=env, collector=collector,
                                                  dry_recorder=recorder, existing_skus=running_skus if staged else None,
                                                  **stage)
                hook._log_report(report, collector, recorder, dry)
    except Exception as exc:  # noqa: BLE001 -- never break the production run
        print(f"[unified-metadata] hook failed, legacy result unaffected: {type(exc).__name__}: {exc}")
    if interrupted is not None:
        raise interrupted
    return result


# --------------------------------------------------------------------------- command-line pipeline adapter
def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _size(path: str) -> Tuple[int, int]:
    try:
        from PIL import Image
        with Image.open(path) as im:
            return int(im.width), int(im.height)
    except Exception:  # noqa: BLE001
        return 0, 0


def cli_results_to_stage(results: Any, pdf_path: str, collector: DriveResultCollector, dry: bool) -> Dict[str, Any]:
    """Turn ``app.catalog_pipeline.process_catalog`` results into what the shared staging needs.

    Only COMPLETE records (approved + uploaded) become unified records. Images are the EXTRACTED source images (the page
    geometry the metadata engine matches names against); the Drive URL is the pipeline's own upload result, attached ONLY
    when exactly one final tile came from a source image (several tiles from one embedded image cannot be told apart by
    page geometry: no URL is guessed, the record stays needs_review).
    """
    recs = [r for r in (results or []) if isinstance(r, dict) and r.get("status") == COMPLETE and r.get("source_image")]
    from app.unified_extractor_names import names_by_image
    extractor_names = names_by_image(recs)      # the extractor's own reading per picture, for a catalogue with no profile
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for r in recs:
        groups.setdefault(str(r["source_image"]), []).append(r)
    images: List[ExtractedImage] = []
    pid_by_page_idx: Dict[Tuple[int, int], str] = {}
    multi = 0
    images_dir = ""
    for src, rs in groups.items():
        if not os.path.isfile(src):
            continue
        r0 = rs[0]
        try:
            page, idx = int(r0.get("page")), int(r0.get("image_index"))
        except (TypeError, ValueError):
            continue
        w, h = _size(src)
        images.append(ExtractedImage(original_page=page, image_index=idx, file=os.path.basename(src), sha256=_sha256(src),
                                     width=w, height=h, xref=None, bboxes=[]))
        images_dir = images_dir or os.path.dirname(src)
        if len(rs) > 1:
            multi += 1
            continue
        pid = str(r0.get("product_id") or "")
        if pid:
            pid_by_page_idx[(page, idx)] = pid
        url = str(r0.get("drive_url") or "")
        if url and not dry:        # the pipeline's own upload result (dry-run uploads nothing: URLs stay unavailable)
            collector.record(pid, {"path": src, "filename": os.path.basename(src), "page": page, "image_index": idx,
                                   "image_type": r0.get("image_type", "")}, {"id": file_id_from_url(url), "webViewLink": url})
    images.sort(key=lambda i: (i.original_page, i.image_index))
    if multi:
        print(f"[unified-metadata] {multi} source image(s) produced several tiles: no Drive link is attached to those "
              "records (needs_review)")
    brand = ""
    try:
        from app.catalog_pipeline import get_source_hierarchy
        from pathlib import Path
        brand = str(get_source_hierarchy(Path(pdf_path)).get("brand_name") or "")
    except Exception:  # noqa: BLE001
        pass
    return {"image_provider": lambda pdf: (images, images_dir),
            "product_id_for": lambda pdf, p: pid_by_page_idx.get((int(p.original_page), int(p.image_index))),
            "brand_fn": (lambda pdf: brand) if brand else None,
            "extractor_names": extractor_names or None}


def sheet_preflight(env: Optional[Dict[str, str]], service_factory: Optional[Callable[[], Any]] = None,
                    spreadsheet_id: Optional[str] = None) -> None:
    """Live runs only: make sure the UNIFIED_PRODUCT_MASTER tab and its 34-column header exist; stop BEFORE extraction when the
    tab still holds an older layout (same rule as the per-tile route). Any other problem is reported and the run goes on."""
    e_ = env if env is not None else os.environ
    try:
        from app.unified_product_master import resolve_worksheet_name
        from app.unified_sheet_setup import setup_unified_sheet
        from app.unified_sheets_writer import resolve_spreadsheet_id
        factory = service_factory
        if factory is None:
            from app.google_services import get_sheets_service          # the existing Google authentication path
            factory = get_sheets_service
        sid = resolve_spreadsheet_id(e_, spreadsheet_id)
        res = setup_unified_sheet(factory(), sid, resolve_worksheet_name(e_))
        print(f"[unified-metadata] sheet tab {res['tab']}: header {res['header']}"
              + (f" ({res['columns']} columns)" if res.get("columns") else "") + (f" -- {res['note']}" if res.get("note") else ""))
        stop = str(e_.get("UNIFIED_STOP_ON_OLD_SHEET_LAYOUT", "true")).strip().lower() not in ("0", "false", "no", "off")
        if res.get("header") == "incompatible" and stop:
            raise SystemExit(
                f"[unified-metadata] STOPPED before extraction: the {res['tab']} tab still has an older layout, so no row "
                "could be written. Fix it once with:  python run_folder.py --reset-sheet   (saves a CSV backup first, "
                "touches only this tab), then run the same command again.")
    except Exception as exc:  # noqa: BLE001 -- the run goes on; the publish step repeats the same check
        print(f"[unified-metadata] sheet header setup skipped ({type(exc).__name__}: {exc})")


PIP_NAMES = {"imagehash": "ImageHash", "cv2": "opencv-python-headless", "fitz": "pymupdf", "pymupdf": "pymupdf", "PIL": "pillow",
             "dotenv": "python-dotenv", "googleapiclient": "google-api-python-client", "numpy": "numpy",
             "google": "google-api-python-client google-auth google-auth-oauthlib google-genai"}


def missing_dependency_message(exc: BaseException) -> str:
    """One clear message for a library that is not installed in the active Python (instead of the same traceback per catalogue)."""
    mod = (getattr(exc, "name", None) or "").split(".")[0] or "a required library"
    pkg = PIP_NAMES.get(mod, mod)
    return ("\nSTOPPED before processing any catalogue: a required library is not installed in this Python environment.\n"
            f"  missing module : {mod}\n"
            f"  fix            : pip install {pkg}\n"
            "  or everything  : pip install -r requirements.txt\n"
            "  (run it in the SAME terminal/virtual environment you start this command from, then run the command again)\n")


def sync_local_registries(pdf: str, module: Any, env: Optional[Dict[str, str]], output_root: Any) -> None:
    """Live runs only: forget registry entries whose Drive file was deleted, so a re-run extracts them again instead of calling them
    duplicates (see app/unified_registry_sync.py). Never raises; UNIFIED_REGISTRY_SYNC=false switches it off."""
    e_ = env if env is not None else os.environ
    if str(e_.get("UNIFIED_REGISTRY_SYNC", "true")).strip().lower() in ("0", "false", "no", "off"):
        return
    try:
        from app import unified_usb_hook as hook
        if not hook.flag_enabled(e_) or hook.dry_run_enabled(e_) or module is None or not hasattr(module, "SOURCE_HASH_REGISTRY_FILE"):
            return
        from app.unified_registry_sync import sync_registries
        files = {"product": str(module.PRODUCT_REGISTRY_FILE), "source": str(module.SOURCE_HASH_REGISTRY_FILE),
                 "visual": str(module.DUPLICATE_REGISTRY_FILE), "old_visual": str(module.OLD_DUPLICATE_REGISTRY_FILE),
                 "folders": str(module.DRIVE_FOLDER_REGISTRY_FILE)}
        factory = getattr(module, "_get_cached_drive_service", None)
        if factory is None:
            from app.google_services import get_drive_service as factory
        rep = sync_registries(pdf, files, factory, str(output_root))
        if rep.get("checked") and not rep.get("forgotten_products"):
            print(f"[unified-metadata] registry sync {os.path.basename(pdf)}: {rep['checked']} registered product(s) checked, "
                  f"{rep['checked'] - rep.get('kept_unknown', 0)} still in Drive"
                  + (f", {rep['kept_unknown']} could not be checked (kept)" if rep.get("kept_unknown") else "")
                  + " -> nothing forgotten; images already in Drive are treated as duplicates")
    except Exception as exc:  # noqa: BLE001 -- the extraction itself always runs
        print(f"[unified-metadata] registry sync skipped ({type(exc).__name__}: {exc})")


def process_catalog_with_unified(pdf_path, output_root="output", *, legacy: Optional[Callable] = None,
                                 env: Optional[Dict[str, str]] = None, boundary_module: Any = None, **kwargs) -> Any:
    """Drop-in replacement for ``app.catalog_pipeline.process_catalog`` (same arguments, same return value)."""
    load_env_once()
    if legacy is None:
        try:
            import app.catalog_pipeline as cp
        except ModuleNotFoundError as exc:      # SystemExit is not an Exception: run_all_catalogs stops at once instead of failing every PDF
            raise SystemExit(missing_dependency_message(exc)) from exc
        legacy = cp.process_catalog
        boundary_module = boundary_module or cp
    pdf = str(pdf_path)

    def prepare(result: Any, collector: DriveResultCollector, dry: bool) -> Optional[Dict[str, Any]]:
        if result is None:
            return None
        extra = cli_results_to_stage(result, pdf, collector, dry)
        extra = {k: v for k, v in extra.items() if v is not None}
        if not dry and "service_factory" not in kwargs:
            from app.google_services import get_sheets_service          # the existing Google authentication path
            kwargs["service_factory"] = get_sheets_service
        return {"pdfs": [pdf], "output_root": str(output_root), **extra, **kwargs}

    def extract() -> Any:
        sync_local_registries(pdf, boundary_module, env, output_root)
        return legacy(pdf_path=pdf_path, output_root=output_root)

    def stream_setup() -> Dict[str, Any]:
        kw = dict(kwargs)
        kw.setdefault("service_factory", None)
        if kw["service_factory"] is None:
            from app.google_services import get_sheets_service          # the existing Google authentication path
            kw["service_factory"] = get_sheets_service
        try:
            from app.catalog_pipeline import get_source_hierarchy
            from pathlib import Path
            brand = str(get_source_hierarchy(Path(pdf)).get("brand_name") or "")
        except Exception:  # noqa: BLE001
            brand = ""
        if brand:
            kw["brand_fn"] = lambda _pdf: brand
        kw["output_root"] = str(output_root)
        return kw

    return run_unified_flow(extract, env=env, record_stream=stream_setup, stream_pdf=pdf,
                            boundary_module=boundary_module, boundary_kind="cli", prepare_stage=prepare,
                            preflight=lambda: sheet_preflight(env, kwargs.get("service_factory"), kwargs.get("spreadsheet_id")))
