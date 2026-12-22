"""Drive <-> metadata <-> sheet reconciliation for ONE catalogue (read-only bookkeeping, changes no behaviour).

Question it answers after every PDF: "is every approved product image that went to Google Drive now a row in
UNIFIED_PRODUCT_MASTER, and does every printed product name have an approved image?" Nothing is repaired or guessed here; a
catalogue is only called COMPLETE when both are true, otherwise INCOMPLETE with the exact reason per image / per product.

Inputs
  * ``outcomes``  -- one dict per approved image uploaded to Drive (what TileStreamer decided for it): page, image_file,
    product_id, drive (bool), status ``written`` | ``held`` | ``failed``, the printed name it got (or None), the reasons and the
    best same-page overlap (diagnostic: shows whether a name record was nearly matched).
  * ``name_records`` -- the name records the Unified Metadata Engine read from the whole PDF (verified / structural ones have a
    printed Product Name).
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Sequence

__all__ = ["reconcile", "format_report", "write_report"]

NAMED = ("verified", "structural")


def _printed_products(name_records: Sequence[Dict[str, Any]]) -> Dict[int, List[str]]:
    """page -> distinct printed Product Names the engine found there (needs_review records carry no assigned name)."""
    out: Dict[int, List[str]] = {}
    for r in name_records:
        nm = (r.get("product_name") or "").strip()
        if nm and r.get("status") in NAMED and r.get("page") is not None:
            names = out.setdefault(int(r["page"]), [])
            if nm not in names:
                names.append(nm)
    return out


def reconcile(pdf_name: str, outcomes: Sequence[Dict[str, Any]], name_records: Optional[Sequence[Dict[str, Any]]]) -> Dict[str, Any]:
    uploads = [o for o in outcomes if o.get("drive", True)]
    written = [o for o in uploads if o.get("status") == "written"]
    held = [o for o in uploads if o.get("status") == "held"]
    failed = [o for o in uploads if o.get("status") == "failed"]
    unmatched_uploads = [{"page": o.get("page"), "image_file": o.get("image_file"), "product_id": o.get("product_id"),
                          "status": o.get("status"), "reasons": o.get("reasons") or [], "best_overlap": o.get("best_overlap"),
                          "page_names": o.get("page_names") or []}
                         for o in held + failed]
    printed = _printed_products(name_records or []) if name_records is not None else None
    published_pages: Dict[int, set] = {}
    for o in written:
        if o.get("product_name"):
            published_pages.setdefault(int(o["page"]), set()).add(o["product_name"].strip())
    uploaded_pages = {int(o["page"]) for o in uploads if o.get("page") is not None}
    unmatched_records: List[Dict[str, Any]] = []
    if printed is not None:
        for page, names in sorted(printed.items()):
            for nm in names:
                if nm in published_pages.get(page, set()):
                    continue
                unmatched_records.append({
                    "page": page, "product_name": nm,
                    "why": ("an approved image from this page was uploaded but none carries this name in the sheet"
                            if page in uploaded_pages else
                            "no approved image from this page reached Drive (the image extractor classified every candidate "
                            "as rejected / duplicate / not a tile)")})
    complete = not unmatched_uploads and not unmatched_records and printed is not None
    return {"pdf": pdf_name, "approved_drive_uploads": len(uploads), "rows_published": len(written),
            "rows_rejected_or_held": len(held), "rows_not_published_failed": len(failed),
            "printed_products_found": None if printed is None else sum(len(v) for v in printed.values()),
            "unmatched_drive_uploads": unmatched_uploads, "unmatched_metadata_records": unmatched_records,
            "name_records_read": printed is not None,
            "status": "COMPLETE" if complete else "INCOMPLETE"}


def format_report(rep: Dict[str, Any]) -> List[str]:
    lines = [f"[unified-metadata] reconciliation {rep['pdf']}: {rep['status']} | approved Drive uploads={rep['approved_drive_uploads']} | "
             f"rows published={rep['rows_published']} | held back={rep['rows_rejected_or_held']} | not published={rep['rows_not_published_failed']} | "
             f"printed products found={rep['printed_products_found'] if rep['name_records_read'] else 'not read'}"]
    for u in rep["unmatched_drive_uploads"][:10]:
        ov = "" if u.get("best_overlap") is None else f" (best overlap with a name record on the page: {u['best_overlap']})"
        lines.append(f"[unified-metadata]   UPLOAD WITHOUT ROW p{u['page']} {u['image_file']}: {'; '.join(u['reasons'])[:160]}{ov}")
    for m in rep["unmatched_metadata_records"][:10]:
        lines.append(f"[unified-metadata]   PRODUCT WITHOUT ROW p{m['page']} '{m['product_name']}': {m['why']}")
    return lines


def write_report(rep: Dict[str, Any], run_dir: str) -> Optional[str]:
    try:
        os.makedirs(run_dir, exist_ok=True)
        path = os.path.join(run_dir, "reconciliation.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1, ensure_ascii=False)
        return path
    except OSError:
        return None
