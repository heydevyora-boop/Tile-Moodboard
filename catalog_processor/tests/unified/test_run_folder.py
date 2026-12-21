import os
import tempfile
import unittest

import run_folder as R


class RunFolder(unittest.TestCase):
    def test_path_is_cleaned_and_validated(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(R.resolve_folder(["x", f'"{d}"']), d)
            self.assertEqual(R.resolve_folder(["x"], ask=lambda _: f"  '{d}'  "), d)
        with self.assertRaises(SystemExit):
            R.resolve_folder(["x", os.path.join(d, "missing")])
        with self.assertRaises(SystemExit):
            R.resolve_folder(["x"], ask=lambda _: "   ")

    def test_path_with_spaces_given_unquoted_is_joined(self):
        with tempfile.TemporaryDirectory(prefix="my catalog ") as d:
            parts = ["x"] + d.split(" ")
            self.assertEqual(R.resolve_folder(parts), d)

    def test_mode_flags_are_split_from_the_path_and_set_the_environment(self):
        rest, mode = R.split_flags(["x", "--dry-run", "D:\\Seron"])
        self.assertEqual((rest, mode), (["x", "D:\\Seron"], "dry-run"))
        self.assertEqual(R.split_flags(["x", "p"]), (["x", "p"], None))
        with self.assertRaises(SystemExit):
            R.split_flags(["x", "--dry-run", "--live", "p"])
        env = {}
        R.apply_mode("live", env)
        self.assertEqual(env, {"UNIFIED_METADATA_ENABLED": "true", "UNIFIED_METADATA_DRY_RUN": "false",
                               "UNIFIED_METADATA_ALLOW_FULL": "true"})       # --live reads every page unless the .env says otherwise
        env = {}
        R.apply_mode("dry-run", env)
        self.assertEqual(env["UNIFIED_METADATA_DRY_RUN"], "true")
        env = {"A": "1"}
        R.apply_mode(None, env)
        self.assertEqual(env, {"A": "1"})                       # no flag: .env decides, nothing is touched


if __name__ == "__main__":
    unittest.main()
