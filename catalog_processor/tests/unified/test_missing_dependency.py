"""A library missing from the user's Python must stop the run ONCE with the exact pip command, not fail every catalogue."""
import sys
import unittest
from unittest import mock

from app import unified_orchestrator as O


class MissingDependency(unittest.TestCase):
    def test_message_names_the_module_and_the_pip_command(self):
        msg = O.missing_dependency_message(ModuleNotFoundError("No module named 'imagehash'", name="imagehash"))
        self.assertIn("missing module : imagehash", msg)
        self.assertIn("pip install ImageHash", msg)
        self.assertIn("pip install -r requirements.txt", msg)

    def test_submodule_names_map_to_their_top_level_package(self):
        self.assertIn("pip install opencv-python-headless", O.missing_dependency_message(ModuleNotFoundError(name="cv2.dnn")))

    def test_unknown_module_is_named_as_is(self):
        self.assertIn("pip install somelib", O.missing_dependency_message(ModuleNotFoundError(name="somelib")))

    def test_import_failure_becomes_systemexit_not_a_per_catalogue_exception(self):
        with mock.patch.dict(sys.modules, {"app.catalog_pipeline": None}):
            with self.assertRaises(SystemExit) as cm:
                O.process_catalog_with_unified("x.pdf", "out")
        self.assertIn("STOPPED before processing any catalogue", str(cm.exception))
        self.assertNotIsInstance(SystemExit(), Exception)               # why run_all_catalogs' `except Exception` cannot swallow it


if __name__ == "__main__":
    unittest.main()
