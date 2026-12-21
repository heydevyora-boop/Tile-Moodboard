"""Drive upload result -> unified record hand-off. Fake Sheets service only; no network, no real Drive call."""
import hashlib
import os
import pathlib
import re
import tempfile
import unittest

from app import unified_drive_handoff as H
from tests.unified.fakes_google import FakeGoogleService, forget_new_google_modules, prod


URL = "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUv/view?usp=drivesdk"


class FileIds(unittest.TestCase):
    def test_parse_view_link_and_open_link(self):
        self.assertEqual(H.file_id_from_url(URL), "1AbCdEfGhIjKlMnOpQrStUv")
        self.assertEqual(H.file_id_from_url("https://drive.google.com/open?id=1AbCdEfGhIjKlMnOpQrStUv"),
                         "1AbCdEfGhIjKlMnOpQrStUv")

    def test_garbage_is_blank_not_guessed(self):
        for u in (None, "", "https://example.com/x", "not a url"):
            self.assertEqual(H.file_id_from_url(u), "")


class Collector(unittest.TestCase):
    """``record`` has the signature of the future persist_tile callback: (product_id, image, uploaded)."""

    def make(self, content=b"img-1", name="cat_p001_i01.png"):
        d = tempfile.mkdtemp()
        path = os.path.join(d, name)
        with open(path, "wb") as fh:
            fh.write(content)
        image = {"path": path, "filename": name, "page": 1, "image_index": 1}
        uploaded = {"id": "1AbCdEfGhIjKlMnOpQrStUv", "webViewLink": URL}   # exactly what upload_file() returns
        return image, uploaded

    def test_records_id_url_filename_and_local_hash(self):
        c = H.DriveResultCollector()
        image, uploaded = self.make()
        c.record("SERON-CARV-0001", image, uploaded)
        r = c.get("SERON-CARV-0001")
        self.assertEqual((r.status, r.url, r.file_id), (H.LINKED_FROM_COLLECTOR, URL, "1AbCdEfGhIjKlMnOpQrStUv"))
        self.assertEqual(r.local_sha256, hashlib.sha256(b"img-1").hexdigest())

    def test_upload_without_url_is_not_linked(self):
        c = H.DriveResultCollector()
        image, _ = self.make()
        c.record("P-1", image, {"id": "x"})
        self.assertFalse(c.get("P-1").linked)

    def test_resolve_links_only_the_matching_record(self):
        c = H.DriveResultCollector()
        image, uploaded = self.make()
        c.record("P-1", image, uploaded)
        p = prod(uid="cat:p001:i01", content=b"img-1", image_file="cat_p001_i01.png")
        r = H.resolve_drive_result(p, "P-1", c)
        self.assertTrue(r.linked)
        self.assertEqual(r.url, URL)

    def test_never_links_a_url_that_belongs_to_another_image(self):
        c = H.DriveResultCollector()
        image, uploaded = self.make()
        c.record("P-1", image, uploaded)
        cases = {
            "other product id": (prod(), "P-2", H.NOT_FOUND),
            "no product id": (prod(), None, H.NO_PRODUCT_ID),
            "other filename": (prod(image_file="different.png"), "P-1", H.FILENAME_MISMATCH),
            "other page": (prod(image_file="cat_p001_i01.png", original_page=2), "P-1", H.POSITION_MISMATCH),
            "other index": (prod(image_file="cat_p001_i01.png", image_index=9), "P-1", H.POSITION_MISMATCH),
            "other bytes": (prod(image_file="cat_p001_i01.png", content=b"swapped"), "P-1", H.HASH_MISMATCH),
        }
        for label, (p, pid, want) in cases.items():
            r = H.resolve_drive_result(p, pid, c)
            self.assertEqual(r.status, want, label)
            self.assertFalse(r.linked, label)
            self.assertEqual(r.url, "", label)


