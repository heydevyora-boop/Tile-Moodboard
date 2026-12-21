"""Every catalogue command prints the same way as `python -X utf8`: a cp1252 pipe/redirect (Windows PowerShell `| Tee-Object`) must
never kill a run on the checkmark / arrow the pipeline prints."""
import io
import os
import pathlib
import subprocess
import sys
import unittest

CP = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CP))
from app.console_utf8 import ensure_utf8_console  # noqa: E402

# usb_agent.py is a protected file (guarded by test_text_authority): it is covered through main_step6_complete.py (inline) and the
# shared orchestrator, both of which it always goes through.
ENTRY_FILES = ["run_folder.py", "app/run_catalog.py", "app/run_all_catalogs.py", "app/run_production.py"]


def cp1252_stream():
    return io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict", write_through=True)


class Helper(unittest.TestCase):
    def test_cp1252_stream_would_fail_without_the_helper(self):
        with self.assertRaises(UnicodeEncodeError):
            cp1252_stream().write("\u2713 Loaded .env")

    def test_helper_makes_it_print_the_checkmark(self):
        s = cp1252_stream()
        self.assertTrue(ensure_utf8_console([s]))
        s.write("\u2713 Loaded .env \u2192 ok")
        self.assertEqual(s.buffer.getvalue().decode("utf-8"), "\u2713 Loaded .env \u2192 ok")

    def test_idempotent_and_tolerates_streams_that_cannot_be_reconfigured(self):
        s = cp1252_stream()
        self.assertTrue(ensure_utf8_console([s]))
        self.assertFalse(ensure_utf8_console([s]))                       # already utf-8 -> nothing to do
        self.assertFalse(ensure_utf8_console([io.StringIO(), object(), None]))

    def test_unencodable_never_raises(self):
        s = io.TextIOWrapper(io.BytesIO(), encoding="ascii", write_through=True)
        ensure_utf8_console([s])
        s.write("\ud800")                                                # lone surrogate: replaced, not raised

    def test_real_cp1252_pipe_subprocess(self):
        code = ("import sys; sys.path.insert(0, %r); from app.console_utf8 import ensure_utf8_console as e; e(); "
                "print('\\u2713 Loaded .env')" % str(CP))
        env = dict(os.environ, PYTHONIOENCODING="cp1252")
        env.pop("PYTHONUTF8", None)
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, env=env)
        self.assertEqual(out.returncode, 0, out.stderr.decode("utf-8", "replace"))
        self.assertIn("\u2713 Loaded .env", out.stdout.decode("utf-8"))


class EveryEntryPoint(unittest.TestCase):
    def test_each_command_calls_the_helper_in_its_main_block(self):
        for rel in ENTRY_FILES:
            src = (CP / rel).read_text(encoding="utf-8")
            self.assertIn("ensure_utf8_console()", src, rel)

    def test_main_step6_reconfigures_before_its_first_print(self):
        src = (CP / "main_step6_complete.py").read_text(encoding="utf-8")
        reconf = src.index('_console_stream.reconfigure(encoding="utf-8"')
        first_print_of_env = src.index('print(f"\u2713 Loaded .env')
        self.assertLess(reconf, first_print_of_env)

    def test_shared_orchestrator_applies_it_for_every_unified_route(self):
        src = (CP / "app" / "unified_orchestrator.py").read_text(encoding="utf-8")
        self.assertIn("ensure_utf8_console()", src)

    def test_run_production_children_inherit_utf8(self):
        src = (CP / "app" / "run_production.py").read_text(encoding="utf-8")
        self.assertIn('PYTHONUTF8="1"', src)
        self.assertIn("env=child_env", src)


if __name__ == "__main__":
    unittest.main()
