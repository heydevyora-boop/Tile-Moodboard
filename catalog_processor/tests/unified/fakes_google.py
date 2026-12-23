"""In-memory Google-API-shaped fakes for the UNIFIED_PRODUCT_MASTER tests. No network, no Google libraries."""
import hashlib
import re
import sys

from app.unified_record import UnifiedProduct


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def prod(uid="cat:p001:i01", content=b"img-1", sku="SE-DIO-CR-800X1600-MAT", status="generated", **kw):
    d = dict(unified_id=uid, catalogue_name="Cat", catalogue_source="profile", pdf_name="c.pdf", original_page=1,
             image_index=1, image_file=f"{uid.replace(':', '_')}.png", image_sha256=sha(content),
             image_width=640, image_height=480, product_name="Craft Dior Thunder", brand="Seron",
             collection="Carving", size="800x1600mm", finish="Matt", method="Text", confidence=0.98,
             verification_status="verified", association_basis="page+bbox",
             product_code=sku, sku_status=status)
    d.update(kw)
    return UnifiedProduct(**d)


class _Exec:
    def __init__(self, fn):
        self.fn = fn

    def execute(self, num_retries=0):
        return self.fn()


def _tab_and_range(rng):
    m = re.match(r"^'([^']+)'!(.+)$", rng)
    return m.group(1), m.group(2)


class FakeGoogleService:
    """Mimics the subset of googleapiclient used: spreadsheets().get/batchUpdate and spreadsheets().values().get/update/append.
    ``tabs`` = {title: [row, row, ...]} where row 0 is sheet row 1. Every call is logged in ``calls``."""

    def __init__(self, tabs=None):
        self.tabs = {k: [list(r) for r in v] for k, v in (tabs or {}).items()}
        self.calls = []
        self.ids = set()           # every spreadsheetId any call addressed (must be ONE: the existing spreadsheet)
        self.fail_once = []        # list of (op, exception, landed)

    # --- spreadsheets()
    def spreadsheets(self):
        return self

    def create(self, body=None, **kw):
        self.calls.append(("SPREADSHEET_CREATE", body))     # must never be reached
        return _Exec(lambda: {"spreadsheetId": "NEW-SPREADSHEET"})

    def get(self, spreadsheetId=None, fields=None, **kw):
        self.ids.add(spreadsheetId)
        self.calls.append(("sheets.get", spreadsheetId))
        return _Exec(lambda: {"sheets": [{"properties": {"title": t, "sheetId": i, "index": i,
                                                          "gridProperties": {"rowCount": 1000, "columnCount": 60}}}
                                         for i, t in enumerate(self.tabs)]})

    def batchUpdate(self, spreadsheetId=None, body=None):
        self.ids.add(spreadsheetId)
        self.calls.append(("batchUpdate", body))

        def run():
            for r in body["requests"]:
                if "deleteDimension" in r:       # --compact: rows are DELETED, never rewritten (Google moves the rest up)
                    d = r["deleteDimension"]["range"]
                    if d.get("dimension") != "ROWS":
                        raise AssertionError("only ROWS may be deleted")
                    title = next((t for i, t in enumerate(self.tabs) if i == d["sheetId"]), None)
                    if title is None:
                        raise AssertionError(f"no tab with sheetId {d['sheetId']}")
                    del self.tabs[title][d["startIndex"]:d["endIndex"]]
                    continue
                if "addSheet" not in r:
                    raise AssertionError(f"unexpected batchUpdate request {list(r)}")
                title = r["addSheet"]["properties"]["title"]
                if title in self.tabs:
                    raise AssertionError("tab already exists")
                self.tabs[title] = []
            return {}
        return _Exec(run)

    def values(self):
        return _Values(self)


