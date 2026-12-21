"""Backend re-sync: engine-approved text only, productCode stays the legacy Product ID. Mock sync function."""
import unittest

from app import unified_backend_resync as B
from app.unified_drive_handoff import DriveResult, LINKED_FROM_COLLECTOR, LINKED_FROM_MASTER
from tests.unified.fakes_google import prod

URL = "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUv/view"


def drv(**kw):
    d = dict(status=LINKED_FROM_COLLECTOR, url=URL, file_id="1AbCdEfGhIjKlMnOpQrStUv", source="collector",
             image_type="CORNER")
    d.update(kw)
    return DriveResult(**d)


class Calls:
    OK = {"ok": True}

    def __init__(self, ret=OK, exc=None):
        self.calls, self.ret, self.exc = [], ret, exc

    def __call__(self, **kw):
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        return self.ret


class Resync(unittest.TestCase):
    def test_verified_tile_uploaded_this_run_is_synced_with_engine_text_only(self):
        fn = Calls()
        rep = B.resync_backend([("SERON-CARV-0001", "Seron", prod(), drv())], fn, dry_run=False)
        self.assertEqual((rep["synced"], rep["failed"], rep["skipped"]), (1, 0, []))
        k = fn.calls[0]
        self.assertEqual(k["product_code"], "SERON-CARV-0001")          # legacy Product ID, never SKU / Unified ID
        self.assertNotEqual(k["product_code"], prod().product_code)
        self.assertNotEqual(k["product_code"], prod().unified_id)
        self.assertEqual((k["product_name"], k["size"], k["finish"], k["collection"]),
                         ("Craft Dior Thunder", "800x1600mm", "Matt", "Carving"))
        self.assertEqual(k["brand"], "Seron")
        self.assertEqual(k["image_type"], "CORNER")                       # the extractor's tile type is preserved
        self.assertEqual(k["image_url"], URL)

    def test_needs_review_is_never_pushed(self):
        fn = Calls()
        review = prod(verification_status="needs_review", product_name=None, product_code=None, sku_status="missing_fields")
        rep = B.resync_backend([("P-1", "Seron", review, drv())], fn, dry_run=False)
        self.assertEqual(fn.calls, [])
        self.assertEqual(rep["skipped"][0]["reason"], "metadata_not_verified")

    def test_no_image_type_or_not_uploaded_this_run_means_no_resync(self):
        fn = Calls()
        rep = B.resync_backend([("P-1", "Seron", prod(), drv(image_type="")),
                                ("P-2", "Seron", prod(uid="c:p002:i01"), drv(status=LINKED_FROM_MASTER, source="legacy_master_readback")),
                                ("P-3", "Seron", prod(uid="c:p003:i01"), None)], fn, dry_run=False)
        self.assertEqual(fn.calls, [])
        self.assertEqual(len(rep["skipped"]), 3)

    def test_missing_ids_are_skipped(self):
        fn = Calls()
        rep = B.resync_backend([("", "Seron", prod(), drv()), ("P-1", "", prod(), drv())], fn, dry_run=False)
        self.assertEqual(fn.calls, [])
        self.assertEqual({s["reason"] for s in rep["skipped"]}, {"no_product_id_or_brand"})

    def test_dry_run_and_missing_function_never_call_the_backend(self):
        fn = Calls()
        rep = B.resync_backend([("P-1", "Seron", prod(), drv())], fn, dry_run=True)
        self.assertEqual((rep["planned"], rep["synced"], fn.calls), (1, 0, []))
        rep = B.resync_backend([("P-1", "Seron", prod(), drv())], None, dry_run=False)
        self.assertEqual(rep["synced"], 0)

    def test_failures_are_counted_and_never_raised(self):
        self.assertEqual(B.resync_backend([("P-1", "Seron", prod(), drv())], Calls(ret=None), dry_run=False)["failed"], 1)
        rep = B.resync_backend([("P-1", "Seron", prod(), drv())], Calls(exc=RuntimeError("boom")), dry_run=False)
        self.assertEqual(rep["failed"], 1)

    def test_legacy_object_is_refused(self):
        with self.assertRaises(TypeError):
            B.resync_backend([("P-1", "Seron", {"product_name": "LEGACY OCR NAME"}, drv())], Calls(), dry_run=False)


if __name__ == "__main__":
    unittest.main()
