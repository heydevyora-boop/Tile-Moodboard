"""Single source of truth: the existing extractor owns IMAGES, the Unified Metadata Engine owns ALL product text.

No network, no Google libraries, no Gemini. Every test goes through the real join -> SKU -> hand-off -> writer chain
with fakes at the Google boundary only."""
import ast
import inspect
import pathlib
import shutil
import subprocess
import unittest

from app import unified_drive_handoff as H
from app import unified_product_master as M
from app import unified_sheets_writer as W
from app.unified_join import ExtractedImage, join
from app.unified_sku_wiring import apply_skus_to_products
from tests.unified.fakes_google import FakeGoogleService, prod

URL = "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUv/view?usp=drivesdk"
HEADER = ["Product ID", "Brand ID", "Brand", "Catalog ID", "Catalog", "PDF Name", "Product Name",
          "SKU / Product Code", "Page", "Image Index", "Drive URL", "Image Filename", "Finish Extracted", "Dimensions"]
LEGACY_TEXT = ["LEGACY OCR NAME", "LEGACY-SKU-123", "LEGACY MATT", "999x999"]


def image(page, idx, sha, bbox, file):
    return ExtractedImage(original_page=page, image_index=idx, file=file, sha256=sha, width=100, height=100,
                          xref=idx, bboxes=[bbox])


def name(rid, page, bbox, nm, status="verified", **kw):
    d = dict(record_id=rid, page=page, bbox=bbox, product_name=nm, size="800x1600mm", status=status,
             record_type="tile", flags=[], candidate_names=[], series_name=None, brand="Seron", thickness=None,
             finish="Matt", colour_variant=None, method="Text", confidence=0.98)
    d.update(kw)
    return d


def legacy_master(images, with_text=True):
    """What the legacy extractor leaves in MASTER: image data + (garbled) text it should never be trusted for."""
    rows = []
    for n, im in enumerate(images, 1):
        rows.append([f"P-{n}", "b", "LEGACY BRAND", "c", "Cat", "c.pdf", LEGACY_TEXT[0] if with_text else "",
                     LEGACY_TEXT[1] if with_text else "", str(im.original_page), str(im.image_index),
                     f"https://drive.google.com/file/d/FILEID{n:010d}/view", im.file,
                     LEGACY_TEXT[2] if with_text else "", LEGACY_TEXT[3] if with_text else ""])
    return rows


def run_chain(images, names, svc=None):
    """join -> SKU -> hand-off from the legacy MASTER read-back -> writer. Returns (svc, report, products)."""
    products, _ = join(images, names, catalog_id="cat", pdf_name="c.pdf", catalogue_name="Cat",
                       catalogue_source="caller")
    apply_skus_to_products(products)
    master = legacy_master(images)
    idx = H.index_master_rows(HEADER, master)
    pids = {p.unified_id: f"P-{i}" for i, p in enumerate(products, 1)}
    drv = {p.unified_id: H.resolve_drive_result(p, pids[p.unified_id], idx) for p in products}
    svc = svc or FakeGoogleService({"MASTER": [HEADER] + master, M.UPM_TAB_NAME: []})
    writer = W.UnifiedSheetsWriter(W.SheetsApiClient(svc, "TEST"), dry_run=False, spreadsheet_id="TEST",
                                   production_ids=["PROD"], delay=0)
    rep = writer.upsert(products, product_ids=pids, drive_results=drv, extracted_at="t")
    return svc, rep, products


def rows_by_uid(svc):
    """Rows keyed by Product ID (the only identifier stored). Fixture Product IDs are P-<n> in input order; the helper also
    exposes ``cat:pNNN:i01`` aliases (the engine's in-memory join key, never stored) so the assertions stay readable."""
    out = {}
    for r in svc.tabs[M.UPM_TAB_NAME][1:]:
        d = dict(zip(M.UPM_COLUMNS, r))
        out[d["Product ID"]] = d
        out[f"cat:p{int(d['Catalogue Page']):03d}:i01"] = d
    return out


