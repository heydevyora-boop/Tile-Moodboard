"""One behaviour contract, proven for EVERY catalogue command.

Routes under test (all through the one shared flow, app/unified_orchestrator.run_unified_flow):
  usb          app.unified_usb_hook.process_drive_with_unified      (usb_agent.py, run_folder.py, `python -c` hook)
  usb-pipeline the exact call `python main_step6_complete.py --pipeline` makes (legacy_module=<the running module>)
  run_catalog  app/run_catalog.py main()                            -> process_catalog_with_unified
  run_all      app/run_all_catalogs.py process_single_catalog()     -> process_catalog_with_unified
               (app/run_production.py runs run_all_catalogs as a subprocess, so it is covered by this route)

For every route: 1 UME is invoked, 2 the legacy pipeline's guessed text is blocked, 3 metadata + SKU rules apply,
4 unified rows are generated (55 columns), 5 publishing targets UNIFIED_PRODUCT_MASTER of the existing spreadsheet,
6 legacy sheets receive no new catalogue text, 7 dry-run performs zero external writes, 8 unsupported catalogues are safe.
Fakes at every Google/backend boundary; no network, no credentials."""
import contextlib
import io
import json
import os
import pathlib
import re
import tempfile
import types
import unittest
from unittest import mock

from app import unified_dry_run as DR
from app import unified_orchestrator as ORCH
from app import unified_product_master as M
from app import unified_usb_hook as H
from app.unified_text_guard import strip_catalogue_text
from tests.unified.fakes_google import FakeGoogleService, legacy_master_header
from tests.unified.test_publish_flow import LIVE, SHEET, Backend, LiveEnv, NoNet, new_service, upm
from tests.unified.test_publishing_routing import DryRunEnv, FakeLegacyModule
from tests.unified.test_usb_hook import CASE, PDF, Env, name_rec

GUESS = ("GUESSED-NAME", "GUESS-CODE-123", "999x999")        # what the legacy pipelines' own Gemini guesses look like
OTHER_PDF = "Other_Brand_2031.pdf"
DRY = dict(CASE)                                             # UNIFIED_METADATA_DRY_RUN unset => true dry-run (default)


