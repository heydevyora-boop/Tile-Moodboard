"""Hand-typed catalogue commands run LIVE by default; .env / process values always win; --dry-run forces a true dry-run; the
extractor's quiet mode never hides which tiles reached the sheet."""
import io
import os
import pathlib
import tempfile
import unittest

from app.console_utf8 import say
from app.unified_live_defaults import apply_live_defaults

CP = pathlib.Path(__file__).resolve().parents[2]


def env_file(text):
    d = tempfile.mkdtemp()
    p = os.path.join(d, ".env")
    open(p, "w", encoding="utf-8").write(text)
    return p


class Defaults(unittest.TestCase):
    def test_nothing_set_means_live_and_full(self):
        e = {}
        apply_live_defaults(e)
        self.assertEqual(e, {"UNIFIED_METADATA_ENABLED": "true", "UNIFIED_METADATA_DRY_RUN": "false", "UNIFIED_METADATA_ALLOW_FULL": "true"})

    def test_values_in_the_process_environment_win(self):
        e = {"UNIFIED_METADATA_DRY_RUN": "true", "UNIFIED_METADATA_ALLOW_FULL": "false"}
        apply_live_defaults(e)
        self.assertEqual((e["UNIFIED_METADATA_DRY_RUN"], e["UNIFIED_METADATA_ALLOW_FULL"], e["UNIFIED_METADATA_ENABLED"]),
                         ("true", "false", "true"))

    def test_values_in_the_dotenv_file_win_and_are_left_for_dotenv_to_load(self):
        e = {}
        apply_live_defaults(e, env_file("UNIFIED_METADATA_DRY_RUN=true\nUNIFIED_METADATA_ALLOW_FULL=false\n"))
        self.assertNotIn("UNIFIED_METADATA_DRY_RUN", e)
        self.assertNotIn("UNIFIED_METADATA_ALLOW_FULL", e)
        self.assertEqual(e["UNIFIED_METADATA_ENABLED"], "true")

    def test_a_dry_run_dotenv_never_gets_the_full_page_default(self):
        e = {}
        apply_live_defaults(e, env_file("UNIFIED_METADATA_DRY_RUN=true\n"))
        self.assertNotIn("UNIFIED_METADATA_ALLOW_FULL", e)

    def test_dry_run_flag_forces_a_true_dry_run_whatever_the_env_says(self):
        e = {"UNIFIED_METADATA_DRY_RUN": "false"}
        apply_live_defaults(e, argv=["x.py", "--dry-run"])
        self.assertEqual((e["UNIFIED_METADATA_ENABLED"], e["UNIFIED_METADATA_DRY_RUN"]), ("true", "true"))
        self.assertNotIn("UNIFIED_METADATA_ALLOW_FULL", e)

    def test_idempotent(self):
        e = {}
        apply_live_defaults(e)
        self.assertEqual(apply_live_defaults(e), {})


class Wiring(unittest.TestCase):
    def read(self, rel):
        return (CP / rel).read_text(encoding="utf-8")

    def test_every_manual_command_applies_the_live_defaults(self):
        for rel in ("app/run_all_catalogs.py", "app/run_catalog.py", "app/run_production.py"):
            self.assertIn("apply_live_defaults(", self.read(rel), rel)
        self.assertIn("apply_live_defaults(env_file=str(env_path), argv=sys.argv)", self.read("main_step6_complete.py"))
        self.assertIn("apply_live_defaults(environ", self.read("run_folder.py"))

    def test_background_usb_agent_is_untouched(self):
        self.assertNotIn("apply_live_defaults", self.read("usb_agent.py"))

    def test_run_folder_live_enables_full_unless_env_says_otherwise(self):
        import run_folder as R
        e = {}
        R.apply_mode("live", e)
        self.assertEqual((e["UNIFIED_METADATA_ENABLED"], e["UNIFIED_METADATA_DRY_RUN"], e["UNIFIED_METADATA_ALLOW_FULL"]),
                         ("true", "false", "true"))
        e = {"UNIFIED_METADATA_ALLOW_FULL": "false"}
        R.apply_mode("live", e)
        self.assertEqual(e["UNIFIED_METADATA_ALLOW_FULL"], "false")
        e = {}
        R.apply_mode("dry-run", e)
        self.assertNotIn("UNIFIED_METADATA_ALLOW_FULL", e)