class LegacyTextCannotReachTheSheet(unittest.TestCase):
    def setUp(self):
        self.images = [image(8, 1, "a" * 64, (0, 0, 100, 100), "f_8_1.png"),
                       image(9, 1, "b" * 64, (0, 0, 100, 100), "f_9_1.png")]
        self.names = [name("r1", 8, (0, 0, 100, 100), "Craft Dior Thunder"),
                      name("r2", 9, (0, 0, 100, 100), "Craft Iris Grey")]

    def test_engine_values_win_over_legacy_values(self):
        svc, rep, _ = run_chain(self.images, self.names)
        self.assertEqual(rep["rejected"], [])
        rows = rows_by_uid(svc)
        self.assertEqual(rows["cat:p008:i01"]["Product Name"], "Craft Dior Thunder")
        self.assertEqual(rows["cat:p009:i01"]["Product Name"], "Craft Iris Grey")
        blob = repr(svc.tabs[M.UPM_TAB_NAME])
        for legacy in LEGACY_TEXT + ["LEGACY BRAND"]:
            self.assertNotIn(legacy, blob, f"legacy text {legacy!r} leaked into the new tab")
        self.assertEqual(rows["cat:p008:i01"]["Brand"], "Seron")
        self.assertEqual(rows["cat:p008:i01"]["Finish"], "Matt")
        self.assertEqual(rows["cat:p008:i01"]["Size"], "800x1600mm")

    def test_missing_engine_metadata_stays_blank_no_legacy_fallback(self):
        svc, rep, _ = run_chain(self.images, [name("r1", 8, (0, 0, 100, 100), "Craft Dior Thunder")])
        rows = rows_by_uid(svc)
        # the image whose name could not be matched is NOT written as a nameless row, and no legacy text fills the gap
        self.assertNotIn("cat:p009:i01", rows)
        self.assertEqual(len(rows) // 2, 1)
        self.assertNotIn("LEGACY", repr(svc.tabs[M.UPM_TAB_NAME]))
        self.assertTrue(any(x["page"] == 9 for x in rep["rejected"]))

    def test_a_name_read_is_written_and_one_never_read_is_still_held_back(self):
        names = [name("r1", 8, (0, 0, 100, 100), "Craft Dior Thunder", status="needs_review"),
                 name("r2", 9, (0, 0, 100, 100), None, status="needs_review", candidate_names=["Craft Iris Gre?"])]
        svc, rep, products = run_chain(self.images, names)
        # page 8: the name was READ off the catalogue, so it reaches the sheet, marked for a person to confirm.
        # page 9: nothing was read -- the candidate is NOT promoted, no legacy text fills the gap, and the row is
        # held back with its reason reported.
        self.assertEqual([p.product_name for p in products], ["Craft Dior Thunder", None])
        self.assertEqual(rep["inserted"], 1)
        self.assertEqual([x["page"] for x in rep["rejected"]], [9])
        self.assertTrue(all("Product Name" in " ".join(x["reasons"]) for x in rep["rejected"]))
        rows = rows_by_uid(svc)
        self.assertEqual(rows["cat:p008:i01"]["Product Name"], "Craft Dior Thunder")
        self.assertEqual(rows["cat:p008:i01"]["Verification Status"], "needs_review")
        self.assertNotIn("cat:p009:i01", rows)
        self.assertNotIn("Craft Iris Gre?", repr(svc.tabs[M.UPM_TAB_NAME]))
        self.assertNotIn("LEGACY", repr(svc.tabs[M.UPM_TAB_NAME]))

    def test_printed_spelling_is_preserved_exactly(self):
        odd = "Craft  Bottochino  (Natural)"
        svc, _, _ = run_chain(self.images[:1], [name("r1", 8, (0, 0, 100, 100), odd)])
        self.assertEqual(rows_by_uid(svc)["cat:p008:i01"]["Product Name"], odd)

    def test_only_engine_records_reach_the_writer(self):
        _, w = FakeGoogleService({M.UPM_TAB_NAME: []}), W.UnifiedSheetsWriter()
        legacy_dict = {"unified_id": "x:p001:i01", "product_name": "LEGACY OCR NAME"}

        class LegacyObj:
            unified_id, product_name = "y:p001:i01", "LEGACY OCR NAME"
        rep = w.upsert([legacy_dict, LegacyObj(), prod(uid="ok:p001:i01")], product_ids={"ok:p001:i01": "P-OK"},
                       drive_results={})
        self.assertEqual(rep["inserted"], 1)
        self.assertEqual(len(rep["rejected"]), 2)
        for r in rep["rejected"]:
            self.assertIn("not engine metadata", r["reasons"][0])

    def test_record_with_non_engine_method_is_refused(self):
        w = W.UnifiedSheetsWriter()
        rep = w.upsert([prod(method="LegacyOCR")])
        self.assertEqual(rep["inserted"], 0)
        self.assertIn("not a Unified Metadata Engine method", rep["rejected"][0]["reasons"][0])

    def test_invalid_records_are_rejected_before_the_client(self):
        svc = FakeGoogleService({M.UPM_TAB_NAME: []})
        writer = W.UnifiedSheetsWriter(W.SheetsApiClient(svc, "TEST"), dry_run=False, spreadsheet_id="TEST",
                                       production_ids=["PROD"], delay=0)
        bad = prod(uid="bad:p001:i01", sku="SE-DIO-CR-800X1600-MAT", finish=None)     # SKU without its finish input
        rep = writer.upsert([bad])
        self.assertEqual(rep["inserted"], 0)
        self.assertTrue(any("mandatory SKU input" in x for x in rep["rejected"][0]["reasons"]))
        self.assertEqual(svc.tabs[M.UPM_TAB_NAME], [])

    def test_builder_has_no_parameter_that_could_carry_legacy_text(self):
        params = set(inspect.signature(M.build_row).parameters)
        self.assertEqual(params, {"product", "product_id", "drive", "extracted_at"})
        params = set(inspect.signature(W.UnifiedSheetsWriter.upsert).parameters)
        self.assertEqual(params, {"self", "products", "product_ids", "drive_results", "extracted_at"})

    def test_legacy_master_row_text_never_enters_via_the_drive_result(self):
        idx = H.index_master_rows(HEADER, legacy_master(self.images))
        for r in idx.values():
            self.assertFalse(any(t in repr(r) for t in LEGACY_TEXT))


class ImagesStillMatchMetadata(unittest.TestCase):
    def test_each_image_carries_its_own_name_url_hash_and_ids(self):
        images = [image(p, 1, f"{p:064x}", (0, 0, 100, 100), f"f_{p}_1.png") for p in (3, 4, 5)]
        names = [name(f"r{p}", p, (0, 0, 100, 100), f"Tile Number {p}") for p in (3, 4, 5)]
        svc, rep, products = run_chain(images, names)
        self.assertEqual((rep["inserted"], rep["errors"], rep["rejected"]), (3, [], []))
        rows = rows_by_uid(svc)
        for n, p in enumerate(products, 1):
            r = rows[f"P-{n}"]
            self.assertEqual(r["Product Name"], f"Tile Number {p.original_page}")
            self.assertEqual(r["Image SHA256"], f"{p.original_page:064x}")
            self.assertEqual(r["Image File"], f"f_{p.original_page}_1.png")
            self.assertTrue(r["Drive Link"].startswith("https://drive.google.com/file/d/FILEID"))
            self.assertEqual(r["Drive File ID"], f"FILEID{n:010d}")
            self.assertEqual(r["Product ID"], f"P-{n}")
            self.assertEqual(r["Verification Status"], "verified")

    def test_three_ids_remain_distinct_columns(self):
        images = [image(3, 1, "c" * 64, (0, 0, 100, 100), "f.png")]
        svc, _, _ = run_chain(images, [name("r", 3, (0, 0, 100, 100), "Craft Dior Thunder", collection="Carving")])
        r = list(rows_by_uid(svc).values())[0]
        self.assertNotIn("Unified ID", r)                       # there is no stored Unified ID
        self.assertEqual(r["Product ID"], "P-1")
        self.assertNotEqual(r["Product Code / SKU"], r["Product ID"])


PROTECTED_FILES = ["app/image_extractor.py", "app/gemini_service.py", "app/google_services.py", "app/drive_folders.py",
                   "app/backend_sync.py", "app/database.py", "usb_agent.py"]
# app/catalog_pipeline.py is changed on purpose (output-boundary guard) and verified function-by-function in
# test_pathA_text_guard.py. main_step6_complete.py is changed on purpose (3 additive hunks) and is verified hunk-by-hunk in
# test_extractor_preservation.py
NEW_MODULES = ["app/unified_product_master.py", "app/unified_sheets_writer.py", "app/unified_drive_handoff.py"]
FORBIDDEN_IMPORTS = ("main_step6_complete", "app.gemini_service", "app.image_extractor", "app.catalog_pipeline",
                     "app.backend_sync", "app.drive_folders", "app.product_name_ocr", "app.product_name_gemini_fallback",
                     "app.google_services", "googleapiclient", "google", "pytesseract", "cv2")


class ImageExtractionUnchanged(unittest.TestCase):
    def test_new_modules_import_nothing_from_the_extractor_gemini_or_google_at_module_level(self):
        for mod in NEW_MODULES:
            tree = ast.parse(pathlib.Path(mod).read_text(encoding="utf-8"))
            for node in tree.body:                                    # top level only: lazy imports are asserted below
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                for n in names:
                    self.assertFalse(n in FORBIDDEN_IMPORTS or n.startswith(tuple(f + "." for f in FORBIDDEN_IMPORTS)),
                                     f"{mod} imports {n} at module level")

    def test_only_google_services_is_imported_lazily_and_only_for_reuse(self):
        lazy = []
        for mod in NEW_MODULES:
            for node in ast.walk(ast.parse(pathlib.Path(mod).read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom) and node.module in FORBIDDEN_IMPORTS:
                    lazy.append((mod, node.module))
        self.assertEqual(set(lazy), {("app/unified_sheets_writer.py", "app.google_services")})

    @unittest.skipUnless(shutil.which("git"), "git not available")
    def test_protected_extraction_and_google_files_are_unmodified_in_the_working_tree(self):
        out = subprocess.run(["git", "diff", "--stat", "HEAD", "--"] + PROTECTED_FILES, capture_output=True, text=True)
        if out.returncode != 0:
            self.skipTest("not a git checkout")
        self.assertEqual(out.stdout.strip(), "", f"protected files modified:\n{out.stdout}")

    def test_existing_tabs_registry_is_not_extended(self):
        src = pathlib.Path("app/google_services.py").read_text(encoding="utf-8")
        self.assertNotIn(M.UPM_TAB_NAME, src)       # the legacy tab registry (MASTER_SHEETS) must not create the new tab


if __name__ == "__main__":
    unittest.main()
