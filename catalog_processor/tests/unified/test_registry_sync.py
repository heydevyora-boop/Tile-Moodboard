"""Deleting a catalogue's files from Drive must make the next run extract it again (not call it a duplicate)."""
import json
import os
import tempfile
import types
import unittest

from app import unified_orchestrator as O
from app.unified_registry_sync import drive_file_state, sync_registries

PDF = "D:/x/Shape touch Pro.pdf"
URL = "https://drive.google.com/file/d/{}/view"


class HttpErr(Exception):
    def __init__(self, status):
        self.resp = types.SimpleNamespace(status=status)


class FakeDrive:
    def __init__(self, present=(), trashed=(), error=()):
        self.present, self.trashed, self.error, self.asked = set(present), set(trashed), set(error), []

    def files(self):
        return self

    def get(self, fileId=None, fields=None, supportsAllDrives=None):
        self.asked.append(fileId)

        def run():
            if fileId in self.error:
                raise HttpErr(500)
            if fileId in self.trashed:
                return {"id": fileId, "trashed": True}
            if fileId in self.present:
                return {"id": fileId, "trashed": False}
            raise HttpErr(404)
        return types.SimpleNamespace(execute=run)


class Sync(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        self.d = d.name
        self.files = {k: os.path.join(self.d, f"{k}.json") for k in ("product", "source", "visual", "old_visual", "folders")}
        prod = {"CODE|a": {"product_id": "P1", "pdf_name": "Shape touch Pro.pdf", "drive_url": URL.format("FILE_ONE_0000000000")},
                "NAME|a": {"product_id": "P1", "pdf_name": "Shape touch Pro.pdf", "drive_url": URL.format("FILE_ONE_0000000000")},
                "CODE|b": {"product_id": "P2", "pdf_name": "Shape touch Pro.pdf", "drive_url": URL.format("FILE_TWO_0000000000")},
                "CODE|o": {"product_id": "P9", "pdf_name": "Other.pdf", "drive_url": URL.format("FILE_OTHER_00000000")}}
        src = {"h1": {"product_id": "P1", "pdf_name": "Shape touch Pro.pdf", "status": "COMPLETE"},
               "h2": {"product_id": "P2", "pdf_name": "Shape touch Pro.pdf", "status": "COMPLETE"},
               "h3": {"product_id": None, "pdf_name": "Shape touch Pro.pdf", "status": "DUPLICATE"},
               "h9": {"product_id": "P9", "pdf_name": "Other.pdf", "status": "COMPLETE"}}
        vis = {"v1": {"metadata": {"product_id": "P1"}}, "v2": {"metadata": {"product_id": "P2"}}}
        folders = {"seron|pro": {"brand_folder_id": "BRAND", "catalog_folder_id": "CAT"}}
        for k, v in (("product", prod), ("source", src), ("visual", vis), ("old_visual", {}), ("folders", folders)):
            json.dump(v, open(self.files[k], "w"))
        self.logs = []

    def run_sync(self, drive):
        return sync_registries(PDF, self.files, lambda: drive, self.d, log=self.logs.append)

    def load(self, k):
        return json.load(open(self.files[k]))

    def test_deleted_drive_file_is_forgotten_and_everything_pointing_at_it(self):
        rep = self.run_sync(FakeDrive(present={"FILE_TWO_0000000000", "FILE_OTHER_00000000", "BRAND", "CAT"}))
        self.assertEqual(rep["forgotten_products"], ["P1"])
        self.assertEqual(sorted(self.load("product")), ["CODE|b", "CODE|o"])          # both aliases of P1 gone
        self.assertEqual(sorted(self.load("source")), ["h2", "h9"])                    # h1 (P1) and h3 (unverifiable, this PDF) gone
        self.assertEqual(sorted(self.load("visual")), ["v2"])
        self.assertTrue(os.path.isfile(os.path.join(rep["backup"], "source.json")))    # backup first
        self.assertEqual(len(json.load(open(os.path.join(rep["backup"], "source.json")))), 4)

    def test_product_without_an_identity_key_is_found_through_the_visual_registry(self):
        """A product named only by the series title / a size gets no product-registry entry; its tile is in the visual registry."""
        vis = self.load("visual")
        vis["v3"] = {"metadata": {"product_id": "P3", "pdf_name": "Shape touch Pro.pdf", "drive_url": URL.format("FILE_THREE_00000000")}}
        json.dump(vis, open(self.files["visual"], "w"))
        src = self.load("source")
        src["h4"] = {"product_id": "P3", "pdf_name": "Shape touch Pro.pdf", "status": "COMPLETE"}
        json.dump(src, open(self.files["source"], "w"))
        rep = self.run_sync(FakeDrive(present={"FILE_ONE_0000000000", "FILE_TWO_0000000000", "BRAND", "CAT"}))   # FILE_THREE deleted
        self.assertEqual(rep["forgotten_products"], ["P3"])
        self.assertNotIn("v3", self.load("visual"))
        self.assertNotIn("h4", self.load("source"))
        self.assertIn("v1", self.load("visual"))                                          # the products still in Drive stay

    def test_trashed_counts_as_deleted(self):
        rep = self.run_sync(FakeDrive(present={"BRAND", "CAT", "FILE_OTHER_00000000"}, trashed={"FILE_ONE_0000000000", "FILE_TWO_0000000000"}))
        self.assertEqual(rep["forgotten_products"], ["P1", "P2"])
        self.assertEqual(sorted(self.load("product")), ["CODE|o"])                     # another PDF's entries are never touched

    def test_everything_still_in_drive_changes_nothing_and_writes_no_backup(self):
        before = {k: open(p).read() for k, p in self.files.items()}
        rep = self.run_sync(FakeDrive(present={"FILE_ONE_0000000000", "FILE_TWO_0000000000", "BRAND", "CAT"}))
        self.assertEqual(rep["forgotten_products"], [])
        self.assertIsNone(rep["backup"])
        self.assertEqual({k: open(p).read() for k, p in self.files.items()}, before)

    def test_doubt_never_deletes_anything(self):                                         # 500 / network / permission error
        before = {k: open(p).read() for k, p in self.files.items()}
        rep = self.run_sync(FakeDrive(present={"BRAND", "CAT"}, error={"FILE_ONE_0000000000", "FILE_TWO_0000000000"}))
        self.assertEqual((rep["forgotten_products"], rep["kept_unknown"]), ([], 2))
        self.assertEqual({k: open(p).read() for k, p in self.files.items()}, before)

    def test_unreachable_drive_changes_nothing(self):
        before = {k: open(p).read() for k, p in self.files.items()}
        def boom():
            raise RuntimeError("no credentials")
        sync_registries(PDF, self.files, boom, self.d, log=self.logs.append)
        self.assertEqual({k: open(p).read() for k, p in self.files.items()}, before)
        self.assertIn("skipped", self.logs[0])

    def test_deleted_catalogue_folder_is_forgotten_so_it_is_re_created(self):
        rep = self.run_sync(FakeDrive(present={"FILE_ONE_0000000000", "FILE_TWO_0000000000", "BRAND"}))   # CAT folder deleted
        self.assertEqual(rep["folders_forgotten"], ["seron|pro"])
        self.assertEqual(self.load("folders"), {})

    def test_file_state(self):
        self.assertEqual(drive_file_state(FakeDrive(present={"A"}), "A"), "present")
        self.assertEqual(drive_file_state(FakeDrive(), "A"), "missing")
        self.assertEqual(drive_file_state(FakeDrive(error={"A"}), "A"), "unknown")


class Wiring(unittest.TestCase):
    def mod(self, d):
        return types.SimpleNamespace(**{n: os.path.join(d, n.lower() + ".json") for n in (
            "PRODUCT_REGISTRY_FILE", "SOURCE_HASH_REGISTRY_FILE", "DUPLICATE_REGISTRY_FILE", "OLD_DUPLICATE_REGISTRY_FILE",
            "DRIVE_FOLDER_REGISTRY_FILE")}, _get_cached_drive_service=lambda: FakeDrive())

    def test_runs_only_for_a_live_run(self):
        calls = []
        import app.unified_registry_sync as S
        orig = S.sync_registries
        S.sync_registries = lambda *a, **k: calls.append(a)
        try:
            with tempfile.TemporaryDirectory() as d:
                live = {"UNIFIED_METADATA_ENABLED": "true", "UNIFIED_METADATA_DRY_RUN": "false"}
                O.sync_local_registries(PDF, self.mod(d), live, d)
                O.sync_local_registries(PDF, self.mod(d), {"UNIFIED_METADATA_ENABLED": "true"}, d)                    # dry-run default
                O.sync_local_registries(PDF, self.mod(d), {}, d)                                                      # flag off
                O.sync_local_registries(PDF, self.mod(d), dict(live, UNIFIED_REGISTRY_SYNC="false"), d)               # switched off
                O.sync_local_registries(PDF, types.SimpleNamespace(), live, d)                                        # not the real pipeline
        finally:
            S.sync_registries = orig
        self.assertEqual(len(calls), 1)

    def test_a_failure_never_stops_the_extraction(self):
        import contextlib, io
        mod = self.mod(tempfile.gettempdir())
        mod._get_cached_drive_service = lambda: (_ for _ in ()).throw(RuntimeError("x"))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            O.sync_local_registries(PDF, mod, {"UNIFIED_METADATA_ENABLED": "true", "UNIFIED_METADATA_DRY_RUN": "false"}, tempfile.gettempdir())


if __name__ == "__main__":
    unittest.main()


class NumpyValuesInRegistries(unittest.TestCase):
    """'Sheets ERROR: Object of type int64 is not JSON serializable' made every finished product fail after its Drive upload."""

    def test_registry_writers_accept_numpy_numbers(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy not installed")
        from tests.unified.fakes_google import forget_new_google_modules
        forget_new_google_modules(self)                    # importing the pipeline loads Google modules: undo for the 'no Google' tests
        try:
            import app.catalog_pipeline as cp
        except ImportError:
            self.skipTest("app.catalog_pipeline is not importable in this venv")
        data = {"page": np.int64(15), "score": np.float32(0.5), "ok": np.bool_(True), "ids": {1, 2}, "n": [np.int64(3)]}
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "r.json")
            cp._save_json_file(p, data)
            back = json.load(open(p))
            self.assertEqual((back["page"], back["ok"], back["n"]), (15, True, [3]))
            self.assertAlmostEqual(back["score"], 0.5)
            self.assertEqual(sorted(back["ids"]), [1, 2])
            self.assertEqual(json.dumps(data, default=cp._json_default).count("15"), 1)
