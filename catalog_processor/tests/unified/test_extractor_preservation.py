"""The existing image extractor / pipeline is preserved, and the 3 additive edits to persist_tile behave as designed.

* Static: every top-level function of main_step6_complete.py is byte-for-byte (AST) identical to the pre-integration
  base commit except process_pdf, and process_pdf differs ONLY by the three documented hunks.
* Behavioural (real process_pdf, same harness as test_single_pdf_tile_only.py; skipped where cv2/google libs are absent):
  the listener sees each successful upload, can never fail an upload, and the backend sync never receives legacy text."""
import ast
import pathlib
import shutil
import subprocess
import sys
import unittest

BASE = "176e9d9b"                       # feature HEAD immediately before the final integration (Step-19 bbox plumbing included)
CP = pathlib.Path(__file__).resolve().parents[2]            # .../catalog_processor
REPO = CP.parent
TARGET = "catalog_processor/main_step6_complete.py"


def base_source():
    if not shutil.which("git"):
        return None
    out = subprocess.run(["git", "show", f"{BASE}:{TARGET}"], capture_output=True, text=True, cwd=REPO)
    return out.stdout if out.returncode == 0 else None


# the exact additive hunks (new text -> original text)
HUNK_LISTENER_DEF = '''# Optional listener for the unified-metadata hook (app/unified_usb_hook.py). When set it is called, best effort, with
# (product_id, image, uploaded) right after a tile's Drive upload SUCCEEDED -- ``uploaded`` is the uploader's own response
# (id, webViewLink). None (the default) = no behaviour change at all. It can never fail an upload (see persist_tile).
DRIVE_UPLOAD_LISTENER = None

'''
HUNK_LISTENER_CALL = '''        if DRIVE_UPLOAD_LISTENER is not None:
            try:
                DRIVE_UPLOAD_LISTENER(product_id, image, uploaded)
            except Exception as listener_exc:  # noqa: BLE001 -- a listener must never fail an upload
                print(f"[DRIVE UPLOAD] listener error ignored: {listener_exc}")

'''
HUNK_SYNC_NEW = '''            # CATALOGUE TEXT COMES ONLY FROM THE UNIFIED METADATA ENGINE. The extractor's own text guesses
            # (image["product_name"], image["size"] from its image classifier) and the catalogue file name used as
            # a "collection" are NOT catalogue metadata and are never sent. The engine's approved text is synced
            # afterwards by app/unified_backend_resync.py (same function, same productCode).
            product_name="",
            image_url=drive_url,
            size="",
            collection="",
            image_type=image.get("image_type", ""),'''
HUNK_SYNC_OLD = '''            product_name=image.get("product_name", ""),
            image_url=drive_url,
            size=image.get("size", ""),
            collection=catalog,
            image_type=image.get("image_type", ""),'''


# fourth documented hunk (reproducible Windows defect: "NAME .pdf" -> directory name with a trailing space -> WinError 3)
HUNK_STRIP_NEW = '''        # .strip(): "NAME .pdf" has a stem with a trailing space, and Windows
        # cannot create a directory whose name ends in a space (WinError 3).
        catalog_dir = (
            OUTPUT_DIR
            / pdf.stem.strip()
        )'''
HUNK_STRIP_OLD = '''        catalog_dir = (
            OUTPUT_DIR
            / pdf.stem
        )'''

# fifth documented hunk: `python main_step6_complete.py --pipeline` goes through the shared unified orchestration
HUNK_PIPELINE_NEW = '''        # Same shared unified orchestration as usb_agent.py / run_folder.py. Typed by hand, this command is LIVE unless the
        # .env (or --dry-run) says otherwise: images -> Drive, text -> UNIFIED_PRODUCT_MASTER.
        from app.unified_live_defaults import apply_live_defaults
        apply_live_defaults(env_file=str(env_path), argv=sys.argv)
        from app.unified_usb_hook import process_drive_with_unified
        process_drive_with_unified(
            drive,
            legacy=process_drive,
            listener_module=sys.modules[__name__],
            legacy_module=sys.modules[__name__],
        )
'''
HUNK_PIPELINE_OLD = '''        process_drive(drive)
'''
# console encoding only (same effect as `python -X utf8`); module-level, so no function is touched
HUNK_UTF8_NEW = '''# Windows pipes/redirects default stdout to cp1252, which cannot print the checkmark below (UnicodeEncodeError). Same effect as
# `python -X utf8`; inlined (not imported) so it runs before anything else prints. Output text is unchanged.
for _console_stream in (sys.stdout, sys.stderr):
    try:
        _console_stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

'''


