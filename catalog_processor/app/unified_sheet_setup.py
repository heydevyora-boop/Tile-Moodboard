"""Set up the ONE new tab (UNIFIED_PRODUCT_MASTER) of the EXISTING spreadsheet: create it if missing and write the 55-column
UPM-v2 header if the tab is empty. Never creates a spreadsheet, never touches another tab, issues no structural request other than the one addSheet, never overwrites a header that
differs (reported instead), never writes a data row."""
from __future__ import annotations

from typing import Any, Dict, Optional

from app.unified_product_master import UPM_COLUMNS
from app.unified_sheets_writer import SheetsApiClient, ensure_unified_tab


def ensure_header(service: Any, spreadsheet_id: str, tab: str) -> Dict[str, Any]:
    client = SheetsApiClient(service, spreadsheet_id, tab)
    header = client.get_header()
    if not header:
        client.set_header(UPM_COLUMNS)
        return {"tab": tab, "header": "written", "columns": len(UPM_COLUMNS)}
    if list(header) == UPM_COLUMNS:
        return {"tab": tab, "header": "already_ok", "columns": len(UPM_COLUMNS)}
    return {"tab": tab, "header": "incompatible", "columns": len(header),
            "note": "an older/different header is already in this tab: nothing was changed. Clear the tab's rows, then run again."}


def setup_unified_sheet(service: Any, spreadsheet_id: str, tab: Optional[str] = None) -> Dict[str, Any]:
    plan = ensure_unified_tab(service, spreadsheet_id, tab=tab, create=True, allow_live_google=True)
    if plan.get("schema") == "incompatible":
        return {"tab": plan["tab"], "created": plan.get("created", False), "header": "incompatible",
                "note": "an older/different header is already in this tab: nothing was changed. Clear the tab's rows, then run again."}
    out = ensure_header(service, spreadsheet_id, plan["tab"])
    out["created"] = bool(plan.get("created"))
    return out
