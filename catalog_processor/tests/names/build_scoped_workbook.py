"""Build the combined review workbook for the approved initial scope
(3-5 pages PER catalogue) from an EXISTING run directory. No extraction is
repeated: records and tile images already in the run are only filtered.

Usage: python -m tests.names.build_scoped_workbook <run_dir>
"""
import json, os, sys
from tests.names.build_review_workbook import build_workbook

HERE = os.path.dirname(os.path.abspath(__file__))

if __name__ == "__main__":
    run = sys.argv[1]
    cfg = json.load(open(os.path.join(HERE, "catalogs.json")))["catalogs"]
    flt = {c["catalog_id"]: set(c["pages"]) for c in cfg}
    print(build_workbook(run, [c["catalog_id"] for c in cfg], "review_workbook_initial_scope.xlsx", flt))
