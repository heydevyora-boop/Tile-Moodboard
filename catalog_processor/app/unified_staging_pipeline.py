"""Clean interface between the unified catalogue runner and the staging adapters (NOT wired into production).

``stage_records(products, image_root, sheets, drive)`` -> report. Dry-run unless both adapters are live.
Each record is matched to ITS image by Unified ID + file name + SHA-256 (never by SKU). Input records are not
mutated; a copy receives Drive link/status before the row is upserted. Original images are only read.
"""
from __future__ import annotations

import dataclasses
import os
from typing import Any, Dict, List, Optional, Sequence

from app.unified_record import UnifiedProduct
from app.unified_staging_adapter import StagingSheetsAdapter
from app.unified_staging_drive import (ALREADY_UPLOADED, DRY_RUN, DUPLICATE_CONTENT_REUSED, StagingDriveAdapter,
                                       UPLOADED)

LINKED = {UPLOADED, ALREADY_UPLOADED, DUPLICATE_CONTENT_REUSED}


def stage_records(products: Sequence[UnifiedProduct], image_root: Optional[str],
                  sheets: StagingSheetsAdapter, drive: Optional[StagingDriveAdapter] = None) -> Dict[str, Any]:
    staged: List[UnifiedProduct] = []
    drive_results: Dict[str, Dict[str, Any]] = {}
    for p in products:
        q = dataclasses.replace(p, flags=list(p.flags), candidate_names=list(p.candidate_names),
                                sku_issues=list(p.sku_issues))
        if drive is not None and image_root is not None:
            res = drive.upload(p.unified_id, os.path.join(image_root, p.image_file), p.image_sha256, p.image_file)
            drive_results[p.unified_id] = res
            # A re-run reports ALREADY_UPLOADED for what the first run UPLOADED: store one stable value so an
            # unchanged record is never rewritten (idempotent upsert). The detailed status stays in the report.
            q.drive_link_status = UPLOADED if res["status"] in (UPLOADED, ALREADY_UPLOADED) else res["status"]
            q.drive_link = res["url"] if res["status"] in LINKED else ""
        staged.append(q)
    sheet_report = sheets.upsert(staged)
    return {"sheets": sheet_report, "drive": drive_results,
            "drive_counts": _count(r["status"] for r in drive_results.values())}


def _count(it) -> Dict[str, int]:
    d: Dict[str, int] = {}
    for x in it:
        d[x] = d.get(x, 0) + 1
    return d
