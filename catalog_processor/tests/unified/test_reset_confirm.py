"""--reset-sheet asks first; 'yes' in any case continues, anything else cancels without touching Google."""
import sys
import types
import unittest

sys.path.insert(0, ".")
import run_folder as R


class Confirm(unittest.TestCase):
    def test_anything_but_yes_cancels_before_google_is_touched(self):
        import os
        old = os.environ.get("GOOGLE_SHEET_ID")
        os.environ["GOOGLE_SHEET_ID"] = "x" * 44
        try:
            for ans in ("", "no", "n", "maybe", "yess"):
                with self.assertRaises(SystemExit) as cm:
                    R.reset_sheet(ask=lambda _p, a=ans: a)
                self.assertIn("Cancelled", str(cm.exception), ans)
        finally:
            if old is None:
                os.environ.pop("GOOGLE_SHEET_ID", None)
            else:
                os.environ["GOOGLE_SHEET_ID"] = old

    def test_yes_in_any_case_passes_the_prompt(self):
        import os
        old = os.environ.get("GOOGLE_SHEET_ID")
        os.environ["GOOGLE_SHEET_ID"] = "x" * 44
        stub = types.ModuleType("app.google_services")
        stub.get_sheets_service = lambda: (_ for _ in ()).throw(RuntimeError("reached Google"))
        saved = sys.modules.get("app.google_services")
        sys.modules["app.google_services"] = stub
        try:
            for ans in ("YES", "Yes", " yes ", "y"):
                with self.assertRaises(RuntimeError, msg=ans):          # got past the prompt, up to the (stubbed) Google call
                    R.reset_sheet(ask=lambda _p, a=ans: a)
        finally:
            sys.modules.pop("app.google_services", None)
            if saved is not None:
                sys.modules["app.google_services"] = saved
            if old is None:
                os.environ.pop("GOOGLE_SHEET_ID", None)
            else:
                os.environ["GOOGLE_SHEET_ID"] = old


if __name__ == "__main__":
    unittest.main()
