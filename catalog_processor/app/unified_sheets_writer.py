"""Writer for the dedicated ``UNIFIED_PRODUCT_MASTER`` tab (LOCAL; mock/injected clients only in this phase).

* Reuses the existing Google architecture: the optional real client wraps ``app.google_services.get_sheets_service()``
  (same auth, same ``spreadsheets().values()`` calls and ``A1`` append anchor as ``append_unique_row``). No second
  auth path, no new Google library, and nothing in this module calls Google unless a caller injects a real service
  AND passes ``allow_live_google=True`` (nothing does today).
* Only the ``UNIFIED_PRODUCT_MASTER`` tab can be addressed. The client refuses every protected tab name (MASTER, BRANDS,
  CATALOGS, ...), and tab creation is a single ``addSheet`` request that is only issued on explicit request.
* Identity of a row = ``Product ID`` (the only unique product identifier; SKU is a separate commercial code). Idempotent upsert:
  insert if absent, update in place if the image/metadata changed, skip if identical (the timestamp is ignored for
  that comparison). A tab that already holds duplicate Product IDs, or whose header differs from the schema, is
  refused rather than "repaired".
* Every record passes ``assert_metadata_authority`` + ``validate_row`` BEFORE it can reach the client; a rejected
  record is reported with its reasons and never written.
* Retries reuse the existing bounded helper (``app.google_retry.call_with_retry``) through the staging adapter's
  ``run_bounded``; permanent errors are never retried and appends re-check the sheet so a retry cannot double-write.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from app.unified_drive_handoff import DriveResult
from app.unified_product_master import (AuthorityError, IDX, PROTECTED_TABS, PREVIOUS_COLUMNS, UPM_COLUMNS, UPM_TAB_NAME, build_row,
                                        project_row, FULL_IDX, comparable, now_ist, now_utc, resolve_worksheet_name, validate_row)
from app.unified_record import UnifiedProduct
from app.unified_staging_adapter import (DEFAULT_DELAY, DEFAULT_RETRIES, LiveWritesRefused, PermanentStagingError,
                                         SchemaError, StagingError, run_bounded)
from app.unified_staging_writer import assert_target_isolated

__all__ = ["UnifiedSheetsWriter", "SheetsApiClient", "ensure_unified_tab", "check_worksheet",
           "refuse_unapproved_google_client", "SpreadsheetConfigError", "SpreadsheetCreationForbidden",
           "resolve_spreadsheet_id", "mask_id", "forbid_spreadsheet_creation", "ENV_SPREADSHEET_ID"]

# The ONE spreadsheet this project writes to is the existing production spreadsheet, identified by the variable the
# legacy MASTER writer already reads (main_step6_complete.GOOGLE_SHEET_ID). UNIFIED_PRODUCT_MASTER is a TAB inside it.
ENV_SPREADSHEET_ID = "GOOGLE_SHEET_ID"


class SpreadsheetConfigError(RuntimeError):
    """The existing spreadsheet cannot be identified. Nothing is written and NO replacement spreadsheet is created."""


class SpreadsheetCreationForbidden(RuntimeError):
    """Creating a Google Spreadsheet file is never allowed here: the only structural change is one new TAB."""


def mask_id(spreadsheet_id: str) -> str:
    sid = str(spreadsheet_id or "")
    return sid if len(sid) <= 8 else f"{sid[:4]}...{sid[-4:]}"


def resolve_spreadsheet_id(env: Optional[Mapping[str, str]] = None, explicit: Optional[str] = None) -> str:
    """The existing spreadsheet id: ``explicit`` (already read from the legacy module) or ``GOOGLE_SHEET_ID``.
    Strict: a worksheet/tab title is not an id, and an empty value is a configuration error -- never a new file."""
    import os as _os
    env = _os.environ if env is None else env
    sid = (explicit or env.get(ENV_SPREADSHEET_ID) or "").strip()
    if not sid:
        raise SpreadsheetConfigError(
            f"{ENV_SPREADSHEET_ID} is not set: the existing Google Spreadsheet cannot be identified. "
            "No spreadsheet will be created and nothing will be written.")
    tab = (env.get("UNIFIED_PRODUCT_MASTER_WORKSHEET") or UPM_TAB_NAME).strip()
    if any(c.isspace() for c in sid) or sid.upper() == tab.upper() or sid.upper() == UPM_TAB_NAME:
        raise SpreadsheetConfigError(
            f"{ENV_SPREADSHEET_ID} must be the existing spreadsheet ID (not a tab/worksheet name such as {tab!r}).")
    return sid


class _SpreadsheetsGuard:
    def __init__(self, inner: Any):
        self._inner = inner

    def create(self, *args: Any, **kwargs: Any):
        raise SpreadsheetCreationForbidden("spreadsheets().create is forbidden: use the existing spreadsheet and add a TAB")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _NoCreateService:
    def __init__(self, service: Any):
        self._service = service

    def spreadsheets(self) -> Any:
        return _SpreadsheetsGuard(self._service.spreadsheets())

    def __getattr__(self, name: str) -> Any:
        return getattr(self._service, name)


def forbid_spreadsheet_creation(service: Any) -> Any:
    """Proxy whose ``spreadsheets().create`` raises. Every other call is delegated unchanged."""
    return service if isinstance(service, _NoCreateService) else _NoCreateService(service)


def _col_letter(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


LAST_COL = _col_letter(len(UPM_COLUMNS))


def refuse_unapproved_google_client(client: Any, allow_live_google: bool) -> None:
    mod = type(client).__module__ or ""
    inner = type(getattr(client, "service", None)).__module__ or ""
    if (mod.startswith(("googleapiclient", "google.", "gspread")) or inner.startswith(("googleapiclient", "google."))) \
            and not allow_live_google:
        raise LiveWritesRefused("a real Google client was injected without allow_live_google=True (refused)")


class SheetsApiClient:
    """Client protocol (get_header / set_header / get_rows / append_row(s) / update_row) over a Google-API-shaped
    ``service``. In tests the service is a fake; in a later approved phase it is
    ``app.google_services.get_sheets_service()`` -- see ``from_existing_auth``. Bound to ONE tab."""

    def __init__(self, service: Any, spreadsheet_id: str, tab: Optional[str] = None):
        tab = tab or UPM_TAB_NAME
        if tab.upper() in {t.upper() for t in PROTECTED_TABS}:
            raise PermanentStagingError(f"tab {tab!r} is a protected tab and is not writable by this client")
        if not spreadsheet_id:
            raise PermanentStagingError("spreadsheet id is required")
        self.service, self.spreadsheet_id, self.tab = service, spreadsheet_id, tab

    @classmethod
    def from_existing_auth(cls, spreadsheet_id: str, tab: Optional[str] = None) -> "SheetsApiClient":
        """Reuse the existing authentication/service factory (the ONLY Google auth path). Called by the hook only
        when UNIFIED_METADATA_ENABLED=true AND UNIFIED_METADATA_DRY_RUN=false."""
        from app.google_services import get_sheets_service      # lazy: importing this module needs no Google libs
        return cls(get_sheets_service(), spreadsheet_id, tab)

    def _values(self):
        return forbid_spreadsheet_creation(self.service).spreadsheets().values()

    def _rng(self, a1: str) -> str:
        return f"'{self.tab}'!{a1}"

    def get_header(self) -> Optional[List[Any]]:
        got = self._values().get(spreadsheetId=self.spreadsheet_id, range=self._rng(f"A1:{LAST_COL}1")).execute()
        rows = got.get("values", [])
        return list(rows[0]) if rows and rows[0] else None

    def set_header(self, cols: Sequence[str]) -> None:
        self._values().update(spreadsheetId=self.spreadsheet_id, range=self._rng("A1"), valueInputOption="RAW",
                              body={"values": [list(cols)]}).execute()

    def extend_header(self, new_cols: Sequence[str], start_index: int) -> None:
        """Write ONLY the new trailing header cell(s) (``start_index`` = number of columns already there). Existing header
        cells, every data row and every other tab are not touched."""
        self._values().update(spreadsheetId=self.spreadsheet_id, range=self._rng(f"{_col_letter(start_index + 1)}1"),
                              valueInputOption="RAW", body={"values": [list(new_cols)]}).execute()

    def get_rows(self) -> List[List[Any]]:
        got = self._values().get(spreadsheetId=self.spreadsheet_id, range=self._rng(f"A2:{LAST_COL}")).execute()
        return [list(r) for r in got.get("values", [])]

    def append_rows(self, rows: Sequence[Sequence[Any]], anchor: Optional[int] = None) -> None:
        """Append after the LAST row the tab holds. ``anchor`` is that row's number.

        values.append writes after the table that CONTAINS the anchor cell. Anchored at A1, that table is the one
        starting at the header, and it ends at the first blank row -- so on a tab where rows were cleared by hand,
        leaving a gap, every new row landed in that gap in the middle of the tab while the owner was looking at
        the end of the sheet. Anchored at the last row that holds data, the table is the one that really ends
        there, and the new rows go after it. The options are otherwise unchanged.
        """
        cell = f"A{anchor}" if anchor and anchor > 1 else "A1"
        self._values().append(spreadsheetId=self.spreadsheet_id, range=self._rng(cell), valueInputOption="RAW",
                              insertDataOption="INSERT_ROWS", body={"values": [list(r) for r in rows]}).execute()

    def append_row(self, row: Sequence[Any], anchor: Optional[int] = None) -> None:
        self.append_rows([row], anchor)

    def update_row(self, row_number: int, row: Sequence[Any]) -> None:
        if row_number < 2:
            raise PermanentStagingError("row 1 is the header and is never overwritten")
        self._values().update(spreadsheetId=self.spreadsheet_id, range=self._rng(f"A{row_number}"),
                              valueInputOption="RAW", body={"values": [list(row)]}).execute()


def _checked_tab(tab: Optional[str]) -> str:
    name = tab or UPM_TAB_NAME
    if name.upper() in {t.upper() for t in PROTECTED_TABS}:
        raise PermanentStagingError(f"tab {name!r} is protected and can never be created or written by this module")
    return name


def _sheet_titles(service: Any, spreadsheet_id: str) -> set:
    try:
        from app.google_services import get_existing_sheet_titles   # reuse the existing helper when available
        return set(get_existing_sheet_titles(service, spreadsheet_id))
    except ImportError:                                   # google libs not installed (unit-test venv): same call shape
        meta = service.spreadsheets().get(spreadsheetId=spreadsheet_id, fields="sheets(properties(title))").execute()
        return {s["properties"]["title"] for s in meta.get("sheets", [])}


def check_worksheet(service: Any, spreadsheet_id: str, tab: Optional[str] = None) -> Dict[str, Any]:
    """Read-only schema check of the target worksheet: missing | empty | ok | incompatible (never writes)."""
    name = _checked_tab(tab)
    titles = _sheet_titles(service, spreadsheet_id)
    if name not in titles:
        return {"tab": name, "state": "missing", "header": None}
    header = SheetsApiClient(service, spreadsheet_id, name).get_header()
    if not header:
        return {"tab": name, "state": "empty", "header": None}
    if list(header) == UPM_COLUMNS:
        return {"tab": name, "state": "ok", "header": list(header)}
    if list(header) == PREVIOUS_COLUMNS:       # the 34-column layout from before "Extracted At": gets ONE new header cell
        return {"tab": name, "state": "upgradable", "header": list(header), "adds_column": UPM_COLUMNS[-1]}
    extra = [c for c in header if c not in UPM_COLUMNS]
    absent = [c for c in UPM_COLUMNS if c not in header]
    return {"tab": name, "state": "incompatible", "header": list(header),
            "unexpected_columns": extra[:10], "missing_columns": absent[:10],
            "same_columns_different_order": sorted(header) == sorted(UPM_COLUMNS)}


def upgrade_header(service: Any, spreadsheet_id: str, tab: str) -> Dict[str, Any]:
    """34-column header -> 35 columns by writing the single new cell at the end ("Extracted At"). Nothing else changes: not the
    34 existing header cells, not one data row, no other tab. Anything but the exact previous header is refused."""
    client = SheetsApiClient(service, spreadsheet_id, tab)
    header = client.get_header()
    if header is None or list(header) != PREVIOUS_COLUMNS:
        return {"tab": tab, "header": "not_upgraded", "reason": "header is not the exact previous 34-column layout"}
    client.extend_header([UPM_COLUMNS[-1]], len(PREVIOUS_COLUMNS))
    return {"tab": tab, "header": "upgraded", "added_column": UPM_COLUMNS[-1], "position": len(UPM_COLUMNS),
            "columns": len(UPM_COLUMNS)}


def ensure_unified_tab(service: Any, spreadsheet_id: str, *, tab: Optional[str] = None, create: bool = False,
                       allow_live_google: bool = False) -> Dict[str, Any]:
    """Plan (and, only with create=True) perform creation of the ONE new tab.

    Default is a pure check. Creation issues exactly one ``addSheet`` request for the configured worksheet at the
    schema's width; no existing tab is renamed, cleared, resized or deleted. An existing tab is never recreated, and
    an existing tab with an incompatible header is reported (never repaired, never written)."""
    name = _checked_tab(tab)
    if create:      # decide BEFORE any call: a real Google service needs explicit approval even to read-then-create
        refuse_unapproved_google_client(type("Probe", (), {"service": service})(), allow_live_google)
    service = forbid_spreadsheet_creation(service)      # after the live-client check above (it inspects the real type)
    titles = _sheet_titles(service, spreadsheet_id)
    exists = name in titles
    plan = {"tab": name, "exists": exists, "action": "none" if exists else "create", "created": False,
            "existing_tabs_untouched": sorted(titles - {name})}
    if exists:
        chk = check_worksheet(service, spreadsheet_id, name)
        plan["schema"] = chk["state"]
        if chk["state"] == "incompatible":
            plan["schema_detail"] = {k: chk[k] for k in ("unexpected_columns", "missing_columns",
                                                         "same_columns_different_order")}
        return plan
    if not create:
        return plan
    service.spreadsheets().batchUpdate(spreadsheetId=spreadsheet_id, body={"requests": [{"addSheet": {"properties": {
        "title": name, "gridProperties": {"rowCount": 1000, "columnCount": len(UPM_COLUMNS)}}}}]}).execute()
    plan["created"] = True
    plan["schema"] = "empty"
    return plan


_DRIVE_COLS = ("Drive Link", "Drive Link Status", "Drive File ID")


def _call(fn, payload, anchor):
    """Call an append that takes an anchor; a client that does not take one (a test double) is called as before.

    The signature is read, never guessed by catching TypeError: a TypeError raised INSIDE the client would
    otherwise make us send the same rows a second time.
    """
    import inspect
    try:
        takes = len(inspect.signature(fn).parameters) >= 2
    except (TypeError, ValueError):     # a builtin or a C callable: no signature to read
        takes = False
    return fn(payload, anchor) if takes else fn(payload)


def preserve_drive_link(existing: Sequence[Any], new: Sequence[Any]) -> List[Any]:
    """A re-run skips already-uploaded tiles (the legacy pipeline's own idempotency), so it has NO new Drive result for
    them. When the new row carries no Drive link but the existing row for the SAME image bytes does, keep the existing
    Drive data instead of blanking a good URL. A different image hash never inherits an old link."""
    out = list(new)
    ex = list(existing) + [""] * (len(UPM_COLUMNS) - len(existing))
    new_linked = bool(str(new[IDX["Drive Link"]]).strip())
    ex_linked = bool(str(ex[IDX["Drive Link"]]).strip())
    if not new_linked and ex_linked and str(ex[IDX["Image SHA256"]]) == str(new[IDX["Image SHA256"]]):
        for c in _DRIVE_COLS:
            out[IDX[c]] = ex[IDX[c]]
    return out


class UnifiedSheetsWriter:
    def __init__(self, client: Any = None, *, dry_run: bool = True, spreadsheet_id: Optional[str] = None,
                 production_ids: Iterable[Optional[str]] = (), allow_live_google: bool = False,
                 retries: int = DEFAULT_RETRIES, delay: float = DEFAULT_DELAY):
        self.client, self.dry_run = client, bool(dry_run)
        self.retries, self.delay = retries, delay
        if not self.dry_run:
            if client is None:
                raise LiveWritesRefused("live mode needs a client")
            refuse_unapproved_google_client(client, allow_live_google)
            assert_target_isolated(spreadsheet_id, production_ids)

    # ------------------------------------------------------------ preparation (pure)
    def prepare(self, products: Sequence[Any], *, product_ids: Optional[Mapping[str, str]] = None,
                drive_results: Optional[Mapping[str, DriveResult]] = None, extracted_at: Optional[str] = None):
        """-> ([(product_id, row)], rejected). Authority + validation gate; one row per Product ID per batch.
        A record without a printed Product Name (or without a Product ID) is rejected, never written."""
        stamp = extracted_at or now_utc()
        rejected: List[Dict[str, Any]] = []
        first: Dict[str, List[Any]] = {}
        poisoned = set()
        for rec in products:
            uid = str(getattr(rec, "unified_id", "?"))
            try:
                row = build_row(rec, product_id=(product_ids or {}).get(uid), drive=(drive_results or {}).get(uid),
                                extracted_at=stamp)
            except AuthorityError as e:
                rejected.append({"record": uid, "reasons": [f"not engine metadata: {e}"]})
                poisoned.add(uid)
                continue
            problems = validate_row(row)
            if problems:
                rejected.append({"record": uid, "page": getattr(rec, "original_page", None),
                                 "image_file": getattr(rec, "image_file", None), "reasons": problems})
                poisoned.add(uid)
                continue
            pid = str(row[FULL_IDX["Product ID"]]).strip()
            row = project_row(row)                       # only the owner-approved sheet columns leave this module
            if pid in first and comparable(first[pid]) != comparable(row):
                rejected.append({"record": uid, "reasons": ["duplicate Product ID with different content in one batch"]})
                poisoned.add(pid)
            first.setdefault(pid, row)
        return [(u, r) for u, r in first.items() if u not in poisoned], rejected

    # ------------------------------------------------------------ write
    def _index(self):
        rows = run_bounded(self.client.get_rows, retries=self.retries, delay=self.delay)
        idx: Dict[str, int] = {}
        for n, r in enumerate(rows, start=2):
            uid = str(r[IDX["Product ID"]]).strip() if len(r) > IDX["Product ID"] else ""
            if not uid:
                continue
            if uid in idx:
                raise SchemaError(f"{UPM_TAB_NAME} already holds duplicate Product ID {uid!r}: refusing to write")
            idx[uid] = n
        return idx, rows

    def upsert(self, products: Sequence[Any], *, product_ids: Optional[Mapping[str, str]] = None,
               drive_results: Optional[Mapping[str, DriveResult]] = None, extracted_at: Optional[str] = None) -> Dict[str, Any]:
        valid, rejected = self.prepare(products, product_ids=product_ids, drive_results=drive_results,
                                       extracted_at=extracted_at)
        rep: Dict[str, Any] = {"dry_run": self.dry_run, "tab": UPM_TAB_NAME, "submitted": len(products),
                               "inserted": 0, "updated": 0, "unchanged": 0, "rejected": rejected, "errors": [],
                               "planned": []}
        if self.client is None:
            for uid, _ in valid:
                rep["inserted"] += 1
                rep["planned"].append({"product_id": uid, "action": "insert"})
            return rep
        header = run_bounded(self.client.get_header, retries=self.retries, delay=self.delay)
        if header and list(header) == PREVIOUS_COLUMNS:       # 34 -> 35 columns: ONE new header cell at the end, nothing else
            if not self.dry_run:
                extend = getattr(self.client, "extend_header", None)
                if extend is not None:
                    run_bounded(extend, [UPM_COLUMNS[-1]], len(PREVIOUS_COLUMNS), retries=self.retries, delay=self.delay)
                else:                                          # a minimal injected client: rewrite the header row (same first 34 cells)
                    run_bounded(self.client.set_header, UPM_COLUMNS, retries=self.retries, delay=self.delay)
            header = list(UPM_COLUMNS)
            rep["header_upgraded"] = not self.dry_run
        if header and list(header) != UPM_COLUMNS:
            raise SchemaError(
                "the UNIFIED_PRODUCT_MASTER header is not the current UPM-v2 layout (an older test layout is probably "
                "still there). Nothing was overwritten. Clear that tab's rows (or delete the tab), then run again.")
        idx, existing = self._index()
        if not header and not self.dry_run and valid:
            run_bounded(self.client.set_header, UPM_COLUMNS, retries=self.retries, delay=self.delay)
        to_append: List[Any] = []
        for uid, row in valid:
            if uid in idx:
                row = preserve_drive_link(existing[idx[uid] - 2], row)
                same = comparable(existing[idx[uid] - 2]) == comparable(row)
                action = "unchanged" if same else "update"
            else:
                action = "insert"
            if action == "unchanged":
                rep["unchanged"] += 1
                continue
            if action == "update":      # the ORIGINAL extraction time survives an update; only an empty cell is filled
                old = existing[idx[uid] - 2]
                kept = str(old[IDX["Extracted At"]]).strip() if len(old) > IDX["Extracted At"] else ""
                row[IDX["Extracted At"]] = kept or now_ist()
            else:                       # an insert is stamped at the moment it is written, one value per row
                row[IDX["Extracted At"]] = now_ist()
            rep["planned"].append({"product_id": uid, "action": action})
            if self.dry_run:
                rep["inserted" if action == "insert" else "updated"] += 1
                continue
            if action == "update":
                try:
                    run_bounded(self.client.update_row, idx[uid], row, retries=self.retries, delay=self.delay)
                    rep["updated"] += 1
                except StagingError as e:
                    rep["errors"].append({"product_id": uid, "error": str(e), "kind": type(e).__name__})
            else:
                to_append.append((uid, row))
        if to_append:
            # the physical number of the last row the tab holds (header = row 1): new rows go after THAT row
            self._append_batch(to_append, rep, anchor=1 + len(existing))
        self._verify(valid, rep)
        return rep

    def _verify(self, valid: Sequence[Any], rep: Dict[str, Any]) -> None:
        """Read every row we just wrote back OUT of the tab and compare it with what we meant to write.

        "SHEET_UPLOADED" only says the API call returned. The owner asked for proof that the values are in the tab,
        under the right headers, before the next product is called finished. So: re-read the tab, find each Product
        ID, and compare cell by cell. A row that is missing or different is reported as a verification failure and
        the caller retries THAT row by its existing Product ID -- no second Drive upload, no second Product ID, no
        duplicate row, because the retry goes through this same upsert.
        """
        if self.client is None or self.dry_run or not valid:
            return
        want = {uid: row for uid, row in valid}
        v: Dict[str, Any] = {"checked": 0, "verified": [], "failed": [], "tab": UPM_TAB_NAME}
        rep["verification"] = v
        try:
            rows = run_bounded(self.client.get_rows, retries=self.retries, delay=self.delay)
        except StagingError as e:
            v["failed"] = [{"product_id": u, "row": None, "reason": f"read-back failed: {e}"} for u in want]
            v["checked"] = len(want)
            return
        v["last_row"] = 1 + len(rows)          # the last row the tab reaches: a verified row far above it is in a gap
        where: Dict[str, Any] = {}
        for n, r in enumerate(rows, start=2):
            uid = str(r[IDX["Product ID"]]).strip() if len(r) > IDX["Product ID"] else ""
            if uid in want and uid not in where:
                where[uid] = (n, r)
        for uid, row in want.items():
            v["checked"] += 1
            hit = where.get(uid)
            if hit is None:
                v["failed"].append({"product_id": uid, "row": None, "reason": "no row with this Product ID is in the tab"})
                continue
            n, saved = hit
            # The row on the tab is the yardstick for the two cells the writer itself is allowed to keep: an older
            # Drive link for the same image bytes, and the ORIGINAL extraction time. Everything else must match.
            intended = preserve_drive_link(saved, list(row))
            differs = [c for i, c in enumerate(UPM_COLUMNS)
                       if comparable(saved)[i] != comparable(intended)[i]]
            if differs:
                v["failed"].append({"product_id": uid, "row": n, "fields": differs,
                                    "reason": "the saved row differs from the values we published"})
            else:
                v["verified"].append({"product_id": uid, "row": n,
                                      "drive_link": str(saved[IDX["Drive Link"]]) if len(saved) > IDX["Drive Link"] else "",
                                      "brand": str(saved[IDX["Brand"]]) if len(saved) > IDX["Brand"] else "",
                                      "product_name": str(saved[IDX["Product Name"]]) if len(saved) > IDX["Product Name"] else ""})

    def _append_batch(self, items: List[Any], rep: Dict[str, Any], anchor: Optional[int] = None) -> None:
        """Append new rows; a retry first re-reads the tab so rows an uncertain earlier attempt wrote are not duplicated."""
        state = {"n": 0, "wrote": set()}

        def op():
            state["n"] += 1
            todo = items
            if state["n"] > 1:
                present = {str(r[IDX["Product ID"]]).strip() for r in self.client.get_rows()
                           if len(r) > IDX["Product ID"]}
                todo = [(u, r) for u, r in items if u not in present]
            if not todo:
                return "already_written"
            batch = [r for _, r in todo]
            if hasattr(self.client, "append_rows"):
                _call(self.client.append_rows, batch, anchor)
            else:
                for r in batch:
                    _call(self.client.append_row, r, anchor)
            return "written"
        try:
            run_bounded(op, retries=self.retries, delay=self.delay)
            rep["inserted"] += len(items)
        except StagingError as e:
            for uid, _ in items:
                rep["errors"].append({"product_id": uid, "error": str(e), "kind": type(e).__name__})
