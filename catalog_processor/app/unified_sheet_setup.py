"""Set up the ONE new tab (UNIFIED_PRODUCT_MASTER) of the EXISTING spreadsheet: create it if missing and write the 34-column
UPM-v2 header if the tab is empty. Never creates a spreadsheet, never touches another tab, issues no structural request other than the one addSheet, never overwrites a header that
differs (reported instead), never writes a data row."""
from __future__ import annotations

import csv
import datetime
import os
from typing import Any, Dict, List, Optional

from app.unified_product_master import PREVIOUS_COLUMNS, UPM_COLUMNS
from app.unified_sheets_writer import SheetsApiClient, ensure_unified_tab, upgrade_header


def ensure_header(service: Any, spreadsheet_id: str, tab: str) -> Dict[str, Any]:
    client = SheetsApiClient(service, spreadsheet_id, tab)
    header = client.get_header()
    if not header:
        client.set_header(UPM_COLUMNS)
        return {"tab": tab, "header": "written", "columns": len(UPM_COLUMNS)}
    if list(header) == UPM_COLUMNS:
        return {"tab": tab, "header": "already_ok", "columns": len(UPM_COLUMNS)}
    if list(header) == PREVIOUS_COLUMNS:
        return upgrade_header(service, spreadsheet_id, tab)      # one new cell at the end; no row, no other column touched
    return {"tab": tab, "header": "incompatible", "columns": len(header),
            "note": "an older/different header is already in this tab: nothing was changed. Clear the tab's rows, then run again."}


def setup_unified_sheet(service: Any, spreadsheet_id: str, tab: Optional[str] = None) -> Dict[str, Any]:
    plan = ensure_unified_tab(service, spreadsheet_id, tab=tab, create=True, allow_live_google=True)
    if plan.get("schema") == "incompatible":
        return {"tab": plan["tab"], "created": plan.get("created", False), "header": "incompatible",
                "columns": len(plan.get("header") or []) or None,
                "note": "an older/different header is already in this tab: nothing was changed. Clear the tab's rows, then run again."}
    out = ensure_header(service, spreadsheet_id, plan["tab"])
    out["created"] = bool(plan.get("created"))
    return out


RESET_RANGE = "A1:ZZ"


def reset_unified_sheet(service: Any, spreadsheet_id: str, tab: Optional[str] = None, backup_dir: str = ".") -> Dict[str, Any]:
    """Owner-requested (``run_folder.py --reset-sheet``): replace an OLD-layout UNIFIED_PRODUCT_MASTER tab by the current
    header. Touches ONLY that one tab (values only: no tab is added/removed, no other tab, never a new spreadsheet) and
    first saves every existing cell of the tab to a local CSV backup; if the backup cannot be written nothing is cleared.
    A tab that already has the current header is left exactly as it is."""
    from app.unified_product_master import UPM_TAB_NAME
    plan = ensure_unified_tab(service, spreadsheet_id, tab=tab, create=True, allow_live_google=True)
    name = plan["tab"]
    client = SheetsApiClient(service, spreadsheet_id, name)          # refuses protected tabs (MASTER, ...)
    values = client._values()
    got = values.get(spreadsheetId=spreadsheet_id, range=client._rng(RESET_RANGE)).execute()
    rows: List[List[Any]] = [list(r) for r in got.get("values", [])]
    if rows and list(rows[0][:len(UPM_COLUMNS)]) == UPM_COLUMNS and len(rows[0]) == len(UPM_COLUMNS):
        return {"tab": name, "reset": "not_needed", "header": "already_ok", "columns": len(UPM_COLUMNS), "rows_kept": len(rows) - 1}
    if rows and list(rows[0]) == PREVIOUS_COLUMNS:       # only the new last column is missing: add it, NEVER clear anything
        up = upgrade_header(service, spreadsheet_id, name)
        return {"tab": name, "reset": "not_needed", "header": up.get("header"), "columns": len(UPM_COLUMNS),
                "rows_kept": len(rows) - 1, "added_column": up.get("added_column")}
    backup = ""
    if rows:
        os.makedirs(backup_dir or ".", exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = os.path.join(backup_dir or ".", f"{name or UPM_TAB_NAME}_backup_{stamp}.csv")
        with open(backup, "w", newline="", encoding="utf-8") as fh:   # raises BEFORE anything is cleared
            csv.writer(fh).writerows(rows)
    values.clear(spreadsheetId=spreadsheet_id, range=client._rng(RESET_RANGE), body={}).execute()
    client.set_header(UPM_COLUMNS)
    return {"tab": name, "reset": "done", "header": "written", "columns": len(UPM_COLUMNS),
            "old_columns": len(rows[0]) if rows else 0, "old_data_rows": max(len(rows) - 1, 0), "backup": backup}