def quiet(fn, *a, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            return fn(*a, **kw), buf.getvalue()
        except BaseException as exc:  # noqa: BLE001
            return exc, buf.getvalue()


# ----------------------------------------------------------------------------- fake command-line pipeline
class FakeCli(types.SimpleNamespace):
    """Stands in for app.catalog_pipeline: same boundary names, resolved at call time; each 'real' boundary records itself."""

    def __init__(self, root, pdf_stem, n=3):
        super().__init__(external=[], sheet_rows=[], root=root, stem=pdf_stem, n=n, registries=[])

        def real(name, ret=None):
            return lambda *a, **k: (self.external.append(name), ret)[1]
        self.get_drive_service = real("get_drive_service", object())
        self.get_sheets_service = real("get_sheets_service", object())
        self._get_cached_drive_service = real("_get_cached_drive_service", object())
        self._get_cached_sheets_service = real("_get_cached_sheets_service", object())
        self.ensure_drive_catalog_structure = lambda *a, **k: (self.external.append("ensure_drive_catalog_structure"), {
            k_: "FOLDER" for k_ in ("brand_folder_id", "catalog_folder_id", "approved_folder_id", "review_folder_id",
                                    "rejected_folder_id", "source_folder_id")})[1]
        self._remove_empty_legacy_drive_status_folders = real("_remove_empty_legacy_drive_status_folders")
        self._find_or_create_drive_folder = real("_find_or_create_drive_folder", "FOLDER")
        self._upload_catalog_source_manifest = real("_upload_catalog_source_manifest")
        self.append_product_row = real("append_product_row", True)
        self.DUPLICATE_REGISTRY_FILE = pathlib.Path(root) / "reg_dup.json"
        self.PRODUCT_REGISTRY_FILE = pathlib.Path(root) / "reg_prod.json"
        for c in DR.CLI_PIPELINE_REGISTRY_CONSTANTS:
            if not hasattr(self, c):
                setattr(self, c, pathlib.Path(root) / f"{c}.json")

    def _drive_upload_file(self, file_path, folder_id, drive_service=None, force_unique_name=False):
        self.external.append("_drive_upload_file")
        name = os.path.basename(str(file_path))
        i = re.search(r"(\d+)", name).group(1)
        return {"id": f"CLIFILE{i}00000", "name": name, "url": f"https://drive.google.com/file/d/CLIFILE{i}00000/view",
                "folder_id": folder_id}

    def _append_sheet_record(self, record):
        self.external.append("_append_sheet_record")
        self.sheet_rows.append(strip_catalogue_text(record))       # the real function strips legacy text first
        return True

    def process_catalog(self, pdf_path, output_root="output"):
        self.get_sheets_service()
        self.ensure_drive_catalog_structure("Seron", "Cat")
        # a registry write the real pipeline does (persistent duplicate state)
        self.DUPLICATE_REGISTRY_FILE.write_text("{}")
        ext = pathlib.Path(output_root) / "_processing" / "Seron" / "Cat" / "extracted"
        fin = pathlib.Path(output_root) / "Seron" / "Cat"
        ext.mkdir(parents=True, exist_ok=True); fin.mkdir(parents=True, exist_ok=True)
        results = []
        for i in range(1, self.n + 1):
            src = ext / f"p003_i{i:03d}.png"; src.write_bytes(b"src-%d" % i)
            final = fin / f"tile{i:03d}.png"; final.write_bytes(b"fin-%d" % i)
            up = self._drive_upload_file(final, "FOLDER")
            rec = {"status": "COMPLETE", "source_image": str(src), "final_image": str(final), "page": 3, "image_index": i,
                   "product_id": f"SERON-CLI-{i:04d}", "drive_url": up["url"], "image_type": "BASE",
                   "product_name": GUESS[0], "product_code": GUESS[1], "dimensions": GUESS[2], "brand": "Seron"}
            self._append_sheet_record(rec)
            results.append(rec)
        return results


def fake_recover(pdf_path, images, images_dir, **kw):
    for im in images:
        im.bboxes = [(im.image_index * 100, 0, im.image_index * 100 + 90, 90)]
    return {"checked": len(images), "recovered": [], "not_recovered": [], "error": None}


# ----------------------------------------------------------------------------- routes
class Ctx(types.SimpleNamespace):
    pass


class Route:
    name = "?"

    @classmethod
    def available(cls):
        return True

    legacy_text_tabs = ()

    def __init__(self, test):
        self.t = test

    def tmp(self):
        d = tempfile.TemporaryDirectory()
        self.t.addCleanup(d.cleanup)
        return d.name

    def names(self, calls):
        def runner(pdf, profile, out_dir, pages=None, use_gemini=False, allow_full=False):
            generic = bool((profile or {}).get("generic"))
            calls.append((os.path.basename(pdf), generic))
            if generic:
                return {"records": []}      # no profile describes this catalogue and its page prints nothing readable
            n = self.n
            return {"records": [name_rec(f"c:p003:t{i}", 3, [i * 100, 0, i * 100 + 90, 90], "ORACLE") for i in range(1, n + 1)]}
        return runner

    n = 3

    def pdf_name(self, pdf):
        """The USB fixtures name the catalogue via test_usb_hook.PDF; patch it so legacy output and PDF agree."""
        from tests.unified import test_usb_hook as T
        return mock.patch.object(T, "PDF", pdf)


class UsbRoute(Route):
    name = "usb"

    def run(self, *, dry, pdf=PDF):
        calls = []
        with self.pdf_name(pdf):
            if dry:
                e = DryRunEnv(self.t)
                res, log = quiet(e.go, env=DRY, name_runner=self.names(calls), service_factory=self._forbid)
                return Ctx(env=e, svc=None, log=log, names_calls=calls, external=e.mod.external, out=e.out, result=res,
                           legacy_text=[], sheet_rows=[])
            svc = new_service()
            e = LiveEnv(self.t, svc)
            res, log = quiet(e.go, name_runner=self.names(calls), backend=Backend())
        return Ctx(env=e, svc=svc, log=log, names_calls=calls, external=[], out=e.out, result=res,
                   legacy_text=[c for tab, rows in svc.tabs.items() if tab != M.UPM_TAB_NAME for r in rows for c in r],
                   sheet_rows=[])

    @staticmethod
    def _forbid():
        raise AssertionError("dry-run built a Google client")


class UsbPipelineModeRoute(UsbRoute):
    """`python main_step6_complete.py --pipeline`: legacy_module = the running module, no find_pdfs/output_root given."""
    name = "usb-pipeline"

    def run(self, *, dry, pdf=PDF):
        calls = []
        with self.pdf_name(pdf):
            e = DryRunEnv(self.t) if dry else LiveEnv(self.t, new_service())
        mod = types.SimpleNamespace(DRIVE_UPLOAD_LISTENER=None, GOOGLE_SHEET_ID=SHEET, OUTPUT_DIR=pathlib.Path(e.out),
                                    find_pdfs=lambda d: [e.pdf],
                                    make_product_id=lambda b, c, i: f"SERON-DEMO-{i:04d}",
                                    get_brand_from_pdf=lambda p: "Seron", get_catalog_from_pdf=lambda p: "Cat")
        if dry:
            mod = e.mod
            for k, v in dict(GOOGLE_SHEET_ID=SHEET, OUTPUT_DIR=pathlib.Path(e.out), find_pdfs=lambda d: [e.pdf],
                             make_product_id=lambda b, c, i: f"SERON-DEMO-{i:04d}", get_brand_from_pdf=lambda p: "Seron",
                             get_catalog_from_pdf=lambda p: "Cat").items():
                setattr(mod, k, v)
        else:
            e.module = mod                                   # LiveEnv.legacy drives the listener of THIS module
        kw = dict(legacy=e.legacy, env=DRY if dry else LIVE, listener_module=mod, legacy_module=mod,
                  name_runner=self.names(calls))
        if not dry:
            kw.update(service_factory=lambda: e.service, backend_sync_fn=Backend())
        with self.pdf_name(pdf):
            res, log = quiet(H.process_drive_with_unified, e.drive, **kw)
        svc = None if dry else e.service
        return Ctx(env=e, svc=svc, log=log, names_calls=calls, external=(e.mod.external if dry else []), out=e.out,
                   result=res, sheet_rows=[],
                   legacy_text=[] if dry else [c for tab, rows in svc.tabs.items() if tab != M.UPM_TAB_NAME for r in rows for c in r])


class CliRoute(Route):
    """Command-line pipeline commands. ``entry`` = how the user's command reaches the wrapper."""
    entry = None

    def run(self, *, dry, pdf=PDF):
        root = self.tmp()
        drive = os.path.join(root, "usb"); os.makedirs(drive)
        pdf_path = os.path.join(drive, pdf); open(pdf_path, "wb").close()
        out = os.path.join(root, "output")
        fake = FakeCli(os.path.join(root, "reg"), os.path.splitext(pdf)[0])
        os.makedirs(fake.root)
        svc = None if dry else new_service()
        calls = []
        wrapper = lambda pdf_path, output_root="output", **kw: ORCH.process_catalog_with_unified(   # noqa: E731
            pdf_path, output_root, legacy=fake.process_catalog, boundary_module=fake, env=DRY if dry else LIVE,
            name_runner=self.names(calls), spreadsheet_id=SHEET,
            service_factory=(self._forbid if dry else (lambda: svc)), **kw)
        with mock.patch("app.unified_bbox_recovery.recover_missing_bboxes", fake_recover):
            res, log = quiet(self.invoke, wrapper, pdf_path, out)
        return Ctx(env=None, svc=svc, log=log, names_calls=calls, external=fake.external if dry else [], out=out, result=res,
                   legacy_text=[c for tab, rows in (svc.tabs.items() if svc else []) if tab != M.UPM_TAB_NAME for r in rows for c in r],
                   sheet_rows=fake.sheet_rows, fake=fake)

    @staticmethod
    def _forbid():
        raise AssertionError("dry-run built a Google client")


class RunCatalogRoute(CliRoute):
    name = "run_catalog"

    def invoke(self, wrapper, pdf_path, out):
        import app.run_catalog as RC
        # the command's own alias must be the unified wrapper; swap its legacy for the fake one
        self.t.assertIs(RC.process_catalog, ORCH.process_catalog_with_unified)
        with mock.patch.object(RC, "process_catalog", wrapper), \
                mock.patch("builtins.input", side_effect=[pdf_path, "yes"]), \
                mock.patch.object(RC, "process_catalog", lambda pdf_path, output_root: wrapper(pdf_path, out)):
            RC.main()
        return None


class RunAllRoute(CliRoute):
    name = "run_all"

    @classmethod
    def available(cls):
        try:
            import app.run_all_catalogs  # noqa: F401  (needs python-dotenv, like the real command)
            return True
        except ImportError:
            return False

    def invoke(self, wrapper, pdf_path, out):
        import app.run_all_catalogs as RA
        self.t.assertIs(RA.process_catalog, ORCH.process_catalog_with_unified)
        with mock.patch.object(RA, "process_catalog", lambda pdf_path, output_root: wrapper(pdf_path, out)), \
                mock.patch.object(RA, "save_report", lambda *a, **k: None, create=True):
            return RA.process_single_catalog(pathlib.Path(pdf_path))


ROUTES = (UsbRoute, UsbPipelineModeRoute, RunCatalogRoute, RunAllRoute)


def publish_report(out):
    """The newest staging run that holds a publish_report.json, or (None, None) when every product was published one by one
    (a streamed catalogue needs no end-of-PDF publish stage)."""
    base = os.path.join(out, "_unified_staging")
    for name in sorted(os.listdir(base), reverse=True):
        path = os.path.join(base, name, "publish_report.json")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                return os.path.join(base, name), json.load(fh)
    return None, None


SKU_RE = re.compile(r"^SE-ORA-UN-1200X1800-[A-Z]{2,4}(-[A-Z]{2,4})?$")


class EveryCatalogueCommand(NoNet):
    def each(self):
        for cls in ROUTES:
            if cls.available():               # a route whose command cannot even be imported here (no python-dotenv)
                yield cls(self)

    # 1 ------------------------------------------------------------------------------------
    def test_ume_is_invoked_by_every_command_and_publishes_to_the_unified_tab(self):
        for r in self.each():
            with self.subTest(route=r.name):
                c = r.run(dry=False)
                self.assertTrue(c.names_calls, f"{r.name}: the Unified Metadata Engine was never invoked")
                rows = upm(c.svc)
                self.assertEqual(len(rows), 3, r.name)
                self.assertEqual(c.svc.tabs[M.UPM_TAB_NAME][0], M.UPM_COLUMNS)           # exact 55-column header
                self.assertEqual(len(M.UPM_COLUMNS), 35)          # the 34 approved columns + "Extracted At" last
                self.assertEqual(M.UPM_COLUMNS[:34], M.PREVIOUS_COLUMNS)
                for gone in ("Needs Review", "SKU Status", "Metadata Status", "Schema Version", "Missing Fields"):
                    self.assertNotIn(gone, c.svc.tabs[M.UPM_TAB_NAME][0])
                _run, rep = publish_report(c.out)
                if rep is None:                                                          # published product by product
                    self.assertEqual(c.log.count("-> UNIFIED_PRODUCT_MASTER written"), 3, r.name)
                    self.assertIn("published one by one", c.log)
                else:
                    self.assertEqual(rep["worksheet"], M.UPM_TAB_NAME)
                    self.assertEqual(rep["publish_status"], "SUCCESS", r.name)
                    self.assertFalse(rep["spreadsheet"]["creates_spreadsheet"])
                self.assertFalse([x for x in c.svc.calls if x[0] == "SPREADSHEET_CREATE"], r.name)
                self.assertIn("Target worksheet: UNIFIED_PRODUCT_MASTER", c.log)

    # 2 + 3 --------------------------------------------------------------------------------
    def test_metadata_comes_only_from_ume_with_the_approved_sku_rules(self):
        for r in self.each():
            with self.subTest(route=r.name):
                c = r.run(dry=False)
                for row in upm(c.svc):
                    self.assertEqual(row["Product Name"], "ORACLE")
                    self.assertEqual(row["Brand"], "Seron")
                    self.assertEqual(row["Collection"], "Universal Collection")
                    self.assertEqual(row["Method"], "Text")                              # the engine produced it
                    for guess in GUESS:                                                  # legacy guesses never appear
                        self.assertNotIn(guess, " | ".join(str(v) for v in row.values()), r.name)
                    self.assertRegex(row["Product Code / SKU"], SKU_RE, r.name)
                    self.assertNotEqual(row["Product Code / SKU"], row["Product ID"])
                    self.assertNotIn("Unified ID", row)
                self.assertEqual(len({x["Product Code / SKU"] for x in upm(c.svc)}), 1)   # same product repeated -> same SKU

    # 4 + 6 --------------------------------------------------------------------------------
    def test_legacy_sheets_receive_no_new_catalogue_metadata(self):
        for r in self.each():
            with self.subTest(route=r.name):
                c = r.run(dry=False)
                blob = " | ".join(str(x) for x in c.legacy_text) + " | " + json.dumps(c.sheet_rows, default=str)
                for word in ("ORACLE", "Universal Collection") + GUESS:
                    self.assertNotIn(word, blob, f"{r.name}: '{word}' reached a legacy sheet")
                if c.svc is not None:
                    hdr = c.svc.tabs["MASTER"][0]
                    self.assertTrue(all(dict(zip(hdr, row))["Product Name"] == "" for row in c.svc.tabs["MASTER"][1:]))

    def test_actual_drive_urls_are_kept_on_the_unified_rows(self):
        for r in self.each():
            with self.subTest(route=r.name):
                c = r.run(dry=False)
                for row in upm(c.svc):
                    self.assertTrue(row["Drive Link"].startswith("https://drive.google.com/file/d/"), r.name)
                    self.assertEqual(row["Drive Link Status"], "UPLOADED")

    # 7 ------------------------------------------------------------------------------------
    def test_dry_run_performs_zero_external_writes_and_previews_the_exact_schema(self):
        for r in self.each():
            with self.subTest(route=r.name):
                c = r.run(dry=True)
                self.assertEqual(c.external, [], f"{r.name}: dry-run reached an external boundary: {c.external}")
                run, rep = publish_report(c.out)
                self.assertEqual(rep["publish_status"], "DRY_RUN")
                self.assertFalse(rep["live_writes"])
                self.assertIn("Mode: DRY_RUN", c.log)
                prev = rep["preview_files"]
                self.assertTrue(os.path.exists(prev["preview"]) and os.path.exists(prev["validation_report"]))
                man = json.load(open(prev["manifest"], encoding="utf-8"))
                self.assertEqual(man["uploaded"], 0)
                self.assertTrue(all(i["drive_url"] is None for i in man["items"]))
                if prev["preview"].endswith(".xlsx"):
                    from openpyxl import load_workbook
                    rows = list(load_workbook(prev["preview"]).active.iter_rows(values_only=True))
                    self.assertEqual(list(rows[0]), M.UPM_COLUMNS)
                    self.assertEqual(len(rows) - 1, 3)
                    d = dict(zip(M.UPM_COLUMNS, rows[1]))
                    self.assertEqual(d["Product Name"], "ORACLE")
                    self.assertFalse(d["Drive Link"])
                    self.assertRegex(d["Product Code / SKU"], SKU_RE)

    # 8 ------------------------------------------------------------------------------------
    def test_unsupported_catalogue_publishes_the_extractor_reading_and_invents_nothing(self):
        """A catalogue no profile describes (ADICON, BR Ceramics, ...) must still reach UNIFIED_PRODUCT_MASTER: its images go to
        Drive as before, and each row carries the name the IMAGE EXTRACTOR read off that page, marked as the extractor's. The
        engine still guesses no profile and invents no other text."""
        for r in self.each():
            with self.subTest(route=r.name):
                with mock.patch("tests.unified.test_publish_flow.EXTRACTOR_NAME", GUESS[0]):
                    c = r.run(dry=False, pdf=OTHER_PDF)
                rows = upm(c.svc)
                self.assertTrue(rows, f"{r.name}: an unsupported catalogue must not publish nothing")
                for row in rows:
                    self.assertEqual(row["Product Name"], GUESS[0])          # what the extractor read, not a guess of ours
                    self.assertEqual(row["Method"], "extractor")
                    self.assertEqual(row["Verification Status"], "needs_review")
                    self.assertIn("name_read_by_image_extractor", str(row["Flags"]))
                    for blank in ("Collection", "Thickness", "Finish", "Colour / Variant", "Series", "Product Code / SKU"):
                        self.assertEqual(str(row[blank]).strip(), "", f"{r.name}: {blank} must stay empty, nothing is invented")
                self.assertNotIn("ORACLE", json.dumps(c.svc.tabs.get("UNIFIED_PRODUCT_MASTER", [])))
                # The engine DOES read an unknown catalogue now -- with the generic reader, which assumes no layout.
                # What it must never do is adopt another family's profile and read this catalogue as if it were that one.
                self.assertTrue(c.names_calls, f"{r.name}: an unknown catalogue must still be read")
                self.assertTrue(all(generic for _pdf, generic in c.names_calls),
                                f"{r.name}: UME must not adopt another catalogue's profile for an unknown one")

    def test_one_activation_mechanism_for_every_command(self):
        """The flag and dry-run readers are consulted in exactly one place (the shared flow); every route reaches it."""
        src = pathlib.Path(ORCH.__file__).read_text(encoding="utf-8")
        self.assertEqual(src.count("hook.flag_enabled(env)"), 1)
        self.assertEqual(src.count("hook.dry_run_enabled(env)"), 1)
        import ast
        root = pathlib.Path(__file__).resolve().parents[2]
        for rel in ("usb_agent.py", "app/run_catalog.py", "app/run_all_catalogs.py", "app/run_production.py"):
            tree = ast.parse((root / rel).read_text(encoding="utf-8"))
            strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
            self.assertFalse([x for x in strings if "UNIFIED_METADATA" in x], f"{rel} must not interpret the unified flags itself")


class ReadBackOnEveryCommand(NoNet):
    """The owner asked whether `python run_all_catalogs.py` gets the read-back too. Every command must, so every
    command is driven here -- the USB/folder route, `--pipeline`, `run_catalog.py` and `run_all_catalogs.py`."""

    def each(self):
        for cls in ROUTES:
            if cls.available():
                yield cls(self)

    def test_every_command_reads_each_published_row_back_out_of_the_tab(self):
        import app.unified_sheets_writer as W
        for r in self.each():
            with self.subTest(route=r.name):
                seen = []
                real = W.UnifiedSheetsWriter._verify

                def spy(self, valid, rep, _real=real, _seen=seen):
                    _real(self, valid, rep)
                    _seen.append(rep.get("verification"))

                with mock.patch.object(W.UnifiedSheetsWriter, "_verify", spy):
                    c = r.run(dry=False)
                rows = [row for row in c.svc.tabs.get(M.UPM_TAB_NAME, [])[1:]]
                self.assertTrue(rows, f"{r.name}: nothing was published")
                checks = [v for v in seen if v]
                self.assertTrue(checks, f"{r.name}: no row was read back")
                verified = [x for v in checks for x in v["verified"]]
                self.assertEqual([x for v in checks for x in v["failed"]], [], f"{r.name}: a row failed verification")
                self.assertEqual(len(verified), len(rows), f"{r.name}: not every published row was verified")
                for x in verified:
                    self.assertGreaterEqual(x["row"], 2, f"{r.name}: row 1 is the header")

    def test_a_row_that_does_not_arrive_is_not_reported_as_published(self):
        """Same failure on every command: the append returns success and the tab stays empty."""
        import app.unified_sheets_writer as W
        for r in self.each():
            with self.subTest(route=r.name):
                seen = []
                real = W.UnifiedSheetsWriter._verify

                def spy(self, valid, rep, _real=real, _seen=seen):
                    self.client.get_rows = lambda: []          # the tab reads back empty, whatever the write said
                    _real(self, valid, rep)
                    _seen.append(rep.get("verification"))

                with mock.patch.object(W.UnifiedSheetsWriter, "_verify", spy):
                    c = r.run(dry=False)
                checks = [v for v in seen if v]
                self.assertTrue(checks, f"{r.name}: no read-back ran")
                self.assertTrue([x for v in checks for x in v["failed"]], f"{r.name}: the loss was not reported")
                self.assertEqual([x for v in checks for x in v["verified"]], [], f"{r.name}: verified a row that is not there")
                self.assertNotIn("PUBLISH_VERIFIED", c.log)


class FlagOffEveryCommand(NoNet):
    def test_disabled_means_extraction_only_and_a_visible_notice(self):
        root = tempfile.mkdtemp(); self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        fake = FakeCli(os.path.join(root, "reg"), "x"); os.makedirs(fake.root)
        pdf = os.path.join(root, PDF); open(pdf, "wb").close()
        out, log = quiet(ORCH.process_catalog_with_unified, pdf, os.path.join(root, "o"), legacy=fake.process_catalog,
                         boundary_module=fake, env={})
        self.assertEqual(len(out), 3)                              # legacy result returned unchanged
        self.assertIn("DISABLED", log)
        self.assertFalse(os.path.exists(os.path.join(root, "o", "_unified_staging")))   # nothing unified written
        # the legacy pipeline ran as before (uploads happened: this is the pre-existing live behaviour with the flag off)
        self.assertIn("_drive_upload_file", fake.external)
        for row in fake.sheet_rows:                                # and its own sheet rows carry no catalogue text
            for k in ("product_name", "product_code", "dimensions"):
                self.assertEqual(row.get(k), "")


class CliDryRunKeepsPersistentState(NoNet):
    def test_registries_are_not_modified_by_a_dry_run(self):
        root = tempfile.mkdtemp(); self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        fake = FakeCli(os.path.join(root, "reg"), "x"); os.makedirs(fake.root)
        reg = fake.DUPLICATE_REGISTRY_FILE
        reg.write_text('{"keep": "me"}')
        pdf = os.path.join(root, PDF); open(pdf, "wb").close()
        with mock.patch("app.unified_bbox_recovery.recover_missing_bboxes", fake_recover):
            quiet(ORCH.process_catalog_with_unified, pdf, os.path.join(root, "o"), legacy=fake.process_catalog,
                  boundary_module=fake, env=DRY, name_runner=lambda *a, **k: {"records": []})
        self.assertEqual(reg.read_text(), '{"keep": "me"}')         # the real registry file is untouched
        self.assertEqual(fake.external, [])
        self.assertEqual(fake.DUPLICATE_REGISTRY_FILE, reg)         # constants restored


class BannerWarnings(NoNet):
    def test_a_different_legacy_spreadsheet_id_is_called_out(self):
        out, log = quiet(H._banner, {"GOOGLE_SHEET_ID": "A" * 20, "GOOGLE_SPREADSHEET_ID": "B" * 20}, True)
        self.assertIn("WARNING: GOOGLE_SPREADSHEET_ID", log)
        self.assertIn("ONLY to GOOGLE_SHEET_ID", log)
        out, log = quiet(H._banner, {"GOOGLE_SHEET_ID": "A" * 20, "GOOGLE_SPREADSHEET_ID": "A" * 20}, True)
        self.assertNotIn("WARNING", log)
        out, log = quiet(H._banner, {"GOOGLE_SHEET_ID": "A" * 20}, False)
        self.assertNotIn("WARNING", log)
        self.assertIn("Mode: LIVE", log)


class BoundaryNamesExist(unittest.TestCase):
    def test_every_cli_dry_run_boundary_is_a_real_name_in_catalog_pipeline(self):
        """Static: a rename in app/catalog_pipeline.py would silently bypass the dry-run guard -- this fails instead."""
        import ast
        tree = ast.parse((pathlib.Path(__file__).resolve().parents[2] / "app" / "catalog_pipeline.py").read_text(encoding="utf-8"))
        names = set()
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names.add(n.name)
            elif isinstance(n, ast.ImportFrom):
                names.update(a.asname or a.name for a in n.names)
            elif isinstance(n, ast.Assign):
                names.update(t.id for t in n.targets if isinstance(t, ast.Name))
        for name in DR.CLI_PIPELINE_NAMES + DR.CLI_PIPELINE_REGISTRY_CONSTANTS:
            self.assertIn(name, names, f"app.catalog_pipeline.{name} was renamed: the CLI dry-run guard would be bypassed")


_SMOKE = r'''
import contextlib, hashlib, io, json, os, sys
os.environ["GEMINI_API_KEY"] = "dummy-not-a-real-key"          # the module refuses to import without one; never a real key
sys.path.insert(0, sys.argv[1]); os.chdir(sys.argv[1]); work = sys.argv[2]
import numpy as np, cv2, pymupdf
os.makedirs(work, exist_ok=True)
cv2.imwrite(os.path.join(work, "t.png"), (np.random.RandomState(1).rand(600, 600, 3) * 255).astype("uint8"))
doc = pymupdf.open()
for i in range(3):
    pg = doc.new_page(width=595, height=842)
    if i:
        pg.insert_image(pymupdf.Rect(80, 120, 380, 420), filename=os.path.join(work, "t.png"))
pdf = os.path.join(work, "Seron_Universal_Collection_smoke.pdf"); doc.save(pdf)
import app.catalog_pipeline as cp
from app import unified_dry_run as DR
regs = {c: str(getattr(cp, c)) for c in DR.CLI_PIPELINE_REGISTRY_CONSTANTS}
snap = lambda: {k: (hashlib.md5(open(v, "rb").read()).hexdigest() if os.path.isfile(v) else None) for k, v in regs.items()}
before, rec, err = snap(), DR.DryRunRecorder(), None
try:
    with contextlib.redirect_stdout(io.StringIO()), DR.dry_run_boundaries(cp, rec, "cli"):
        res = cp.process_catalog(pdf_path=pdf, output_root=os.path.join(work, "out"))
except BaseException as e:
    err, res = f"{type(e).__name__}: {e}", None
print("SMOKE " + json.dumps({"error": err, "results": len(res or []), "summary": rec.summary(), "registries_unchanged": before == snap(),
                             "restored": cp._drive_upload_file.__name__ == "_drive_upload_file"}))
'''


class RealCatalogPipelineDryRun(unittest.TestCase):
    """The REAL app.catalog_pipeline.process_catalog (not a fake) under the CLI dry-run boundaries, in an isolated
    subprocess so no Google/Gemini module leaks into this process. Skipped where cv2/pymupdf are not installed."""

    def test_real_process_catalog_makes_no_external_write_in_dry_run(self):
        import subprocess
        import sys
        cp_dir = str(pathlib.Path(__file__).resolve().parents[2])
        with tempfile.TemporaryDirectory() as work:
            env = {k: v for k, v in os.environ.items() if k not in ("GEMINI_API_KEY", "GOOGLE_SHEET_ID")}
            env["GOOGLE_SHEET_ID"] = ""
            p = subprocess.run([sys.executable, "-W", "ignore", "-c", _SMOKE, cp_dir, work], capture_output=True, text=True,
                               timeout=240, env=env)
            out = [ln for ln in p.stdout.splitlines() if ln.startswith("SMOKE ")]
            if not out:
                if re.search(r"No module named '(cv2|pymupdf|numpy|fitz|imagehash|PIL|dotenv|google)", p.stderr):
                    self.skipTest("real pipeline dependencies are not installed in this environment")
                self.fail(f"smoke run produced no result:\n{p.stderr[-800:]}")
            rep = json.loads(out[0][6:])
        self.assertIsNone(rep["error"], rep)
        self.assertTrue(rep["registries_unchanged"])
        self.assertTrue(rep["restored"])
        sup = rep["summary"]["suppressed_external_calls"]
        self.assertIn("ensure_drive_catalog_structure", sup)            # the Drive hierarchy step was replaced, not run
        self.assertIn("_append_sheet_record", sup)                      # the pipeline's own Sheets row was replaced, not written


if __name__ == "__main__":
    unittest.main()
