"""Step 17: staging adapter tests -- fake Sheets/Drive clients only, no network, no Google libraries."""
import hashlib
import os
import socket
import tempfile
import unittest
from unittest import mock

from app import unified_staging_adapter as A
from app import unified_staging_drive as D
from app import unified_staging_pipeline as P
from app.unified_record import UNIFIED_STAGING_COLUMNS as COLS, UnifiedProduct


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def prod(uid="cat:p001:i01", content=b"img-1", sku="SE-DIO-CR-800X1600-MAT", status="generated", **kw):
    d = dict(unified_id=uid, catalogue_name="Cat", catalogue_source="profile", pdf_name="c.pdf", original_page=1,
             image_index=1, image_file=f"{uid.replace(':', '_')}.png", image_sha256=sha(content),
             product_name="Craft Dior", brand="Seron", collection="Carving", size="800x1600mm", finish="Matt",
             product_code=sku, sku_status=status)
    d.update(kw)
    return UnifiedProduct(**d)


class FakeSheets:
    def __init__(self, header="ok", fail=None):
        self.header = list(COLS) if header == "ok" else header
        self.rows, self.calls, self.fail = [], [], list(fail or [])

    def _maybe_fail(self, op):
        for i, (o, exc, land) in enumerate(self.fail):
            if o == op:
                self.fail.pop(i)
                return exc, land
        return None, False

    def get_header(self):
        self.calls.append("get_header"); return self.header
    def set_header(self, cols):
        self.calls.append("set_header"); self.header = list(cols)
    def get_rows(self):
        self.calls.append("get_rows"); return [list(r) for r in self.rows]
    def append_row(self, row):
        self.calls.append("append_row")
        exc, land = self._maybe_fail("append_row")
        if exc and land:
            self.rows.append(list(row))          # uncertain failure: the write actually landed
        if exc:
            raise exc
        self.rows.append(list(row))
    def update_row(self, n, row):
        self.calls.append("update_row")
        exc, _ = self._maybe_fail("update_row")
        if exc:
            raise exc
        self.rows[n - 2] = list(row)


class HttpErr(Exception):
    def __init__(self, status): super().__init__(f"http {status}"); self.status = status


class FakeDrive:
    def __init__(self, fail_create=None):
        self.files, self.calls, self.fail_create = [], [], list(fail_create or [])
    def find_files(self, props):
        self.calls.append(("find", dict(props)))
        return [f for f in self.files if all(f["appProperties"].get(k) == v for k, v in props.items())]
    def create_file(self, name, parent, path, props):
        self.calls.append(("create", name))
        if self.fail_create:
            exc, land = self.fail_create.pop(0)
            if land:
                self.files.append({"id": f"id{len(self.files)}", "name": name, "webViewLink": "u", "appProperties": dict(props)})
            raise exc
        f = {"id": f"id{len(self.files)}", "name": name, "webViewLink": f"https://drive/{len(self.files)}", "appProperties": dict(props)}
        self.files.append(f)
        return {"id": f["id"], "webViewLink": f["webViewLink"]}
    # deliberately NO update / permissions methods: any call would raise AttributeError


def adapter(client, **kw):
    return A.StagingSheetsAdapter(client, dry_run=False, staging_id="stg", production_ids=["prod"], delay=0, **kw)


