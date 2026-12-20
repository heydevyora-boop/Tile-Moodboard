"""Staging Google Sheets adapter for the unified pipeline -- LOCAL, MOCK-CLIENT ONLY.

* Rows follow ``UNIFIED_STAGING_COLUMNS`` (31 columns, order preserved).
* Identity of a row is ``Unified ID`` ONLY. SKU / Product Code is never an identity:
  many image records may legitimately share one SKU and each keeps its own row.
* Idempotent upsert: insert if the id is absent, update if the row differs, skip if identical.
* Dry-run is the default. Live mode needs an explicit ``dry_run=False`` AND a staging id that is
  not a production id, and the adapter refuses real Google API clients: no real client is shipped.
* Retries reuse ``app.google_retry.call_with_retry`` (bounded). Permanent failures are never retried.
  Every append re-checks the sheet first, so a retry after an uncertain failure cannot double-write.
This module imports nothing from the legacy Google modules and touches no network.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence

from app.google_retry import call_with_retry
from app.unified_record import UNIFIED_STAGING_COLUMNS, UnifiedProduct
from app.unified_staging_writer import StagingTargetError, assert_target_isolated

COLS = list(UNIFIED_STAGING_COLUMNS)
IDX = {c: i for i, c in enumerate(COLS)}
DEFAULT_RETRIES = 3
DEFAULT_DELAY = 2
SKU_SHAPE = re.compile(r"^[A-Z0-9]+(-[A-Z0-9]+){4,5}$")
SHA_SHAPE = re.compile(r"^[0-9a-f]{64}$")
TRANSIENT_STATUS = {408, 429, 500, 502, 503, 504}


class StagingError(Exception):
    pass


class TransientStagingError(StagingError):
    """Safe to retry (bounded)."""


class PermanentStagingError(StagingError):
    """Never retried: validation, authorisation, schema, identity problems."""


class SchemaError(PermanentStagingError):
    pass


class LiveWritesRefused(PermanentStagingError):
    pass


def classify(exc: BaseException) -> StagingError:
    if isinstance(exc, StagingError):
        return exc
    status = None
    for obj in (exc, getattr(exc, "resp", None)):
        for attr in ("status_code", "status"):
            v = getattr(obj, attr, None)
            if isinstance(v, int):
                status = v
    if status in TRANSIENT_STATUS or isinstance(exc, (ConnectionError, TimeoutError)):
        return TransientStagingError(str(exc))
    return PermanentStagingError(f"{type(exc).__name__}: {exc}")


class _Permanent:
    def __init__(self, exc: PermanentStagingError):
        self.exc = exc


def run_bounded(fn, *args, retries: int = DEFAULT_RETRIES, delay: float = DEFAULT_DELAY):
    """Run ``fn`` under google_retry.call_with_retry; only transient errors are retried."""
    def guarded(*a):
        try:
            return fn(*a)
        except Exception as e:  # noqa: BLE001
            c = classify(e)
            if isinstance(c, PermanentStagingError):
                return _Permanent(c)
            raise c from e
    out = call_with_retry(guarded, max(1, int(retries)), delay, *args)
    if isinstance(out, _Permanent):
        raise out.exc
    return out


def refuse_real_google_client(client: Any) -> None:
    mod = type(client).__module__ or ""
    if mod.startswith(("googleapiclient", "google.", "gspread")):
        raise LiveWritesRefused("real Google clients are not allowed in this phase (mock clients only)")


# ---------------------------------------------------------------- validation
def validate_row(row: Sequence[Any]) -> List[str]:
    """Return a list of problems ([] = valid). Blank optional fields and blank SKU are valid."""
    p: List[str] = []
    if len(row) != len(COLS):
        return [f"row has {len(row)} cells, schema has {len(COLS)}"]
    g = lambda c: row[IDX[c]]
    text = lambda c: str(g(c)).strip() if g(c) is not None else ""
    for c in ("Unified ID", "Catalogue", "PDF Name", "Image File", "Verification Status", "SKU Status"):
        if not text(c):
            p.append(f"missing mandatory '{c}'")
    if text("Unified ID") and re.search(r"\s", text("Unified ID")):
        p.append("Unified ID contains whitespace")
    for c, lo in (("Original Page", 1), ("Image Index", 0)):
        v = g(c)
        if isinstance(v, bool) or not (isinstance(v, int) or (isinstance(v, str) and v.strip().lstrip("-").isdigit())):
            p.append(f"'{c}' is not an integer")
        elif int(v) < lo:
            p.append(f"'{c}' must be >= {lo}")
    if not SHA_SHAPE.match(text("Image SHA256")):
        p.append("'Image SHA256' is not a 64-char lowercase hex digest")
    sku, status = text("Product Code / SKU"), text("SKU Status")
    if sku and not SKU_SHAPE.match(sku):
        p.append(f"malformed SKU {sku!r}")
    if sku and status != "generated":
        p.append("SKU present but SKU Status is not 'generated'")
    if status == "generated" and not sku:
        p.append("SKU Status 'generated' but SKU is blank")
    return p


def validate_header(header: Optional[Sequence[Any]]) -> None:
    if header is None or list(header) == COLS:
        return
    raise SchemaError("tab header does not match UNIFIED_STAGING_COLUMNS (refusing to write)")


def _norm(row: Sequence[Any]) -> List[str]:
    return ["" if v is None else str(v) for v in row]


# ---------------------------------------------------------------- adapter
class StagingSheetsAdapter:
    """``client`` interface (mocked in tests): get_header()->list|None, set_header(cols),
    get_rows()->list[list] (data rows, first = sheet row 2), append_row(row), update_row(row_number, row)."""

    def __init__(self, client: Any = None, *, dry_run: bool = True, staging_id: Optional[str] = None,
                 production_ids: Iterable[Optional[str]] = (), retries: int = DEFAULT_RETRIES,
                 delay: float = DEFAULT_DELAY):
        self.client, self.dry_run = client, bool(dry_run)
        self.retries, self.delay = retries, delay
        if not self.dry_run:
            if client is None:
                raise LiveWritesRefused("live mode needs a (mock) client")
            refuse_real_google_client(client)
            assert_target_isolated(staging_id, production_ids)   # StagingTargetError if unsafe

    # -- helpers
    def _index(self):
        rows = run_bounded(self.client.get_rows, retries=self.retries, delay=self.delay)
        idx: Dict[str, int] = {}
        for n, r in enumerate(rows, start=2):
            uid = str(r[IDX["Unified ID"]]).strip() if len(r) > IDX["Unified ID"] else ""
            if not uid:
                continue
            if uid in idx:
                raise SchemaError(f"staging tab already holds duplicate Unified ID {uid!r}: refusing to write")
            idx[uid] = n
        return idx, [ _norm(r) for r in rows ]

    def prepare(self, products: Sequence[UnifiedProduct]):
        """Validate + de-duplicate the batch by Unified ID. Returns ([(id, row)], rejected)."""
        rejected: List[Dict[str, Any]] = []
        first: Dict[str, List[Any]] = {}
        poisoned = set()
        for p in products:
            row = p.to_staging_row()
            uid = str(p.unified_id)
            problems = validate_row(row)
            if problems:
                rejected.append({"unified_id": uid, "reasons": problems})
                poisoned.add(uid)
                continue
            if uid in first and _norm(first[uid]) != _norm(row):
                rejected.append({"unified_id": uid,
                                 "reasons": ["duplicate Unified ID with different content in one batch"]})
                poisoned.add(uid)
            first.setdefault(uid, row)       # identical re-submission is simply idempotent
        return [(u, r) for u, r in first.items() if u not in poisoned], rejected

    def upsert(self, products: Sequence[UnifiedProduct]) -> Dict[str, Any]:
        valid, rejected = self.prepare(products)
        rep: Dict[str, Any] = {"dry_run": self.dry_run, "submitted": len(products), "inserted": 0, "updated": 0,
                               "unchanged": 0, "rejected": rejected, "errors": [], "planned": []}
        if self.client is None:                                # dry-run without any sheet: everything is new
            for uid, _ in valid:
                rep["inserted"] += 1
                rep["planned"].append({"unified_id": uid, "action": "insert"})
            return rep
        header = run_bounded(self.client.get_header, retries=self.retries, delay=self.delay)
        if header:
            validate_header(header)
        idx, existing = self._index()
        if not header and not self.dry_run:
            run_bounded(self.client.set_header, COLS, retries=self.retries, delay=self.delay)
        for uid, row in valid:
            try:
                if uid in idx:
                    if existing[idx[uid] - 2] == _norm(row):
                        rep["unchanged"] += 1
                        action = "unchanged"
                    else:
                        action = "update"
                else:
                    action = "insert"
                if action != "unchanged":
                    rep["planned"].append({"unified_id": uid, "action": action})
                if self.dry_run or action == "unchanged":
                    if self.dry_run and action != "unchanged":
                        rep["inserted" if action == "insert" else "updated"] += 1
                    continue
                if action == "update":
                    run_bounded(self.client.update_row, idx[uid], row, retries=self.retries, delay=self.delay)
                    rep["updated"] += 1
                else:
                    self._append_once(uid, row)
                    rep["inserted"] += 1
                    idx[uid] = -1
            except StagingError as e:
                rep["errors"].append({"unified_id": uid, "error": str(e), "kind": type(e).__name__})
        return rep

    def _append_once(self, uid: str, row: List[Any]) -> None:
        """Append unless an earlier (uncertain) attempt already wrote this id."""
        state = {"n": 0}

        def op():
            state["n"] += 1
            if state["n"] > 1:                                  # retry: the previous call may have landed
                rows = self.client.get_rows()
                if any(len(r) > IDX["Unified ID"] and str(r[IDX["Unified ID"]]).strip() == uid for r in rows):
                    return "already_written"
            self.client.append_row(row)
            return "written"
        run_bounded(op, retries=self.retries, delay=self.delay)
