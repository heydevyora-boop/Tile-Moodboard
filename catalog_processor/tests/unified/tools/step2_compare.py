"""Step 2: compare name-module output BEFORE vs AFTER the catalogue/collection change.

Every field must be identical except the intended ones. Reports each difference.
Usage: python -m tests.unified.tools.step2_compare <before_dir> <after_dir> <out_json>
"""
import json
import os
import sys

NEW_KEYS = {"catalogue_name", "collection_raw", "collection_source_page", "product_code"}   # added in Step 2
CHANGED_KEYS = {"collection"}                                                              # meaning changed on purpose


def _load(base, cid):
    with open(os.path.join(base, cid, "records.json"), encoding="utf-8") as f:
        return {r["record_id"]: r for r in json.load(f)["records"]}


def compare_dirs(before, after):
    out = {}
    for cid in sorted(os.listdir(after)):
        if not os.path.isdir(os.path.join(after, cid)):
            continue
        b, a = _load(before, cid), _load(after, cid)
        res = {"records_before": len(b), "records_after": len(a), "only_before": sorted(set(b) - set(a)),
               "only_after": sorted(set(a) - set(b)), "unchanged_fields_identical": True, "diffs": [],
               "collection_before": sorted({r.get("collection") for r in b.values()} - {None}),
               "collection_after": sorted({r.get("collection") for r in a.values()} - {None}),
               "catalogue_name_after": sorted({r.get("catalogue_name") for r in a.values()} - {None})}
        for rid in sorted(set(b) & set(a)):
            rb, ra = b[rid], a[rid]
            for k in sorted(set(rb) | set(ra)):
                if k in NEW_KEYS or k in CHANGED_KEYS:
                    continue
                vb, va = rb.get(k), ra.get(k)
                if k == "raw_text":
                    vb = {x: y for x, y in (vb or {}).items() if x != "collection"}
                    va = {x: y for x, y in (va or {}).items() if x != "collection"}
                if k == "extra":
                    vb = {x: y for x, y in (vb or {}).items() if x != "collection_note"}
                    va = {x: y for x, y in (va or {}).items() if x != "collection_note"}
                if k == "flags":
                    va = [f for f in (va or []) if f != "ligature_repaired:collection"]
                if vb != va:
                    res["unchanged_fields_identical"] = False
                    res["diffs"].append({"record": rid, "field": k, "before": vb, "after": va})
        out[cid] = res
    return out


if __name__ == "__main__":
    r = compare_dirs(sys.argv[1], sys.argv[2])
    with open(sys.argv[3], "w", encoding="utf-8") as f:
        json.dump(r, f, indent=1)
    print(json.dumps({c: {k: v for k, v in x.items() if k != "diffs"} | {"n_diffs": len(x["diffs"])}
                      for c, x in r.items()}, indent=1))