class ReadBackFromLegacyMaster(unittest.TestCase):
    """Option A: the legacy MASTER row ALREADY carries the Drive URL, filename, page and index."""

    HEADER = ["Product ID", "Brand ID", "Brand", "Catalog ID", "Catalog", "PDF Name", "Product Name", "SKU / Product Code",
              "Page", "Image Index", "Drive URL", "Image Filename"]

    def test_index_and_resolve_from_header_named_columns(self):
        rows = [["P-1", "b", "Seron", "c", "Cat", "c.pdf", "", "", "1", "1", URL, "cat_p001_i01.png"],
                ["P-2", "b", "Seron", "c", "Cat", "c.pdf", "", "", "2", "1", "", "cat_p002_i01.png"]]
        idx = H.index_master_rows(self.HEADER, rows)
        self.assertEqual(idx["P-1"].status, H.LINKED_FROM_MASTER)
        self.assertEqual(idx["P-2"].status, H.NO_URL)
        p = prod(uid="cat:p001:i01", image_file="cat_p001_i01.png")
        self.assertTrue(H.resolve_drive_result(p, "P-1", idx).linked)
        p2 = prod(uid="cat:p002:i01", image_file="cat_p002_i01.png", original_page=2)
        self.assertFalse(H.resolve_drive_result(p2, "P-2", idx).linked)

    def test_missing_required_columns_is_an_error_not_a_guess(self):
        with self.assertRaises(ValueError):
            H.index_master_rows(["Product ID", "Page"], [["P-1", "1"]])

    def test_only_image_side_columns_are_read(self):
        """Even a legacy row full of product text yields nothing but drive/image data."""
        rows = [["P-1", "b", "LEGACY BRAND", "c", "Cat", "c.pdf", "LEGACY NAME", "LEGACY-SKU", "1", "1", URL,
                 "cat_p001_i01.png"]]
        res = H.index_master_rows(self.HEADER, rows)["P-1"]
        blob = repr(res)
        for legacy in ("LEGACY NAME", "LEGACY BRAND", "LEGACY-SKU"):
            self.assertNotIn(legacy, blob)

    def test_real_append_product_writes_a_row_the_handoff_can_use(self):
        """Verifies the CURRENT legacy write (not an assumption): run the real append_product against a fake service."""
        forget_new_google_modules(self)
        try:
            import app.google_services as GS      # the REAL legacy module (needs the Google libs)
        except Exception:                         # noqa: BLE001
            self.skipTest("legacy google_services (Google libs) not installed in this venv")
        header = GS.MASTER_SHEETS["MASTER"]
        svc = FakeGoogleService({"MASTER": [list(header)]})
        GS.append_product(svc, "SHEET", product_id="P-1", brand_id="b", brand="Seron", catalog_id="c", catalog="Cat",
                          pdf_name="c.pdf", product_name="", sku="", page=1, image_index=1, drive_url=URL,
                          image_filename="cat_p001_i01.png")
        legacy_rows = svc.tabs["MASTER"][1:]
        self.assertEqual(len(legacy_rows), 1)
        idx = H.index_master_rows(header, legacy_rows)
        p = prod(uid="cat:p001:i01", image_file="cat_p001_i01.png")
        self.assertTrue(H.resolve_drive_result(p, "P-1", idx).linked)
        # and the legacy row itself carries NO product text -- it can never be a text source
        row = dict(zip(header, legacy_rows[0]))
        self.assertEqual((row["Product Name"], row["SKU / Product Code"]), ("", ""))


class PersistTileCurrentState(unittest.TestCase):
    """Documents what persist_tile does TODAY so nobody assumes a hand-off that does not exist."""

    SRC = pathlib.Path("main_step6_complete.py").read_text(encoding="utf-8")

    def block(self):
        start = self.SRC.index("def persist_tile(image):")
        return self.SRC[start:start + 14000]

    def test_upload_result_goes_only_to_the_optional_listener_after_a_successful_upload(self):
        b = self.block()
        self.assertIn("uploaded = upload_file(", b)
        up = b.index("uploaded = upload_file(")
        ok = b.index("drive_uploaded_count += 1")
        call = b.index("DRIVE_UPLOAD_LISTENER(product_id, image, uploaded)")
        self.assertTrue(up < ok < call, "listener must run after the upload succeeded")
        guard = b[b.index("if DRIVE_UPLOAD_LISTENER is not None:"):call + 200]
        self.assertIn("try:", guard)
        self.assertIn("except Exception", guard)               # a listener can never fail an upload
        self.assertEqual(self.SRC.count("DRIVE_UPLOAD_LISTENER = None"), 1)   # default: no behaviour change
        self.assertNotIn("unified", b.lower().replace("unified_", "").replace("the unified", ""))

    def test_legacy_master_row_is_written_with_empty_product_text(self):
        b = self.block()
        call = b[b.index("append_product("):]
        call = call[:call.index(")\n")]
        self.assertRegex(call, r'product_name=""')
        self.assertRegex(call, r'sku=""')
        self.assertIn("drive_url=drive_url", call)
        self.assertIn("image_filename=image[\"filename\"]", call)


if __name__ == "__main__":
    unittest.main()
