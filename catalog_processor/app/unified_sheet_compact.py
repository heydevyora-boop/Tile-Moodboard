"""Close the blank gap in UNIFIED_PRODUCT_MASTER so every row is together, at the end of the tab.

Why this exists. Rows on the owner's tab had been cleared by hand, which leaves the rows themselves in place,
empty. The data then sits in two blocks with hundreds of empty rows between them, and a new product written into
that gap is invisible to anyone scrolling to the end of the sheet -- which is what "the sheet shows no data"
meant, while the run truthfully reported PUBLISH_VERIFIED at row 34.

What this does: deletes the EMPTY rows, and only those. Google moves the rows below up; no value is rewritten by
us, no Product ID changes, no row with any content is touched, no other tab is read or written, and a CSV backup
of the whole tab is saved first -- if the backup cannot be written, nothing is deleted.
"""
import csv
import datetime
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.unified_product_master import UPM_COLUMNS, UPM_TAB_NAME
from app.unified_sheets_writer import SheetsApiClient

#: everything the tab can hold, header included
FULL_RANGE = "A1:ZZ"


def blank_runs(rows: Sequence[Sequence[Any]], *, first_row: int = 2) -> List[Tuple[int, int]]:
    """Runs of completely empty rows as (first, last) PHYSICAL row numbers, oldest first.

    `rows` is what the tab holds from `first_row` down. A row counts as empty only when every cell in it is
    empty or whitespace: one character anywhere keeps the row.
    """
    runs: List[Tuple[int, int]] = []
    start: Optional[int] = None
    for i, row in enumerate(rows):
        n = first_row + i
        empty = not any(str(c).strip() for c in row)
        if empty and start is None:
            start = n
        elif not empty and start is not None:
            runs.append((start, n - 1))
            start = None
    if start is not None:
        runs.append((start, first_row + len(rows) - 1))
    return runs


def _sheet_id(service: Any, spreadsheet_id: str, tab: str) -> int:
    got = service.spreadsheets().get(spreadsheetId=spreadsheet_id, fields="sheets.properties").execute()
    for s in got.get("sheets", []):
        p = s.get("properties", {})
        if p.get("title") == tab:
            return int(p.get("sheetId"))
    raise ValueError(f"tab {tab!r} is not in this spreadsheet")


def plan_compaction(service: Any, spreadsheet_id: str, tab: Optional[str] = None) -> Dict[str, Any]:
    """Read-only: what compaction WOULD delete. Writes nothing."""
    name = tab or UPM_TAB_NAME
    client = SheetsApiClient(service, spreadsheet_id, name)     # refuses a protected tab (MASTER, ...) by itself
    got = client._values().get(spreadsheetId=spreadsheet_id, range=client._rng(FULL_RANGE)).execute()
    rows: List[List[Any]] = [list(r) for r in got.get("values", [])]
    header, body = (rows[0] if rows else []), rows[1:]
    runs = blank_runs(body)
    filled = sum(1 for r in body if any(str(c).strip() for c in r))
    return {"tab": name, "header_ok": list(header) == list(UPM_COLUMNS), "last_row": len(rows),
            "rows_with_data": filled, "blank_rows": sum(b - a + 1 for a, b in runs), "blank_runs": runs,
            "rows": rows}


def compact_unified_sheet(service: Any, spreadsheet_id: str, tab: Optional[str] = None,
                          backup_dir: str = ".") -> Dict[str, Any]:
    """Delete the empty rows of the tab, bottom-to-top, after saving a CSV backup of everything it holds."""
    plan = plan_compaction(service, spreadsheet_id, tab)
    name, rows, runs = plan["tab"], plan.pop("rows"), plan["blank_runs"]
    if not runs:
        return dict(plan, compacted="not_needed", deleted_rows=0, backup="")
    os.makedirs(backup_dir or ".", exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = os.path.join(backup_dir or ".", f"{name}_before_compact_{stamp}.csv")
    with open(backup, "w", newline="", encoding="utf-8") as fh:      # raises BEFORE anything is deleted
        csv.writer(fh).writerows(rows)
    sheet_id = _sheet_id(service, spreadsheet_id, name)
    requests = [{"deleteDimension": {"range": {"sheetId": sheet_id, "dimension": "ROWS",
                                               "startIndex": a - 1, "endIndex": b}}}       # 0-based, end exclusive
                for a, b in reversed(runs)]                           # bottom-to-top: earlier rows keep their numbers
    service.spreadsheets().batchUpdate(spreadsheetId=spreadsheet_id, body={"requests": requests}).execute()
    deleted = sum(b - a + 1 for a, b in runs)
    return dict(plan, compacted="done", deleted_rows=deleted, backup=backup,
                last_row=plan["last_row"] - deleted, next_row=plan["rows_with_data"] + 2)
