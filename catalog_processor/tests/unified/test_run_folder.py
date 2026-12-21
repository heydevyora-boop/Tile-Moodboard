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


if __name__ == "__main__":
    unittest.main()