class Schema(unittest.TestCase):
    def test_31_columns_and_order(self):
        self.assertEqual(len(COLS), 31)
        self.assertEqual(COLS[-3:], ["Product Code / SKU", "SKU Status", "SKU Issues"])
        self.assertEqual(A.validate_row(prod().to_staging_row()), [])

    def test_header_mismatch_refused(self):
        fs = FakeSheets(header=COLS[:-1])
        with self.assertRaises(A.SchemaError):
            adapter(fs).upsert([prod()])
        self.assertNotIn("append_row", fs.calls)

    def test_mandatory_and_malformed(self):
        bad = [prod(uid=""), prod(catalogue_name=""), prod(pdf_name=""), prod(image_file=""),
               prod(original_page=0), prod(image_sha256="abc"), prod(uid="a b"), prod(sku="bad sku"),
               prod(sku="SE-DIO-CR-800X1600-MAT", status="missing_fields"), prod(sku=None, status="generated")]
        for p in bad:
            self.assertTrue(A.validate_row(p.to_staging_row()), p)
        rep = adapter(FakeSheets()).upsert(bad)
        self.assertEqual(len(rep["rejected"]), len(bad))
        self.assertEqual(rep["inserted"], 0)

    def test_blank_sku_and_optional_fields_valid(self):
        p = prod(sku=None, status="missing_fields", brand=None, collection=None, size=None, finish=None,
                 sku_issues=["brand missing"])
        self.assertEqual(A.validate_row(p.to_staging_row()), [])
        fs = FakeSheets(); adapter(fs).upsert([p])
        self.assertEqual(fs.rows[0][COLS.index("Product Code / SKU")], "")
        self.assertEqual(fs.rows[0][COLS.index("SKU Status")], "missing_fields")
        self.assertEqual(fs.rows[0][COLS.index("SKU Issues")], "brand missing")
        self.assertEqual(fs.rows[0][COLS.index("Brand")], "")


class Upsert(unittest.TestCase):
    def test_insert_update_unchanged(self):
        fs = FakeSheets(); a = adapter(fs)
        p = prod()
        self.assertEqual(a.upsert([p])["inserted"], 1)
        self.assertEqual(a.upsert([p])["unchanged"], 1)
        self.assertEqual(len(fs.rows), 1)
        p2 = prod(product_name="Craft Dior Grey")
        rep = a.upsert([p2])
        self.assertEqual((rep["updated"], rep["inserted"], len(fs.rows)), (1, 0, 1))
        self.assertEqual(fs.rows[0][COLS.index("Product Name")], "Craft Dior Grey")

    def test_repeated_records_same_sku_stay_separate(self):
        fs = FakeSheets()
        ps = [prod(uid=f"cat:p001:i0{i}", content=b"x%d" % i) for i in range(1, 4)]
        self.assertEqual({p.product_code for p in ps}, {"SE-DIO-CR-800X1600-MAT"})
        rep = adapter(fs).upsert(ps)
        self.assertEqual((rep["inserted"], len(fs.rows)), (3, 3))
        # re-running changes nothing, SKU is never the key
        self.assertEqual(adapter(fs).upsert(ps)["unchanged"], 3)
        # changing one record's SKU updates only that row
        ps[1] = prod(uid="cat:p001:i02", content=b"x2", sku=None, status="collision")
        rep = adapter(fs).upsert(ps)
        self.assertEqual((rep["updated"], rep["unchanged"], len(fs.rows)), (1, 2, 3))

    def test_duplicate_unified_id_in_batch(self):
        fs = FakeSheets()
        same = adapter(fs).upsert([prod(), prod()])
        self.assertEqual((same["inserted"], len(fs.rows), same["rejected"]), (1, 1, []))
        fs2 = FakeSheets()
        diff = adapter(fs2).upsert([prod(), prod(product_name="Other")])
        self.assertEqual((diff["inserted"], len(fs2.rows)), (0, 0))
        self.assertEqual(len(diff["rejected"]), 1)

    def test_duplicate_id_already_in_sheet_refused(self):
        fs = FakeSheets(); adapter(fs).upsert([prod()])
        fs.rows.append(list(fs.rows[0]))
        with self.assertRaises(A.SchemaError):
            adapter(fs).upsert([prod(product_name="X")])

    def test_dry_run_default_makes_no_writes(self):
        fs = FakeSheets()
        a = A.StagingSheetsAdapter(fs)                      # defaults
        self.assertTrue(a.dry_run)
        rep = a.upsert([prod()])
        self.assertEqual((rep["dry_run"], rep["inserted"], fs.rows), (True, 1, []))
        for forbidden in ("append_row", "update_row", "set_header"):
            self.assertNotIn(forbidden, fs.calls)
        self.assertEqual(A.StagingSheetsAdapter().upsert([prod()])["inserted"], 1)   # no client at all

    def test_live_mode_safety_gates(self):
        with self.assertRaises(A.LiveWritesRefused):
            A.StagingSheetsAdapter(None, dry_run=False, staging_id="s")
        with self.assertRaises(A.StagingTargetError):
            A.StagingSheetsAdapter(FakeSheets(), dry_run=False, staging_id="prod", production_ids=["prod"])
        with self.assertRaises(A.StagingTargetError):
            A.StagingSheetsAdapter(FakeSheets(), dry_run=False, staging_id="")
        real = type("Resource", (), {"__module__": "googleapiclient.discovery"})()
        with self.assertRaises(A.LiveWritesRefused):
            A.StagingSheetsAdapter(real, dry_run=False, staging_id="s", production_ids=["p"])


