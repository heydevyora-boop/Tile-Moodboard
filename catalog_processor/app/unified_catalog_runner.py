"""Unified catalogue runner, phase 1: Path A only, local dry-run.

Path A = the EXISTING `app.image_extractor.extract_pdf_images`, called exactly
as it is (it is never edited). It is NOT assumed to be the live production
extractor; the other existing paths (main_step6_complete, backend/python/
extract.py) are untouched and not used here.

Flow, strictly sequential and page-limited:
  1. plan pages first_page .. first_page+count-1 (ascending, none skipped)
  2. write a temporary copy of ONLY those pages (renumbered 1..N internally)
  3. run the existing extractor on the copy
  4. run the product_name_* modules on the ORIGINAL pdf for the same pages
  5. join image <-> metadata by page + geometry, translate every page number
     back to the ORIGINAL page, write unified.json / page_log.json / dry-run rows
No Google, ERP or backend call is made anywhere.
"""
from __future__ import annotations

import contextlib
import datetime
import hashlib
import io
import json
import os
import re
from typing import Any, Dict, List, Optional

import pymupdf

from app.image_extractor import extract_pdf_images            # existing, unmodified
from app.unified_join import ExtractedImage, join
from app.unified_pages import DEFAULT_MAX_PAGES, make_page_copy
from app.unified_record import catalogue_from_pdf_name
from app.unified_sku_wiring import apply_skus_to_products
from app.unified_staging_writer import write_dryrun


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def resolve_catalogue_name(pdf_path: str, profile: Optional[Dict[str, Any]], catalogue_name: Optional[str] = None):
    """Catalogue name (never the collection): explicit caller value > profile catalogue_name > PDF file name."""
    pcat = (profile or {}).get("catalogue_name")
    if catalogue_name:
        return catalogue_name, "caller"
    if pcat:
        return pcat, f"profile:{(profile or {}).get('catalogue_name_source') or 'catalogue_name'}"
    return catalogue_from_pdf_name(pdf_path), "pdf_file_name"


def run_unified(pdf_path: str, out_dir: str, *, first_page: int = 1, count: int = DEFAULT_MAX_PAGES,
                max_pages: int = DEFAULT_MAX_PAGES, profile: Optional[Dict[str, Any]] = None,
                catalogue_name: Optional[str] = None, collection_printed: Optional[str] = None,
                collection_evidence: Optional[str] = None, use_gemini: bool = False,
                existing_skus: Optional[Dict[str, Any]] = None, name_allow_full: bool = False) -> Dict[str, Any]:
    if first_page != 1:
        # The extractor's rule 1 ("page 1 is the cover") is positional. On a page copy that
        # starts at original page N>1 it would wrongly skip original page N, so phase 1 only
        # allows sequential runs that start at the real first page.
        raise ValueError("phase 1 runs pages 1..N only (extractor page-1 cover rule is positional)")
    if os.path.exists(out_dir) and os.listdir(out_dir):
        raise FileExistsError(f"refusing to overwrite results: {out_dir}")
    os.makedirs(out_dir, exist_ok=True)
    started = _now()

    pc = make_page_copy(pdf_path, os.path.join(out_dir, "page_copy"), first_page, count, max_pages)

    # --- existing extractor, unmodified, on the page copy
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        raw = extract_pdf_images(pc.copy_pdf, os.path.join(out_dir, "extractor_images"))
    skipped_copy = sorted(int(m.group(1)) for m in re.finditer(r"Skipping page (\d+):", buf.getvalue()))

    copy_doc = pymupdf.open(pc.copy_pdf)
    images: List[ExtractedImage] = []
    try:
        placements: Dict[int, Dict[int, list]] = {}
        for pno in range(1, len(copy_doc) + 1):
            m: Dict[int, list] = {}
            for info in copy_doc[pno - 1].get_image_info(xrefs=True):
                m.setdefault(info["xref"], []).append(tuple(info["bbox"]))
            placements[pno] = m
        for r in raw:
            cp = r["page"]
            images.append(ExtractedImage(
                original_page=pc.original_page(cp), image_index=r["image_index"], file=os.path.basename(r["path"]),
                sha256=_sha256(r["path"]), width=r["width"], height=r["height"], xref=r["xref"],
                bboxes=placements.get(cp, {}).get(r["xref"], [])))
    finally:
        copy_doc.close()
    images.sort(key=lambda i: (i.original_page, i.image_index))

    # --- metadata modules on the ORIGINAL pdf, same pages, same order
    name_dicts: List[Dict[str, Any]] = []
    name_pages: Dict[int, Dict[str, Any]] = {}
    name_stats = None
    if profile:
        from app.product_name_backfill import run_catalog
        # name_allow_full is a TEST-ONLY, explicit override of the profile's approved-scope guard
        # (default False = guard intact); it never touches the unified page limit (max_pages).
        res = run_catalog(pdf_path, profile, os.path.join(out_dir, "names"), pages=pc.original_pages,
                          use_gemini=use_gemini, allow_full=name_allow_full)
        name_dicts = [r.to_dict() for r in res["records"]]
        name_pages = {p["page"]: p for p in res["pages"]}
        name_stats = res["stats"]

    catalog_id = (profile or {}).get("catalog_id") or re.sub(r"[^a-z0-9]+", "_", os.path.splitext(
        os.path.basename(pdf_path))[0].lower()).strip("_")[:40]
    cat_name, cat_src = resolve_catalogue_name(pdf_path, profile, catalogue_name)
    hint = (profile or {}).get("collection")
    products, jr = join(images, name_dicts, catalog_id=catalog_id, pdf_name=os.path.basename(pdf_path),
                        catalogue_name=cat_name, catalogue_source=cat_src, collection_printed=collection_printed,
                        collection_evidence=collection_evidence, profile_collection_hint=hint)

    # approved SKU rules; blank unless a SKU was generated. `existing_skus` = {sku: identity} of earlier runs.
    sku_report = apply_skus_to_products(products, existing=existing_skus)

    page_log = []
    for seq, op in enumerate(pc.original_pages, start=1):
        cp = pc.copy_page(op)
        imgs = [i for i in images if i.original_page == op]
        page_log.append({
            "sequence": seq, "original_page": op, "copy_page": cp,
            "order_ok": seq == 1 or op == pc.original_pages[seq - 2] + 1,
            "extractor_decision": "SKIPPED (page filter)" if cp in skipped_copy else "PROCESSED",
            "images_extracted": len(imgs),
            "name_module_page_type": (name_pages.get(op) or {}).get("type"),
            "unified_records": sum(1 for p in products if p.original_page == op)})

    staging = write_dryrun(products, os.path.join(out_dir, "staging_dryrun"))
    result = {
        "pdf": os.path.basename(pdf_path), "original_total_pages": pc.original_total_pages,
        "original_pages_processed": pc.original_pages, "page_limit": max_pages, "started": started,
        "finished": _now(), "extractor": "app.image_extractor.extract_pdf_images (unmodified)",
        "extractor_stdout": buf.getvalue(), "extractor_image_count": len(images),
        "profile": (profile or {}).get("catalog_id"), "name_module_stats": name_stats, "join": jr,
        "page_log": page_log, "sku_report": sku_report, "staging_dryrun": staging, "google_writes": False, "erp_sync": False,
        "records": [p.to_dict() for p in products]}
    with open(os.path.join(out_dir, "unified.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    with open(os.path.join(out_dir, "page_log.json"), "w", encoding="utf-8") as f:
        json.dump(page_log, f, indent=1)
    return result
