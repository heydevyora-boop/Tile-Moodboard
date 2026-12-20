"""Step 2 helper: run the existing name modules on the approved scoped pages of
the 4 reference catalogues and compare with the hash-locked golden files.

Usage: python -m tests.unified.tools.step2_snapshot <out_dir>
Never touches rounds.json (the correction-round counter) and never edits golden.
"""
import json
import os
import sys

from app.product_name_backfill import find_pdf, run_catalog
from tests.names.run_names_regression import GOLDEN_DIR, compare, load_json

HERE = os.path.dirname(os.path.abspath(__file__))
CATALOGS = os.path.join(HERE, "..", "..", "names", "catalogs.json")
PROFILES = os.path.join(HERE, "..", "..", "..", "config", "name_profiles")
ROOTS = ["/mnt/user-data/uploads"]


def snapshot(out_dir: str) -> dict:
    cfg = json.load(open(CATALOGS, encoding="utf-8"))["catalogs"]
    summary = {}
    for c in cfg:
        prof = load_json(os.path.join(PROFILES, c["catalog_id"] + ".json"))
        pdf = find_pdf(prof["pdf_name_patterns"], [r for r in (ROOTS + ["/mnt/user-data"])])
        res = run_catalog(pdf, prof, out_dir, pages=c["pages"], use_gemini=False)
        g = load_json(os.path.join(GOLDEN_DIR, f"{c['catalog_id']}.golden.json"))
        pages = set(c["pages"])
        g = {**g, "pages_covered": [p for p in g["pages_covered"] if p in pages],
             "expected": [e for e in g["expected"] if e["page"] in pages]}
        reg = compare(g, [r.to_dict() for r in res["records"]])
        with open(os.path.join(res["dir"], "regression.json"), "w", encoding="utf-8") as f:
            json.dump(reg, f, indent=1)
        summary[c["catalog_id"]] = {"pages": c["pages"], "records": len(res["records"]), "regression": reg["counts"]}
    with open(os.path.join(out_dir, "snapshot_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=1)
    return summary


if __name__ == "__main__":
    print(json.dumps(snapshot(sys.argv[1]), indent=1))