class Failures(unittest.TestCase):
    def test_transient_then_success(self):
        fs = FakeSheets(fail=[("append_row", HttpErr(503), False)])
        rep = adapter(fs).upsert([prod()])
        self.assertEqual((rep["inserted"], len(fs.rows), rep["errors"]), (1, 1, []))
        self.assertEqual(fs.calls.count("append_row"), 2)

    def test_uncertain_failure_does_not_duplicate(self):
        fs = FakeSheets(fail=[("append_row", TimeoutError("lost response"), True)])
        rep = adapter(fs).upsert([prod()])
        self.assertEqual(len(fs.rows), 1)                    # first attempt landed; retry detected it
        self.assertEqual(fs.calls.count("append_row"), 1)
        self.assertEqual(rep["errors"], [])

    def test_permanent_not_retried(self):
        fs = FakeSheets(fail=[("append_row", HttpErr(403), False), ("append_row", HttpErr(403), False)])
        rep = adapter(fs).upsert([prod()])
        self.assertEqual(fs.calls.count("append_row"), 1)
        self.assertEqual(rep["errors"][0]["kind"], "PermanentStagingError")
        self.assertEqual(rep["inserted"], 0)

    def test_transient_exhausted_is_bounded_and_recorded(self):
        fs = FakeSheets(fail=[("append_row", HttpErr(503), False)] * 10)
        rep = adapter(fs, retries=3).upsert([prod(), prod(uid="cat:p001:i02", content=b"2")])
        self.assertEqual(fs.calls.count("append_row"), 6)    # 3 bounded attempts per record
        self.assertEqual(len(rep["errors"]), 2)
        self.assertEqual(rep["errors"][0]["kind"], "TransientStagingError")
        self.assertEqual(fs.rows, [])

    def test_one_failure_does_not_block_other_records(self):
        fs = FakeSheets(fail=[("append_row", HttpErr(400), False)])
        rep = adapter(fs).upsert([prod(), prod(uid="cat:p001:i02", content=b"2")])
        self.assertEqual((rep["inserted"], len(rep["errors"]), len(fs.rows)), (1, 1, 1))


class DriveTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.addCleanup(self.t.cleanup)

    def img(self, name, content):
        p = os.path.join(self.t.name, name)
        with open(p, "wb") as f: f.write(content)
        return p

    def drv(self, fd=None, **kw):
        return D.StagingDriveAdapter(fd or FakeDrive(), dry_run=False, staging_folder_id="stg",
                                     production_folder_ids=["prod"], delay=0, **kw)

    def test_create_only_and_returns_id_url(self):
        fd = FakeDrive(); p = self.img("a.png", b"A")
        r = self.drv(fd).upload("u1", p, sha(b"A"), "a.png")
        self.assertEqual((r["status"], r["file_id"]), (D.UPLOADED, "id0"))
        self.assertTrue(r["url"].startswith("https://"))
        self.assertTrue(r["name"].startswith("u1__"))
        self.assertEqual([c[0] for c in fd.calls].count("create"), 1)

    def test_reupload_same_record_is_idempotent(self):
        fd = FakeDrive(); p = self.img("a.png", b"A"); d = self.drv(fd)
        d.upload("u1", p, sha(b"A"), "a.png")
        r = d.upload("u1", p, sha(b"A"), "a.png")
        self.assertEqual(r["status"], D.ALREADY_UPLOADED)
        self.assertEqual(len(fd.files), 1)

    def test_same_filename_different_content_never_overwrites(self):
        fd = FakeDrive(); d = self.drv(fd)
        p1 = self.img("tile.png", b"A"); d.upload("u1", p1, sha(b"A"), "tile.png")
        p2 = self.img("tile.png", b"B")                       # same file name, new bytes
        r = d.upload("u1", p2, sha(b"B"), "tile.png")
        self.assertEqual(r["status"], D.CONFLICT)
        self.assertEqual(len(fd.files), 1)
        self.assertEqual(fd.files[0]["appProperties"]["sha256"], sha(b"A"))
        # a different record with the same file name and other content gets its own, differently named file
        r2 = d.upload("u2", p2, sha(b"B"), "tile.png")
        self.assertEqual(r2["status"], D.UPLOADED)
        self.assertEqual(len({f["name"] for f in fd.files}), 2)

    def test_duplicate_content_reused_not_reuploaded(self):
        fd = FakeDrive(); d = self.drv(fd); p = self.img("a.png", b"A")
        first = d.upload("u1", p, sha(b"A"), "a.png")
        r = d.upload("u2", p, sha(b"A"), "a.png")
        self.assertEqual((r["status"], r["file_id"]), (D.DUPLICATE_CONTENT_REUSED, first["file_id"]))
        self.assertEqual(len(fd.files), 1)

    def test_hash_mismatch_and_missing_file_send_nothing(self):
        fd = FakeDrive(); d = self.drv(fd); p = self.img("a.png", b"A")
        self.assertEqual(d.upload("u1", p, sha(b"OTHER"), "a.png")["status"], D.HASH_MISMATCH)
        self.assertEqual(d.upload("u1", os.path.join(self.t.name, "nope.png"), sha(b"A"))["status"], D.FILE_MISSING)
        self.assertEqual(fd.calls, [])

    def test_no_public_permission_and_no_update_api(self):
        fd = FakeDrive(); d = self.drv(fd); d.upload("u1", self.img("a.png", b"A"), sha(b"A"), "a.png")
        self.assertFalse(hasattr(fd, "update_file")); self.assertFalse(hasattr(fd, "permissions"))
        self.assertEqual({c[0] for c in fd.calls}, {"find", "create"})

    def test_legacy_upload_file_never_referenced(self):
        import ast, inspect
        for mod in (A, D, P):
            tree = ast.parse(inspect.getsource(mod))
            for n in ast.walk(tree):
                if isinstance(n, (ast.Import, ast.ImportFrom)):
                    names = [getattr(n, "module", None) or ""] + [a.name for a in n.names]
                    self.assertFalse(any("google_services" in x or x == "upload_file" for x in names), names)
                if isinstance(n, ast.Name):
                    self.assertNotEqual(n.id, "upload_file")
                if isinstance(n, ast.Attribute):
                    self.assertNotEqual(n.attr, "upload_file")

    def test_uncertain_create_failure_does_not_duplicate(self):
        fd = FakeDrive(fail_create=[(TimeoutError("lost"), True)])
        r = self.drv(fd).upload("u1", self.img("a.png", b"A"), sha(b"A"), "a.png")
        self.assertEqual(r["status"], D.UPLOADED)
        self.assertEqual(len(fd.files), 1)

    def test_permanent_create_failure_reported_not_raised(self):
        fd = FakeDrive(fail_create=[(HttpErr(403), False)])
        r = self.drv(fd).upload("u1", self.img("a.png", b"A"), sha(b"A"), "a.png")
        self.assertEqual(r["status"], D.FAILED)
        self.assertEqual(len(fd.files), 0)

    def test_dry_run_default(self):
        fd = FakeDrive(); p = self.img("a.png", b"A")
        r = D.StagingDriveAdapter(fd).upload("u1", p, sha(b"A"), "a.png")
        self.assertEqual(r["status"], D.DRY_RUN); self.assertEqual(fd.calls, [])
        with self.assertRaises(A.StagingTargetError):
            D.StagingDriveAdapter(fd, dry_run=False, staging_folder_id="prod", production_folder_ids=["prod"])
        before = open(p, "rb").read(); D.StagingDriveAdapter(fd).upload("u1", p, sha(b"A"), "a.png")
        self.assertEqual(open(p, "rb").read(), before)


