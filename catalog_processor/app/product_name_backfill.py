"""Run the product-name extraction for one catalogue PDF into an isolated
staging directory.

Safety:
  * The PDF is opened read-only; it is never modified.
  * Output goes ONLY under ``out_dir`` (a fresh staging directory). An
    existing non-empty catalogue directory is refused -- results of earlier
    rounds are preserved, never overwritten.
  * No Google Sheets / Drive / ERP / CASA code is imported or called.
  * Deterministic: the same PDF + profile produces the same records.json
    (run metadata such as timestamps lives in a separate file).

CLI:
  python -m app.product_name_backfill --pdf FILE.pdf --profile seron_carving_80x160 \
      --out staging_names/manual_run [--pages 8,13,44] [--gemini]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from typing import Any, Dict, List, Optional, Sequence

import pymupdf

from app.product_name_classifier import classify_page, load_profile
from app.product_name_layout import load_page_model
from app.product_name_normalizer import name_key, spelling_variant_flags
from app.product_name_resolver import (RESOLVERS, ResolveContext, scan_morson_context)
from app.product_name_schema import NameRecord, RECORD_SCENE

HANDLED_TYPES = {
    "single_tile": {"product"},
    "universal_sizes": {"product", "scene_preview"},
    "morson_grid": {"scene", "grid"},
    "european_ocr": {"spec_vector"},
    "layout_title": {"product"},
    "caption_panels": {"panels"},
    "corner_label": {"product"},
    "generic_page": {"product"},
}


class PageLimitError(RuntimeError):
    pass


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run_catalog(
    pdf_path: str,
    profile: Dict[str, Any],
    out_dir: str,
    pages: Optional[Sequence[int]] = None,
    use_gemini: bool = False,
    allow_full: bool = False,
    gemini_client_factory=None,
) -> Dict[str, Any]:
    catalog_id = profile["catalog_id"]
    pdf_name = os.path.basename(pdf_path)
    cat_dir = os.path.join(out_dir, catalog_id)
    if os.path.isdir(cat_dir) and os.listdir(cat_dir):
        raise FileExistsError(f"staging directory already holds results, refusing to overwrite: {cat_dir}")
    os.makedirs(cat_dir, exist_ok=True)

    doc = pymupdf.open(pdf_path)          # read-only use
    total = len(doc)
    page_list = list(pages) if pages else list(range(1, total + 1))
    cap = profile.get("max_pages_without_approval")
    if cap and len(page_list) > cap and not allow_full:
        raise PageLimitError(
            f"{catalog_id}: {len(page_list)} pages requested but the approved test scope is {cap}; "
            "pass explicit pages or --allow-full after approval")

    ctx = ResolveContext(
        catalog_id=catalog_id, pdf_name=pdf_name, profile=profile,
        tiles_dir=os.path.join(cat_dir, "tiles"), tiles_rel="tiles",
        use_gemini=use_gemini, gemini_client_factory=gemini_client_factory)
    if profile["resolver"] == "morson_grid":
        ctx.series_context = scan_morson_context(doc, profile)

    resolver = RESOLVERS[profile["resolver"]]
    handled = HANDLED_TYPES[profile["resolver"]]
    records: List[NameRecord] = []
    page_reports: List[Dict[str, Any]] = []
    started = time.time()
    for pno in page_list:
        page = doc[pno - 1]
        model = load_page_model(doc, pno)
        pc = classify_page(page, model, profile)
        report: Dict[str, Any] = {"page": pno, "type": pc.type, "reasons": pc.reasons,
                                  "tile_images": pc.tile_images, "has_text": model.has_text}
        if pc.type in handled:
            recs, notes = resolver(ctx, doc, page, model, pc)
            if any(not r.product_name for r in recs) and profile["resolver"] != "generic_page":
                # The profile read this page and found no name. The owner's rule is that a product name must
                # reach the sheet for every catalogue, so the page itself is read before the row is given up.
                from app.product_name_generic_page import fill_names_from_page
                try:
                    notes = dict(notes or {}, **fill_names_from_page(ctx, doc, page, model, recs))
                except Exception as exc:  # noqa: BLE001 -- a page that cannot be read leaves the names as they were
                    notes = dict(notes or {}, page_read_error=f"{type(exc).__name__}: {exc}")
            records.extend(recs)
            report["records"] = [r.record_id for r in recs]
            report["notes"] = notes
        page_reports.append(report)

    _cross_checks(records, profile)

    cat_json = os.path.join(cat_dir, "records.json")
    with open(cat_json, "w", encoding="utf-8") as f:
        json.dump({"catalog_id": catalog_id, "pdf_name": pdf_name, "pages_processed": page_list,
                   "records": [r.to_dict() for r in records]}, f, indent=2, ensure_ascii=False, sort_keys=True)
    with open(os.path.join(cat_dir, "pages.json"), "w", encoding="utf-8") as f:
        json.dump(page_reports, f, indent=2, ensure_ascii=False, sort_keys=True)
    stats = build_stats(records, ctx, page_reports, total, page_list)
    with open(os.path.join(cat_dir, "stats.json"), "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=2, ensure_ascii=False, sort_keys=True)
    with open(os.path.join(cat_dir, "run_meta.json"), "w", encoding="utf-8") as f:
        json.dump({"pdf_name": pdf_name, "pdf_sha256": sha256_file(pdf_path), "pdf_pages": total,
                   "profile": catalog_id, "seconds": round(time.time() - started, 1),
                   "gemini_enabled": use_gemini}, f, indent=2)
    doc.close()
    return {"catalog_id": catalog_id, "dir": cat_dir, "records": records, "stats": stats,
            "pages": page_reports}


def _cross_checks(records: List[NameRecord], profile: Dict[str, Any]) -> None:
    """Corpus-level flags. Flags only; no name is ever changed."""
    pairs = []
    for r in records:
        for text in (r.product_name, r.series_name, (r.extra or {}).get("section_series")):
            if text:
                pairs.append((r.record_id, text))
    flags = spelling_variant_flags(pairs, profile.get("suspect_tokens"))
    for r in records:
        for f in flags.get(r.record_id, []):
            r.add_flag(f)
    # duplicate (name, size) among TILE records on different pages / tiles
    seen: Dict[Any, str] = {}
    for r in records:
        if r.record_type == RECORD_SCENE or not r.product_name:
            continue
        key = (name_key(r.product_name), r.size, r.series_name)
        if key in seen and seen[key] != r.record_id:
            r.add_flag(f"duplicate_name_size_of:{seen[key]}")
        else:
            seen.setdefault(key, r.record_id)
    # Universal: the 'Preview of X' scene before a product page must name the same design
    by_page = {r.page: r for r in records if r.record_type == RECORD_SCENE}
    for r in records:
        if profile["resolver"] == "universal_sizes" and r.record_type != RECORD_SCENE:
            prev = by_page.get(r.page - 1)
            if prev and prev.product_name and r.product_name and name_key(prev.product_name) != name_key(r.product_name):
                r.add_flag(f"preview_name_mismatch:{prev.product_name}")


def build_stats(records, ctx: ResolveContext, page_reports, total_pages, page_list) -> Dict[str, Any]:
    tiles = [r for r in records if r.record_type != RECORD_SCENE]
    scenes = [r for r in records if r.record_type == RECORD_SCENE]
    by_status: Dict[str, int] = {}
    by_method: Dict[str, int] = {}
    for r in tiles:
        by_status[r.status] = by_status.get(r.status, 0) + 1
        by_method[r.method] = by_method.get(r.method, 0) + 1
    types: Dict[str, int] = {}
    for p in page_reports:
        types[p["type"]] = types.get(p["type"], 0) + 1
    return {
        "catalog_id": ctx.catalog_id, "pdf_pages": total_pages, "pages_processed": len(page_list),
        "page_types": types, "tile_records": len(tiles), "scene_records": len(scenes),
        "tile_status": by_status, "tile_method": by_method,
        "flagged_records": sum(1 for r in records if r.flags),
        "ocr": ctx.ocr_stats.summary() if ctx.ocr_stats.crops else None,
        "gemini_fallback": {"requested": ctx.gemini_stats.requested, "called": ctx.gemini_stats.called,
                            "answered": ctx.gemini_stats.answered,
                            "unavailable": ctx.gemini_stats.unavailable,
                            "errors": ctx.gemini_stats.errors, "by_kind": ctx.gemini_stats.by_kind},
    }


def find_pdf(name_patterns: Sequence[str], roots: Sequence[str]) -> Optional[str]:
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dp, _, files in os.walk(root):
            for fn in sorted(files):
                if fn.lower().endswith(".pdf") and any(p.lower() in fn.lower() for p in name_patterns):
                    return os.path.join(dp, fn)
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--profile", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--pages", help="comma separated page numbers")
    ap.add_argument("--gemini", action="store_true", help="allow the Gemini fallback (needs GEMINI_API_KEY)")
    ap.add_argument("--allow-full", action="store_true")
    a = ap.parse_args(argv)
    pages = [int(x) for x in a.pages.split(",")] if a.pages else None
    res = run_catalog(a.pdf, load_profile(a.profile), a.out, pages, a.gemini, a.allow_full)
    print(json.dumps(res["stats"], indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