class Visible(unittest.TestCase):
    def test_say_bypasses_the_extractors_quiet_filter(self):
        import contextlib
        sys_out = io.StringIO()

        class Quiet:
            _destination = sys_out
            def write(self, t):                      # the real _QuietStream drops lines without an error word
                return len(t)
            def flush(self):
                pass
        with contextlib.redirect_stdout(Quiet()):
            say("[unified-metadata] tile p5 x.pdf -> UNIFIED_PRODUCT_MASTER written (A-1)")
            print("this normal print is dropped by the filter")
        self.assertEqual(sys_out.getvalue(), "[unified-metadata] tile p5 x.pdf -> UNIFIED_PRODUCT_MASTER written (A-1)\n")

    def test_tile_streamer_uses_say_for_every_status_line(self):
        src = (CP / "app" / "unified_tile_stream.py").read_text(encoding="utf-8")
        self.assertNotIn('print(f"[unified-metadata]', src)
        self.assertGreaterEqual(src.count('say(f"[unified-metadata]'), 7)


class CliPreflight(unittest.TestCase):
    """The command-line route (run_all_catalogs / run_catalog / run_production) gets the same tab+header check as the folder route."""

    def setUp(self):
        from tests.unified.fakes_google import forget_new_google_modules
        forget_new_google_modules(self)

    def svc(self, tab=None):
        from tests.unified.fakes_google import FakeGoogleService, legacy_master_header
        from app import unified_product_master as M
        tabs = {"MASTER": [legacy_master_header()]}
        if tab is not None:
            tabs[M.UPM_TAB_NAME] = tab
        return FakeGoogleService(tabs)

    def run_pre(self, svc, env=None):
        import contextlib
        from app import unified_orchestrator as O
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            O.sheet_preflight(env or {}, lambda: svc, "S" * 44)
        return buf.getvalue()

    def test_missing_tab_gets_created_with_the_34_column_header_before_extraction(self):
        from app import unified_product_master as M
        s = self.svc()
        out = self.run_pre(s)
        self.assertEqual(s.tabs[M.UPM_TAB_NAME], [M.UPM_COLUMNS])
        self.assertIn("header written (34 columns)", out)

    def test_old_layout_stops_the_command_before_any_extraction(self):
        from app import unified_product_master as M
        s = self.svc([list(M.UPM_FULL_COLUMNS), ["v"] * len(M.UPM_FULL_COLUMNS)])
        before = [list(r) for r in s.tabs[M.UPM_TAB_NAME]]
        with self.assertRaises(SystemExit) as cm:
            self.run_pre(s)
        self.assertIn("--reset-sheet", str(cm.exception))
        self.assertEqual(s.tabs[M.UPM_TAB_NAME], before)

    def test_opt_out_lets_the_run_continue(self):
        from app import unified_product_master as M
        s = self.svc([list(M.UPM_FULL_COLUMNS)])
        out = self.run_pre(s, {"UNIFIED_STOP_ON_OLD_SHEET_LAYOUT": "false"})
        self.assertIn("incompatible", out)

    def test_google_problems_never_stop_the_run(self):
        import contextlib
        from app import unified_orchestrator as O
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            O.sheet_preflight({}, lambda: (_ for _ in ()).throw(RuntimeError("offline")), "S" * 44)
        self.assertIn("skipped", buf.getvalue())

    def test_cli_wrapper_passes_the_preflight(self):
        src = (CP / "app" / "unified_orchestrator.py").read_text(encoding="utf-8")
        self.assertIn("preflight=lambda: sheet_preflight(", src)


if __name__ == "__main__":
    unittest.main()