class StaticPreservation(unittest.TestCase):
    def setUp(self):
        self.base = base_source()
        if self.base is None:
            self.skipTest("pre-integration base commit not available in this checkout")
        self.cur = (CP / "main_step6_complete.py").read_text(encoding="utf-8")

    def test_every_top_level_function_except_process_pdf_is_unchanged(self):
        cur = {n.name: ast.dump(n) for n in ast.parse(self.cur).body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        old = {n.name: ast.dump(n) for n in ast.parse(self.base).body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        self.assertEqual(set(cur), set(old), "functions were added or removed")
        changed = sorted(k for k in cur if cur[k] != old[k])
        self.assertLessEqual(set(changed), {"process_pdf", "process_drive"},
                             f"unexpected changes in {changed}")
        for protected in ("extract_images_from_pdf", "validate_and_correct_tile_image", "make_product_id",
                          "find_pdfs", "get_brand_from_pdf", "get_catalog_from_pdf"):
            if protected in old:
                self.assertEqual(cur[protected], old[protected], f"{protected} changed")

    def test_reverting_the_three_documented_hunks_gives_the_base_file_exactly(self):
        reverted = self.cur.replace(HUNK_LISTENER_DEF, "", 1).replace(HUNK_LISTENER_CALL, "", 1)
        reverted = reverted.replace(HUNK_SYNC_NEW, HUNK_SYNC_OLD, 1).replace(HUNK_STRIP_NEW, HUNK_STRIP_OLD, 1)\
            .replace(HUNK_PIPELINE_NEW, HUNK_PIPELINE_OLD, 1).replace(HUNK_UTF8_NEW, "", 1)
        self.assertEqual(reverted, self.base, "main_step6_complete.py differs from the base beyond the 6 documented hunks")

    def test_listener_is_defined_once_with_default_none_and_used_once(self):
        self.assertEqual(self.cur.count("DRIVE_UPLOAD_LISTENER = None"), 1)
        self.assertEqual(self.cur.count("DRIVE_UPLOAD_LISTENER(product_id, image, uploaded)"), 1)
        self.assertEqual(self.cur.count("DRIVE_UPLOAD_LISTENER"), 3)

    def test_image_functions_do_not_know_the_listener(self):
        tree = ast.parse(self.cur)
        for n in tree.body:
            if isinstance(n, ast.FunctionDef) and n.name not in ("process_pdf",):
                self.assertNotIn("DRIVE_UPLOAD_LISTENER", ast.dump(n), n.name)


_MODULES_BEFORE = set(sys.modules)
try:
    sys.path.insert(0, str(CP))
    import test_single_pdf_tile_only as T          # the legacy harness: real process_pdf with stubbed boundaries
    import main_step6_complete as pipeline
    HAVE_PIPELINE = True
except Exception:                                   # noqa: BLE001 -- cv2 / Google libs not installed in this venv
    HAVE_PIPELINE = False


def tearDownModule():
    # Importing the legacy pipeline loads cv2 / Google libraries; drop what THIS module added so other tests that
    # assert 'no Google module was loaded' are not polluted when the whole suite runs in one process.
    for name in list(sys.modules):
        if name not in _MODULES_BEFORE and (name.split(".")[0] in {"google", "googleapiclient", "google_auth_oauthlib",
                "tenacity", "main_step6_complete", "test_single_pdf_tile_only"} or name.startswith("app.google_services")
                or name.startswith("app.backend_sync") or name.startswith("app.gemini_service")):
            sys.modules.pop(name, None)


@unittest.skipUnless(HAVE_PIPELINE, "main_step6_complete (cv2 + Google libs) is not importable in this venv")
class PersistTileBehaviour(unittest.TestCase):
    NAMES = ("upload_file", "already_processed", "mark_processed", "append_product", "get_or_create_folder",
             "append_brand", "append_catalog", "sync_master_product_to_backend", "load_semantic_tile_validator",
             "load_tile_region_miner", "load_tile_purity_verifier", "DRIVE_UPLOAD_LISTENER")

    def setUp(self):
        import app.gemini_service as g
        missing = object()
        saved = {n: getattr(pipeline, n, missing) for n in self.NAMES}
        saved_gen = g._generate_content_safe

        def restore():
            for k, v in saved.items():
                if v is missing:
                    pipeline.__dict__.pop(k, None)
                else:
                    setattr(pipeline, k, v)
        self.addCleanup(restore)
        self.addCleanup(lambda: setattr(g, "_generate_content_safe", saved_gen))
        if T.OUT.exists():
            shutil.rmtree(T.OUT)
        T.OUT.mkdir(parents=True, exist_ok=True)
        self.pdf = T.OUT / "range_collection.pdf"
        T.build_pdf(self.pdf)

    def run_pdf(self, listener=None, label="unit"):
        h = T.Harness()
        calls = []

        def upload(_svc, path, folder_id):
            r = h.upload_file(_svc, path, folder_id)
            fid = f"FILEID{len(h.uploads):010d}"
            return {"id": fid, "webViewLink": f"https://drive.google.com/file/d/{fid}/view"}
        T.install(h)
        pipeline.upload_file = upload
        pipeline.sync_master_product_to_backend = lambda **k: calls.append(k) or {"ok": True}
        pipeline.DRIVE_UPLOAD_LISTENER = listener
        self.process(label)
        return h, calls

    def process(self, label):
        """Same call T.run makes, but WITHOUT re-installing the harness stubs over ours."""
        directory = T.OUT / label
        if directory.exists():
            shutil.rmtree(directory)
        return pipeline.process_pdf(self.pdf, directory, "drive", "sheets")

    def test_default_no_listener_behaves_as_before(self):
        h, calls = self.run_pdf(None)
        self.assertEqual(len(h.uploads), T.EXPECTED_TILES)
        self.assertEqual(len(calls), T.EXPECTED_TILES)

    def test_listener_receives_each_successful_upload_with_its_own_response(self):
        seen = []
        h, calls = self.run_pdf(lambda pid, image, up: seen.append((pid, image["filename"], up)))
        self.assertEqual(len(seen), len(h.uploads))
        pids = [s[0] for s in seen]
        self.assertEqual(len(set(pids)), len(pids))                                 # one distinct Product ID per tile
        for pid, filename, up in seen:
            self.assertTrue(up["webViewLink"].startswith("https://drive.google.com/file/d/"))
            self.assertIn(filename, [name for name, _ in h.uploads])

    def test_listener_image_dict_keeps_page_index_and_path(self):
        seen = []
        self.run_pdf(lambda pid, image, up: seen.append(image))
        for image in seen:
            for k in ("path", "filename", "page", "image_index"):
                self.assertIn(k, image)
            self.assertGreaterEqual(int(image["page"]), 1)

    def test_a_failing_listener_never_fails_the_upload_or_the_row(self):
        def boom(*a):
            raise RuntimeError("listener bug")
        h, calls = self.run_pdf(boom)
        self.assertEqual(len(h.uploads), T.EXPECTED_TILES)
        self.assertEqual(len(h.master_rows), T.EXPECTED_TILES)
        self.assertEqual(len(calls), T.EXPECTED_TILES)

    def test_backend_sync_never_receives_legacy_catalogue_text(self):
        from unittest import mock

        class LegacyGuess(T.Analysis):                     # the extractor's classifier DOES produce a product name
            def __init__(self):
                super().__init__()
                self.product_name = "LEGACY OCR NAME"
        seen_images = []
        with mock.patch.object(T, "Analysis", LegacyGuess):
            h, calls = self.run_pdf(lambda pid, image, up: seen_images.append(dict(image)))
        self.assertTrue(calls)
        self.assertTrue(any(i.get("product_name") == "LEGACY OCR NAME" for i in seen_images),
                        "precondition: the legacy extractor really carried a guessed name")
        for k in calls:
            self.assertEqual(k["product_name"], "")
            self.assertEqual(k["size"], "")
            self.assertEqual(k["collection"], "")
            self.assertTrue(k["product_code"])                                       # productCode = legacy Product ID
            self.assertIn("image_type", k)
        self.assertNotIn("LEGACY OCR NAME", repr(calls))

    def test_master_row_is_written_with_blank_product_text(self):
        captured = []
        h = T.Harness()
        T.install(h)
        pipeline.append_product = lambda **k: captured.append(k) or True
        pipeline.sync_master_product_to_backend = lambda **k: {"ok": True}
        self.process("master")
        self.assertTrue(captured)
        for k in captured:
            self.assertEqual((k["product_name"], k["sku"]), ("", ""))


if __name__ == "__main__":
    unittest.main()
