"""Fill the engine-owned TEXT columns of the existing 47-column MASTER tab for THIS run's products only.

The legacy pipeline writes the MASTER row during extraction, before any catalogue text exists (``product_name=""``,
``sku=""``). Once the Unified Metadata Engine has produced approved text, this module completes those rows.

Rules (all tested):
* Text comes ONLY from ``UnifiedProduct`` (the engine's record) -- never from the legacy extractor or from the MASTER row.
* Only records whose metadata is ``verified`` are written; needs_review / missing / rejected stay blank.
* Only these MASTER columns are ever touched: Product Name, SKU / Product Code, Finish Extracted, Dimensions, Length,
  Width, Thickness. Every other column (image, Drive URL, finish/budget resolution, classification, status, notes, ...)
  and every other tab is left alone. The schema is not changed; no row is added, deleted or moved.
* Only rows whose Product ID belongs to the current run are considered (history is never rewritten).
* A blank cell is filled; an identical value is left; a DIFFERENT existing value is a reported conflict and is NOT
  overwritten (a person may have edited it). Re-running is therefore idempotent.
* ``client`` is an injected Google-API-shaped service; dry-run (default) plans without writing.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from app.unified_product_master import ST_VERIFIED, assert_metadata_authority, metadata_status, parse_dimensions
from app.unified_sheets_writer import refuse_unapproved_google_client
from app.unified_staging_adapter import (DEFAULT_DELAY, DEFAULT_RETRIES, LiveWritesRefused, PermanentStagingError,
                                         StagingError, run_bounded)

MASTER_TAB = "MASTER"
#: the ONLY MASTER columns this module can write (column name -> engine value getter)
ENGINE_COLUMNS = ("Product Name", "SKU / Product Code", "Finish Extracted", "Dimensions", "Length", "Width", "Thickness")


def engine_values(product: Any) -> Dict[str, str]:
    """Engine-approved text for one record; {} unless the record is verified. Blank values are simply absent."""
    p = assert_metadata_authority(product)
    if metadata_status(p) != ST_VERIFIED:
        return {}
    dims = parse_dimensions(p.size)
    out = {
        "Product Name": p.product_name, "Finish Extracted": p.finish, "Dimensions": p.size,
        "Length": dims["length"], "Width": dims["width"], "Thickness": p.thickness,
        "SKU / Product Code": p.product_code if (p.sku_status == "generated" and p.product_code) else "",
    }
    return {k: str(v).strip() for k, v in out.items() if v is not None and str(v).strip()}


def _col_letter(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


class MasterEnricher:
    def __init__(self, service: Any, spreadsheet_id: str, *, dry_run: bool = True, allow_live_google: bool = False,
                 retries: int = DEFAULT_RETRIES, delay: float = DEFAULT_DELAY):
        if service is None:
            raise PermanentStagingError("a Sheets service is required")
        self.service, self.spreadsheet_id, self.dry_run = service, spreadsheet_id, bool(dry_run)
        self.retries, self.delay = retries, delay
        if not self.dry_run:
            refuse_unapproved_google_client(type("Probe", (), {"service": service})(), allow_live_google)

    def _read(self) -> Tuple[List[Any], List[List[Any]]]:
        got = self.service.spreadsheets().values().get(spreadsheetId=self.spreadsheet_id,
                                                       range=f"'{MASTER_TAB}'!A1:AU").execute()
        rows = got.get("values", [])
        return (list(rows[0]), [list(r) for r in rows[1:]]) if rows else ([], [])

    def enrich(self, items: Iterable[Tuple[str, Any]]) -> Dict[str, Any]:
        """items = [(legacy Product ID, UnifiedProduct)] for THIS run."""
        rep: Dict[str, Any] = {"dry_run": self.dry_run, "tab": MASTER_TAB, "rows_updated": 0, "cells_written": 0,
                               "cells_unchanged": 0, "conflicts": [], "skipped": [], "errors": []}
        wanted: Dict[str, Dict[str, str]] = {}
        for pid, rec in items:
            pid = str(pid or "").strip()
            if not pid:
                rep["skipped"].append({"unified_id": getattr(rec, "unified_id", "?"), "reason": "no_product_id"})
                continue
            vals = engine_values(rec)
            if not vals:
                rep["skipped"].append({"product_id": pid, "reason": "metadata_not_verified_or_blank"})
                continue
            wanted[pid] = vals
        if not wanted:
            return rep
        header, rows = run_bounded(self._read, retries=self.retries, delay=self.delay)
        col = {str(h).strip(): i for i, h in enumerate(header)}
        missing = [c for c in ("Product ID",) + ENGINE_COLUMNS if c not in col]
        if missing:
            raise PermanentStagingError(f"MASTER header lacks expected column(s) {missing}: refusing to write")
        pid_col = col["Product ID"]
        row_of: Dict[str, int] = {}
        for n, r in enumerate(rows, start=2):
            key = str(r[pid_col]).strip() if len(r) > pid_col else ""
            if key in wanted:
                if key in row_of:
                    rep["errors"].append({"product_id": key, "error": "duplicate Product ID in MASTER: not written"})
                    wanted.pop(key)
                    row_of.pop(key)
                    continue
                row_of[key] = n
        data: List[Dict[str, Any]] = []
        for pid, vals in wanted.items():
            n = row_of.get(pid)
            if n is None:
                rep["skipped"].append({"product_id": pid, "reason": "no_master_row"})
                continue
            row = rows[n - 2]
            wrote = False
            for c, v in vals.items():
                cur = str(row[col[c]]).strip() if len(row) > col[c] else ""
                if cur == v:
                    rep["cells_unchanged"] += 1
                elif cur:
                    rep["conflicts"].append({"product_id": pid, "column": c, "existing": cur, "engine": v})
                else:
                    data.append({"range": f"'{MASTER_TAB}'!{_col_letter(col[c])}{n}", "values": [[v]]})
                    rep["cells_written"] += 1
                    wrote = True
            rep["rows_updated"] += 1 if wrote else 0
        assert all(any(f"!{_col_letter(col[c])}" in d["range"] for c in ENGINE_COLUMNS) for d in data)
        if data and not self.dry_run:
            def op():
                self.service.spreadsheets().values().batchUpdate(
                    spreadsheetId=self.spreadsheet_id, body={"valueInputOption": "RAW", "data": data}).execute()
            try:
                run_bounded(op, retries=self.retries, delay=self.delay)
            except StagingError as e:
                rep["errors"].append({"error": str(e), "kind": type(e).__name__})
                rep["cells_written"] = 0
                rep["rows_updated"] = 0
        return rep
