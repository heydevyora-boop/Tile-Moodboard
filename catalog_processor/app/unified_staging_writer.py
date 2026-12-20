"""UNIFIED_STAGING output: LOCAL DRY-RUN ONLY (phase 1).

This module deliberately imports nothing from Google, backend_sync or any
production module. It writes the rows that would go to a staging-only
`UNIFIED_STAGING` tab as local CSV/JSON files. `write_to_google` exists only
to make the intent explicit and always refuses until separate staging IDs and
credentials have been provided and approved.

Safety guards kept for the later phase:
  * `assert_target_isolated` refuses a staging id that is empty or equal to a
    production id.
  * the MASTER tab structure and its field mappings are never touched; extra
    fields (collection, series, colour, confidence, verification, ...) live in
    the separate UNIFIED_STAGING tab only.
"""
from __future__ import annotations

import csv
import json
import os
from typing import Iterable, List, Optional

from app.unified_record import UNIFIED_STAGING_COLUMNS, UnifiedProduct

STAGING_TAB_NAME = "UNIFIED_STAGING"


class GoogleWritesDisabled(RuntimeError):
    pass


class StagingTargetError(ValueError):
    pass


def assert_target_isolated(staging_id: Optional[str], production_ids: Iterable[Optional[str]]) -> None:
    sid = (staging_id or "").strip()
    if not sid:
        raise StagingTargetError("no staging id configured: refusing to write anywhere")
    for pid in production_ids:
        if pid and sid == pid.strip():
            raise StagingTargetError("staging id equals a production id: refusing")


def write_dryrun(products: List[UnifiedProduct], out_dir: str) -> dict:
    """Write UNIFIED_STAGING rows locally. Never overwrites existing files."""
    os.makedirs(out_dir, exist_ok=True)
    csv_path = os.path.join(out_dir, f"{STAGING_TAB_NAME}.dryrun.csv")
    json_path = os.path.join(out_dir, f"{STAGING_TAB_NAME}.dryrun.json")
    for p in (csv_path, json_path):
        if os.path.exists(p):
            raise FileExistsError(f"refusing to overwrite: {p}")
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(UNIFIED_STAGING_COLUMNS)
        for r in products:
            w.writerow(r.to_staging_row())
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({"tab": STAGING_TAB_NAME, "columns": UNIFIED_STAGING_COLUMNS,
                   "rows": [r.to_staging_row() for r in products], "google_write": False}, f, indent=1)
    return {"csv": csv_path, "json": json_path, "rows": len(products)}


def write_to_google(*_args, **_kwargs):
    raise GoogleWritesDisabled(
        "Google Drive/Sheets writes are disabled in phase 1 (local dry-run only). "
        "A separate staging spreadsheet/folder, credentials and explicit approval are required.")