class _Values:
    def __init__(self, svc):
        self.svc = svc

    def _maybe_fail(self, op):
        for i, (o, exc, landed) in enumerate(self.svc.fail_once):
            if o == op:
                self.svc.fail_once.pop(i)
                return exc, landed
        return None, False

    def get(self, spreadsheetId=None, range=None, **kw):
        tab, a1 = _tab_and_range(range)
        self.svc.ids.add(spreadsheetId)
        self.svc.calls.append(("values.get", tab, a1))

        def run():
            rows = self.svc.tabs[tab]
            if re.match(r"^A1:[A-Z]+1$", a1):
                return {"values": [rows[0]]} if rows else {}
            if re.match(r"^A2:[A-Z]+$", a1):
                return {"values": [r for r in rows[1:]]} if len(rows) > 1 else {}
            if a1 == "A:A":
                return {"values": [[r[0]] if r else [] for r in rows]}
            if re.match(r"^A1:[A-Z]+$", a1):
                return {"values": [list(r) for r in rows]} if rows else {}
            raise AssertionError(f"unexpected range {a1}")
        return _Exec(run)

    def batchUpdate(self, spreadsheetId=None, body=None, **kw):
        self.svc.ids.add(spreadsheetId)
        self.svc.calls.append(("values.batchUpdate", [d["range"] for d in body["data"]]))
        exc, landed = self._maybe_fail("batchUpdate")

        def run():
            def apply():
                for d in body["data"]:
                    tab, a1 = _tab_and_range(d["range"])
                    col = re.match(r"^([A-Z]+)(\d+)$", a1)
                    letters, n = col.group(1), int(col.group(2))
                    ci = 0
                    for ch in letters:
                        ci = ci * 26 + ord(ch) - 64
                    ci -= 1
                    rows = self.svc.tabs[tab]
                    while len(rows) < n:
                        rows.append([])
                    while len(rows[n - 1]) <= ci:
                        rows[n - 1].append("")
                    rows[n - 1][ci] = d["values"][0][0]
            if exc is not None:
                if landed:
                    apply()
                raise exc
            apply()
            return {}
        return _Exec(run)

    def clear(self, spreadsheetId=None, range=None, body=None, **kw):
        tab, a1 = _tab_and_range(range)
        self.svc.ids.add(spreadsheetId)
        self.svc.calls.append(("values.clear", tab, a1))

        def run():
            self.svc.tabs[tab] = []
            return {}
        return _Exec(run)

    def update(self, spreadsheetId=None, range=None, valueInputOption=None, body=None, **kw):
        tab, a1 = _tab_and_range(range)
        self.svc.ids.add(spreadsheetId)
        self.svc.calls.append(("values.update", tab, a1))

        def run():
            n = int(re.sub(r"[A-Z]+", "", a1))
            col = 0                                        # like Sheets: "AI1" writes starting AT column AI, not at column A
            for ch in re.match(r"[A-Z]+", a1).group(0):
                col = col * 26 + (ord(ch) - 64)
            col -= 1
            rows = self.svc.tabs[tab]
            while len(rows) < n:
                rows.append([])
            cells = list(body["values"][0])
            row = rows[n - 1]
            if col == 0:
                rows[n - 1] = cells
            else:
                row.extend([""] * (col - len(row)))
                row[col:col + len(cells)] = cells
            return {}
        return _Exec(run)

    def append(self, spreadsheetId=None, range=None, valueInputOption=None, insertDataOption=None, body=None, **kw):
        tab, a1 = _tab_and_range(range)
        self.svc.ids.add(spreadsheetId)
        self.svc.calls.append(("values.append", tab, a1, len(body["values"])))
        exc, landed = self._maybe_fail("append")

        def place(rows):
            """Where Sheets actually puts an appended row: after the TABLE THAT CONTAINS THE ANCHOR CELL.

            A table ends at the first blank row below the anchor, so an A1 anchor on a tab whose middle rows were
            cleared by hand stops at that gap and the rows land in the middle of the tab -- which is what put the
            owner's products on row 34 while their sheet showed data to row 772. Modelled here so a test can see it.
            """
            grid = self.svc.tabs[tab]
            m = re.match(r"^A(\d+)", a1 or "A1")
            start = int(m.group(1)) if m else 1
            end = start
            while end < len(grid) and any(str(c).strip() for c in grid[end]):
                end += 1                                        # walk down while the NEXT row still holds data
            for i, r in enumerate(rows):
                at = end + i
                while len(grid) <= at:
                    grid.append([])
                grid[at] = list(r)

        def run():
            if exc is not None:
                if landed:
                    place([list(r) for r in body["values"]])
                raise exc
            place([list(r) for r in body["values"]])
            return {}
        return _Exec(run)


class TransientError(Exception):
    status_code = 503


_GOOGLE_PREFIXES = ("google", "googleapiclient", "app.google_services", "app.backend_sync", "app.gemini_service",
                    "google_auth_oauthlib", "tenacity")


def forget_new_google_modules(test_case):
    """Importing the legacy Google modules inside a test (lazy reuse) must not leak into other tests that assert
    'no Google module was loaded'. Remove whatever this test added to sys.modules once it finishes."""
    before = set(sys.modules)

    def cleanup():
        for name in list(sys.modules):
            if name not in before and name.split(".")[0] in {p.split(".")[0] for p in _GOOGLE_PREFIXES} | {"app"} \
                    and (name.startswith(_GOOGLE_PREFIXES)):
                sys.modules.pop(name, None)
    test_case.addCleanup(cleanup)


def legacy_master_header():
    """The REAL 47-column MASTER header, parsed from app/google_services.py source (no Google import needed)."""
    import pathlib
    src = pathlib.Path("app/google_services.py").read_text(encoding="utf-8")
    block = src[src.index('"MASTER": ['):]
    block = block[:block.index("],")]
    return re.findall(r'"([^"]+)",', block)


def master_row(header, **cells):
    """A legacy MASTER row as persist_tile + append_product leave it: ids/image/drive filled, text blank."""
    row = [""] * len(header)
    defaults = {"Resolved Finish": "UNKNOWN", "Resolved Budget": "UNKNOWN", "Status": "ACTIVE"}
    for k, v in {**defaults, **cells}.items():
        row[header.index(k)] = v
    return row
