"""Re-send engine-approved catalogue text to the CASA backend through the EXISTING sync function.

Why: at extraction time ``persist_tile`` can only create the Tile with identifiers + image (no catalogue text exists yet:
legacy classifier text is deliberately NOT sent). Once the Unified Metadata Engine has approved text, this module calls the
same ``sync_master_product_to_backend`` (an upsert on productCode) to complete the Tile.

Rules (all tested):
* ``productCode`` stays the legacy Product ID (never SKU / Unified ID).  Brand stays the folder-derived identity brand that
  ``persist_tile`` used, so no second Brand entity can appear.
* Text fields come only from verified engine records. needs_review / missing records are NOT pushed.
* Only tiles uploaded in THIS run are re-synced: the backend update resets ``type`` to BASE when none is supplied, so the
  extractor's own tile-type label (``image_type``, recorded by the Drive hand-off) must be available; otherwise the tile is
  skipped and reported rather than risk overwriting its type.
* The sync function is injected (mock in tests); dry-run (default) plans only. Failures are reported, never raised.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, Optional, Tuple

from app.unified_product_master import ST_VERIFIED, assert_metadata_authority, metadata_status
from app.unified_drive_handoff import DriveResult


def resync_backend(items: Iterable[Tuple[str, str, Any, Optional[DriveResult]]],
                   sync_fn: Optional[Callable[..., Any]], *, dry_run: bool = True) -> Dict[str, Any]:
    """items = [(legacy Product ID, identity brand, UnifiedProduct, DriveResult|None)]."""
    rep: Dict[str, Any] = {"dry_run": dry_run, "synced": 0, "failed": 0, "skipped": [], "planned": 0}
    for pid, brand, rec, drive in items:
        p = assert_metadata_authority(rec)
        if metadata_status(p) != ST_VERIFIED:
            rep["skipped"].append({"product_id": pid, "reason": "metadata_not_verified"})
            continue
        if not pid or not brand:
            rep["skipped"].append({"product_id": pid, "reason": "no_product_id_or_brand"})
            continue
        if drive is None or not drive.linked or drive.source != "collector" or not drive.image_type:
            rep["skipped"].append({"product_id": pid, "reason": "not_uploaded_in_this_run_or_no_image_type"})
            continue
        rep["planned"] += 1
        if dry_run or sync_fn is None:
            continue
        try:
            out = sync_fn(product_code=pid, brand=brand, product_name=p.product_name or "", image_url=drive.url,
                          size=p.size or "", finish=p.finish or "", collection=p.collection or "",
                          image_type=drive.image_type)
        except Exception as exc:  # noqa: BLE001 -- never break the run
            out = None
            rep["skipped"].append({"product_id": pid, "reason": f"sync_error:{type(exc).__name__}"})
        if out is None:
            rep["failed"] += 1
        else:
            rep["synced"] += 1
    return rep
