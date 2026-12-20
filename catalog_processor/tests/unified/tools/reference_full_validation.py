"""TEST-ONLY runner: full end-to-end validation of the four reference catalogues (local staging).

The production page-limit guards are NOT changed or weakened:
  * unified_pages.PageLimitError still applies (default DEFAULT_MAX_PAGES); here the limit is passed
    explicitly per catalogue as the exact page count in REFERENCE_RANGES.
  * the name module's approved-scope guard is lifted only through run_unified(name_allow_full=True),
    which this tool sets for the exact ranges below and nothing else.
A catalogue is refused unless the PDF's real page count equals the table entry (no silent skipping).
Pages run sequentially from page 1, cover pages included, original page numbers kept.
Local only: no Google, ERP or backend call. Existing results are never overwritten; a failed
catalogue is reported with its error, never skipped silently. (The runner has no resume support.)
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import time
import traceback
from typing import Any, Dict, Optional

import pymupdf

REFERENCE_RANGES: Dict[str, Dict[str, Any]] = {
    "seron_carving_80x160": {"pdf": "Seron_80x160cm_Carving_RED_MARK_TEST.pdf", "pages": (1, 50)},
    "seron_universal": {"pdf": "SERON_UNIVERSAL_COLLECTION_RED_MARK_TEST.pdf", "pages": (1, 66)},
    "morson_earthen": {"pdf": "Morson_Earthen_RED_MARK_TEST.pdf", "pages": (1, 62)},
    "european_catalogue_2025": {"pdf": "EUROPEAN_CATALOGUE_2025_RED_MARK_TEST.pdf", "pages": (1, 273)},
}


class RangeError(ValueError):
    pass


def validate_range(catalog_id: str, pdf_pages: int) -> int:
    """Return the explicit page count for the catalogue, or raise. No other range is accepted."""
    if catalog_id not in REFERENCE_RANGES:
        raise RangeError(f"{catalog_id} is not a reference catalogue")
    first, last = REFERENCE_RANGES[catalog_id]["pages"]
    if first != 1 or pdf_pages != last:
        raise RangeError(f"{catalog_id}: PDF has {pdf_pages} pages, the explicit range is {first}-{last}; refusing")
    return last


def run_one(catalog_id: str, pdf_path: str, out_root: str) -> Dict[str, Any]:
    from app.product_name_classifier import load_profile
    from app.unified_catalog_runner import run_unified
    doc = pymupdf.open(pdf_path)
    total = len(doc)
    doc.close()
    n = validate_range(catalog_id, total)
    t0 = time.time()
    summary: Dict[str, Any] = {"catalog_id": catalog_id, "pdf": os.path.basename(pdf_path), "pdf_pages": total,
                               "range": [1, n], "status": "FAILED"}
    try:
        res = run_unified(pdf_path, os.path.join(out_root, catalog_id), first_page=1, count=n, max_pages=n,
                          profile=load_profile(catalog_id), name_allow_full=True)
        recs = res["records"]
        tiles = [r for r in recs if r["record_type"] == "tile"]
        flags = collections.Counter(f for r in recs for f in r["flags"])
        summary.update({
            "status": "OK", "pages_processed": len(res["original_pages_processed"]),
            "pages_in_order": res["original_pages_processed"] == list(range(1, n + 1)),
            "extractor_skipped_pages": [p["original_page"] for p in res["page_log"] if p["extractor_decision"].startswith("SKIPPED")],
            "images_extracted": res["extractor_image_count"], "records": len(recs), "tile_records": len(tiles),
            "scene_records": sum(r["record_type"] == "scene_reference" for r in recs),
            "images_without_metadata": sum(r["record_type"] == "image_without_metadata" for r in recs),
            "sku": res["sku_report"]["status_counts"],
            "sku_generated": sum(1 for r in tiles if r["product_code"]),
            "sku_unique": len({r["product_code"] for r in tiles if r["product_code"]}),
            "sku_withheld_tiles": sum(1 for r in tiles if not r["product_code"]),
            "collision_groups": len(res["sku_report"]["collision_groups"]),
            "verification": dict(collections.Counter(r["verification_status"] for r in recs)),
            "flags": dict(flags), "join": {k: v for k, v in res["join"].items() if k != "name_records_without_image"},
            "name_records_without_image": len(res["join"]["name_records_without_image"]),
            "name_module_stats": res["name_module_stats"],
            "pages_needing_review": sorted({r["original_page"] for r in recs
                                            if r["verification_status"] == "needs_review" or r["record_type"] == "image_without_metadata"}),
        })
    except Exception as exc:                                   # reported, never silent
        summary.update({"error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()[-2500:]})
    summary["seconds"] = round(time.time() - t0, 1)
    with open(os.path.join(out_root, f"{catalog_id}.summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=1, default=str)
    return summary


def main(argv: Optional[list] = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf-dir-glob", required=True, help="glob that matches the reference PDFs, e.g. '/x/*/*RED_MARK*.pdf'")
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", nargs="*")
    a = ap.parse_args(argv)
    import glob
    pdfs = {os.path.basename(p): p for p in glob.glob(a.pdf_dir_glob)}
    os.makedirs(a.out, exist_ok=True)
    for cid, cfg in REFERENCE_RANGES.items():
        if a.only and cid not in a.only:
            continue
        p = pdfs.get(cfg["pdf"])
        if not p:
            print(cid, "PDF NOT FOUND", flush=True)
            continue
        s = run_one(cid, p, a.out)
        print(cid, s["status"], f"{s['seconds']}s", s.get("error", ""), flush=True)


if __name__ == "__main__":
    main()
