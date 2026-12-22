"""`python run_catalog.py` / `python run_all_catalogs.py` (typed from catalog_processor/) reach the very same routed commands."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

CP = pathlib.Path(__file__).resolve().parents[2]


class Shims(unittest.TestCase):
    def test_shims_hold_no_logic_only_the_runpy_call(self):
        for n in ("run_catalog", "run_all_catalogs"):
            src = (CP / f"{n}.py").read_text(encoding="utf-8")
            self.assertIn(f'runpy.run_module("app.{n}", run_name="__main__"', src)
            self.assertNotIn("process_catalog", src)

    def test_run_all_catalogs_really_starts_through_the_shim(self):
        try:
            import dotenv  # noqa: F401
        except ImportError:
            self.skipTest("python-dotenv not installed")
        empty = tempfile.mkdtemp()
        env = {k: v for k, v in os.environ.items() if k not in ("GEMINI_API_KEY",)}
        env.update(PENDRIVE_ROOT=empty, PYTHONIOENCODING="cp1252")       # also proves the piped-console fix
        out = subprocess.run([sys.executable, str(CP / "run_all_catalogs.py")], capture_output=True, text=True,
                             cwd=str(CP), env=env, timeout=120)
        self.assertIn("NO CATALOGS TO PROCESS", out.stdout + out.stderr)
        self.assertNotIn("Traceback", out.stderr)


if __name__ == "__main__":
    unittest.main()