class Association(unittest.TestCase):
    def test_image_to_record_by_id_and_hash_not_sku(self):
        with tempfile.TemporaryDirectory() as t:
            ps = []
            for i in (1, 2):
                c = b"img-%d" % i
                p = prod(uid=f"cat:p001:i0{i}", content=c)       # SAME SKU for both
                open(os.path.join(t, p.image_file), "wb").write(c)
                ps.append(p)
            fs, fd = FakeSheets(), FakeDrive()
            rep = P.stage_records(ps, t, adapter(fs), D.StagingDriveAdapter(fd, dry_run=False, staging_folder_id="s",
                                                                               production_folder_ids=["p"], delay=0))
            self.assertEqual(len(fs.rows), 2)
            links = {r[0]: r[COLS.index("Drive Link")] for r in fs.rows}
            self.assertEqual(len(set(links.values())), 2)         # separate files, same SKU
            self.assertTrue(all(r[COLS.index("Drive Link Status")] == D.UPLOADED for r in fs.rows))
            self.assertEqual(ps[0].drive_link, "")                # input records not mutated
            self.assertEqual(ps[0].drive_link_status, "DRY_RUN_NOT_UPLOADED")

    def test_rerun_is_fully_idempotent_for_sheet_rows(self):
        with tempfile.TemporaryDirectory() as t:
            ps = []
            for i in (1, 2, 3):
                c = b"same" if i == 3 else b"img-%d" % i           # record 3 duplicates record 1? no: 'same' is unique
                p = prod(uid=f"cat:p001:i0{i}", content=(b"img-1" if i == 3 else c))   # i3 repeats i1's bytes
                open(os.path.join(t, p.image_file), "wb").write(b"img-1" if i == 3 else c)
                ps.append(p)
            fs, fd = FakeSheets(), FakeDrive()
            sh = adapter(fs)
            dr = D.StagingDriveAdapter(fd, dry_run=False, staging_folder_id="s", production_folder_ids=["p"], delay=0)
            r1 = P.stage_records(ps, t, sh, dr)
            r2 = P.stage_records(ps, t, sh, dr)
            self.assertEqual((r1["sheets"]["inserted"], len(fd.files)), (3, 2))
            self.assertEqual((r2["sheets"]["inserted"], r2["sheets"]["updated"], r2["sheets"]["unchanged"]), (0, 0, 3))
            self.assertEqual(len(fd.files), 2)
            self.assertEqual(r2["drive_counts"], {D.ALREADY_UPLOADED: 2, D.DUPLICATE_CONTENT_REUSED: 1})

    def test_missing_image_still_staged_with_status(self):
        with tempfile.TemporaryDirectory() as t:
            fs = FakeSheets()
            rep = P.stage_records([prod()], t, adapter(fs), D.StagingDriveAdapter(FakeDrive()))
            self.assertEqual(fs.rows[0][COLS.index("Drive Link Status")], D.FILE_MISSING)
            self.assertEqual(fs.rows[0][COLS.index("Drive Link")], "")

    def test_full_dry_run_no_calls(self):
        with tempfile.TemporaryDirectory() as t:
            p = prod(); open(os.path.join(t, p.image_file), "wb").write(b"img-1")
            fs, fd = FakeSheets(), FakeDrive()
            rep = P.stage_records([p], t, A.StagingSheetsAdapter(fs), D.StagingDriveAdapter(fd))
            self.assertTrue(rep["sheets"]["dry_run"]); self.assertEqual((fs.rows, fd.files, fd.calls), ([], [], []))
            self.assertEqual(rep["drive_counts"], {D.DRY_RUN: 1})


class NoExternalCalls(unittest.TestCase):
    def test_no_network_and_no_google_modules(self):
        import sys
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network used")):
            with tempfile.TemporaryDirectory() as t:
                p = prod(); open(os.path.join(t, p.image_file), "wb").write(b"img-1")
                P.stage_records([p], t, adapter(FakeSheets()),
                                D.StagingDriveAdapter(FakeDrive(), dry_run=False, staging_folder_id="s",
                                                      production_folder_ids=["p"], delay=0))
        for m in ("googleapiclient", "google.oauth2", "app.google_services", "app.backend_sync", "app.gemini_service"):
            self.assertNotIn(m, sys.modules, m)


if __name__ == "__main__":
    unittest.main()
