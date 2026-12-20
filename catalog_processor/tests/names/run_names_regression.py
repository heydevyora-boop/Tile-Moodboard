"""Batch regression runner for the product-name extraction engine.

What it does
  1. Finds each catalogue PDF (read-only) and runs ``app.product_name_backfill``
     into a NEW isolated staging directory (one directory per round; earlier
     rounds are preserved and never overwritten).
  2. Compares every record with the hash-locked golden JSON expectations.
  3. Reports missing / incorrect / duplicate / mismatched names, false
     assignments (a name given where the golden says "no reliable evidence"),
     image-to-name association errors and missing required flags.
  4. Writes per-catalogue + overall JSON and Markdown reports, an Excel review
     workbook, and appends the round to ``staging_names/rounds.json``.

Safety
  * Golden files are hash-locked (``golden/golden.lock.json``). If one changed
    since it was locked, the run is refused (expectations cannot be edited to
    inflate accuracy).
  * Max 3 correction rounds: run with ``--label baseline`` first, then
    ``--label correction`` after each code fix; a 4th correction is refused.
  * No Google Sheets / Drive / ERP / CASA access of any kind.

Usage (from catalog_processor/):
  python -m tests.names.run_names_regression --label baseline
  python -m tests.names.run_names_regression --label correction
  python -m tests.names.run_names_regression --catalogs morson_earthen --label dry
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))              # catalog_processor/
sys.path.insert(0, ROOT)

from app.product_name_backfill import find_pdf, run_catalog, sha256_file  # noqa: E402
from app.product_name_classifier import load_profile  # noqa: E402
from app.product_name_normalizer import clean_ws  # noqa: E402

GOLDEN_DIR = os.path.join(HERE, "golden")
STAGING = os.path.join(ROOT, "staging_names")
MAX_CORRECTIONS = 3
FIELDS = ("product_name", "series_name", "colour_variant", "size", "thickness", "finish")


# ------------------------------------------------------------------ helpers
def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def check_golden_lock() -> List[str]:
    lock_path = os.path.join(GOLDEN_DIR, "golden.lock.json")
    if not os.path.isfile(lock_path):
        return ["golden.lock.json is missing"]
    lock = load_json(lock_path)
    problems = []
    for name, digest in lock.items():
        p = os.path.join(GOLDEN_DIR, name)
        if not os.path.isfile(p):
            problems.append(f"{name}: golden file missing")
        elif sha256_file(p) != digest:
            problems.append(f"{name}: CONTENT CHANGED since it was locked")
    for fn in os.listdir(GOLDEN_DIR):
        if fn.endswith(".golden.json") and fn not in lock:
            problems.append(f"{fn}: not in the lock file")
    return problems


def norm(v: Optional[str]) -> Optional[str]:
    return None if v is None else clean_ws(v)


# --------------------------------------------------------------- comparison
def compare(golden: Dict[str, Any], records: List[Dict[str, Any]]) -> Dict[str, Any]:
    covered = set(golden["pages_covered"])
    by_key: Dict[Any, List[Dict[str, Any]]] = {}
    for r in records:
        by_key.setdefault((r["page"], r["record_type"], r["tile_index"]), []).append(r)
    expected_names_on_page: Dict[Any, Dict[str, int]] = {}
    for e in golden["expected"]:
        if e.get("product_name"):
            expected_names_on_page.setdefault((e["page"], e["record_type"]), {})[norm(e["product_name"])] = e["tile_index"]

    results, counts = [], {k: 0 for k in (
        "correct", "missing", "incorrect", "false_assignment", "status_mismatch", "flag_missing",
        "association_mismatch", "field_mismatch")}
    named_total = named_ok = 0
    ambiguous_total = ambiguous_ok = 0

    for e in golden["expected"]:
        key = (e["page"], e["record_type"], e["tile_index"])
        recs = by_key.get(key, [])
        problems: List[str] = []
        kind = "correct"
        if not recs:
            kind, problems = "missing", ["no record produced for this page/tile"]
        else:
            r = recs[0]
            exp_name, act_name = norm(e.get("product_name")), norm(r.get("product_name"))
            if "product_name" in e:
                if exp_name is not None:
                    named_total += 1
                else:
                    ambiguous_total += 1
                if exp_name == act_name:
                    if exp_name is not None:
                        named_ok += 1
                    else:
                        ambiguous_ok += 1
                elif exp_name is None and act_name is not None:
                    kind = "false_assignment"
                    problems.append(f"expected NO assignment, got {act_name!r}")
                elif exp_name is not None and act_name is None:
                    kind = "missing"
                    problems.append(f"expected {exp_name!r}, got no name")
                else:
                    other = expected_names_on_page.get((e["page"], e["record_type"]), {}).get(act_name)
                    if other is not None and other != e["tile_index"]:
                        kind = "association_mismatch"
                        problems.append(f"expected {exp_name!r}, got {act_name!r} which belongs to tile {other}")
                    else:
                        kind = "incorrect"
                        problems.append(f"expected {exp_name!r}, got {act_name!r}")
            for fld in FIELDS[1:]:
                if fld in e and norm(e[fld]) != norm(r.get(fld)):
                    problems.append(f"{fld}: expected {e[fld]!r}, got {r.get(fld)!r}")
                    if kind == "correct":
                        kind = "field_mismatch"
            allowed = e.get("status_in") or ([e["status"]] if "status" in e else None)
            if allowed and r["status"] not in allowed:
                problems.append(f"status {r['status']!r} not in {allowed}")
                if kind == "correct":
                    kind = "status_mismatch"
            for want in e.get("flags_contain", []):
                if not any(f.startswith(want) for f in r.get("flags", [])):
                    problems.append(f"required flag {want!r} missing (flags={r.get('flags')})")
                    if kind == "correct":
                        kind = "flag_missing"
        counts[kind] += 1
        results.append({"page": e["page"], "record_type": e["record_type"], "tile_index": e["tile_index"],
                        "result": kind, "problems": problems,
                        "expected_name": e.get("product_name"),
                        "actual_name": recs[0].get("product_name") if recs else None})

    # records present on covered pages that the golden does not mention
    expected_keys = {(e["page"], e["record_type"], e["tile_index"]) for e in golden["expected"]}
    unexpected = [{"page": r["page"], "record_type": r["record_type"], "tile_index": r["tile_index"],
                   "product_name": r.get("product_name")}
                  for r in records if r["page"] in covered and
                  (r["page"], r["record_type"], r["tile_index"]) not in expected_keys]
    # duplicates in the OUTPUT (same id twice, or same page/tile twice)
    seen, dup_ids = set(), []
    for r in records:
        k = (r["page"], r["record_type"], r["tile_index"])
        if k in seen:
            dup_ids.append(r["record_id"])
        seen.add(k)
    # same (series, name, size) produced by two different records where golden has them once
    exp_sig: Dict[Any, int] = {}
    for e in golden["expected"]:
        if e["record_type"] == "tile" and e.get("product_name"):
            sig = (e.get("series_name"), norm(e["product_name"]), e.get("size"))
            exp_sig[sig] = exp_sig.get(sig, 0) + 1
    act_sig: Dict[Any, int] = {}
    for r in records:
        if r["record_type"] == "tile" and r.get("product_name") and r["page"] in covered:
            sig = (r.get("series_name"), norm(r["product_name"]), r.get("size"))
            act_sig[sig] = act_sig.get(sig, 0) + 1
    dup_names = [{"signature": list(map(str, s)), "expected_count": exp_sig.get(s, 0), "actual_count": c}
                 for s, c in act_sig.items() if c > exp_sig.get(s, 0)]

    total = len(golden["expected"])
    return {
        "expectations": total,
        "counts": counts,
        "record_accuracy": round(counts["correct"] / total, 4) if total else None,
        "name_accuracy": round(named_ok / named_total, 4) if named_total else None,
        "named_expectations": named_total,
        "ambiguity_compliance": round(ambiguous_ok / ambiguous_total, 4) if ambiguous_total else None,
        "ambiguous_expectations": ambiguous_total,
        "unexpected_records": unexpected,
        "duplicate_record_ids": dup_ids,
        "duplicate_names_not_in_golden": dup_names,
        "results": results,
    }


# ------------------------------------------------------------------ reports
def catalogue_markdown(cid: str, stats: Dict[str, Any], cmp: Dict[str, Any]) -> str:
    c = cmp["counts"]
    lines = [f"# {cid}", "",
             f"* pages processed: {stats['pages_processed']} of {stats['pdf_pages']}",
             f"* tile records: {stats['tile_records']}   scene references: {stats['scene_records']}",
             f"* record accuracy: **{cmp['record_accuracy']}**   name accuracy: **{cmp['name_accuracy']}** "
             f"({cmp['named_expectations']} named expectations)",
             f"* ambiguity compliance (no name assigned without evidence): {cmp['ambiguity_compliance']} "
             f"({cmp['ambiguous_expectations']} expectations)", "",
             "| result | count |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in c.items()]
    lines += ["", f"unexpected records: {len(cmp['unexpected_records'])}   "
                  f"duplicate record ids: {len(cmp['duplicate_record_ids'])}   "
                  f"duplicate names not in golden: {len(cmp['duplicate_names_not_in_golden'])}", ""]
    if stats.get("ocr"):
        lines += ["## OCR", "", "```json", json.dumps(stats["ocr"], indent=1), "```", "",
                  "## Gemini fallback", "", "```json", json.dumps(stats["gemini_fallback"], indent=1), "```", ""]
    bad = [r for r in cmp["results"] if r["result"] != "correct"]
    lines += ["## Failures", ""] if bad else ["## Failures", "", "none", ""]
    for r in bad[:80]:
        lines.append(f"* p{r['page']} {r['record_type']}#{r['tile_index']} **{r['result']}** — " + "; ".join(r["problems"]))
    if len(bad) > 80:
        lines.append(f"* … {len(bad) - 80} more (see regression.json)")
    return "\n".join(lines) + "\n"


def overall_markdown(label: str, rnd: int, rows: List[Dict[str, Any]], run_dir: str) -> str:
    lines = [f"# Regression round {rnd} — {label}", "", f"run directory: `{run_dir}`", "",
             "| catalogue | expectations | correct | missing | incorrect | false assign. | status/flag/field | association | record acc. | name acc. | ambiguity |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        c = r["cmp"]["counts"]
        other = c["status_mismatch"] + c["flag_missing"] + c["field_mismatch"]
        lines.append(f"| {r['catalog_id']} | {r['cmp']['expectations']} | {c['correct']} | {c['missing']} | {c['incorrect']} | "
                     f"{c['false_assignment']} | {other} | {c['association_mismatch']} | {r['cmp']['record_accuracy']} | "
                     f"{r['cmp']['name_accuracy']} | {r['cmp']['ambiguity_compliance']} |")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------- main
def pdf_roots(cli_roots: Optional[List[str]]) -> List[str]:
    roots = list(cli_roots or [])
    roots += [r for r in os.environ.get("NAME_TEST_PDF_ROOTS", "").split(os.pathsep) if r]
    roots += ["/mnt/user-data/uploads", os.path.join(ROOT, "data")]
    return roots


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--label", default="baseline", help="baseline | correction | any other label (dry run)")
    ap.add_argument("--catalogs", help="comma separated catalog ids (default: all)")
    ap.add_argument("--roots", nargs="*", help="directories searched for the PDFs")
    ap.add_argument("--gemini", action="store_true", help="enable the Gemini fallback (needs GEMINI_API_KEY)")
    ap.add_argument("--no-workbook", action="store_true")
    ap.add_argument("--staging", default=STAGING)
    a = ap.parse_args(argv)

    problems = check_golden_lock()
    if problems:
        print("REFUSING TO RUN — golden files are not intact:", *problems, sep="\n  ")
        return 3

    os.makedirs(a.staging, exist_ok=True)
    rounds_path = os.path.join(a.staging, "rounds.json")
    history = load_json(rounds_path) if os.path.isfile(rounds_path) else {"max_corrections": MAX_CORRECTIONS, "rounds": []}
    corrections = sum(1 for r in history["rounds"] if r["label"] == "correction")
    if a.label == "correction" and corrections >= MAX_CORRECTIONS:
        print(f"REFUSING: {corrections} correction rounds already recorded (maximum {MAX_CORRECTIONS}).")
        return 4
    rnd = len(history["rounds"])
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = os.path.join(a.staging, "runs", f"round_{rnd:02d}_{a.label}_{ts}")
    os.makedirs(run_dir, exist_ok=False)

    cfg = load_json(os.path.join(HERE, "catalogs.json"))["catalogs"]
    wanted = set(a.catalogs.split(",")) if a.catalogs else None
    rows: List[Dict[str, Any]] = []
    roots = pdf_roots(a.roots)
    for item in cfg:
        cid = item["catalog_id"]
        if wanted and cid not in wanted:
            continue
        profile = load_profile(item["profile"])
        golden = load_json(os.path.join(GOLDEN_DIR, f"{cid}.golden.json"))
        pdf = find_pdf(profile["pdf_name_patterns"], roots)
        if not pdf:
            print(f"[{cid}] PDF not found under {roots}; skipped")
            continue
        if sha256_file(pdf) != golden["pdf_sha256"]:
            print(f"[{cid}] WARNING: PDF differs from the one the golden file was built from")
        pages = item.get("pages")
        print(f"[{cid}] extracting {len(pages) if pages else 'all'} pages from {os.path.basename(pdf)} ...", flush=True)
        res = run_catalog(pdf, profile, run_dir, pages=pages, use_gemini=a.gemini)
        recs = [r.to_dict() for r in res["records"]]
        if pages:   # only judge the pages that were processed
            golden = {**golden, "pages_covered": [x for x in golden["pages_covered"] if x in pages],
                      "expected": [e for e in golden["expected"] if e["page"] in pages]}
        cmp = compare(golden, recs)
        cat_dir = res["dir"]
        with open(os.path.join(cat_dir, "regression.json"), "w", encoding="utf-8") as f:
            json.dump(cmp, f, indent=1, ensure_ascii=False)
        with open(os.path.join(cat_dir, "report.md"), "w", encoding="utf-8") as f:
            f.write(catalogue_markdown(cid, res["stats"], cmp))
        rows.append({"catalog_id": cid, "cmp": cmp, "stats": res["stats"], "dir": cat_dir})
        print(f"[{cid}] record accuracy {cmp['record_accuracy']}  name accuracy {cmp['name_accuracy']}  "
              f"ambiguity {cmp['ambiguity_compliance']}  counts {cmp['counts']}")

    summary = {"round": rnd, "label": a.label, "timestamp": ts, "run_dir": run_dir,
               "catalogs": {r["catalog_id"]: {k: r["cmp"][k] for k in
                            ("expectations", "counts", "record_accuracy", "name_accuracy", "ambiguity_compliance")}
                            | {"ocr": r["stats"].get("ocr"), "gemini": r["stats"]["gemini_fallback"]}
                            for r in rows}}
    with open(os.path.join(run_dir, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=1)
    with open(os.path.join(run_dir, "summary.md"), "w", encoding="utf-8") as f:
        f.write(overall_markdown(a.label, rnd, rows, run_dir))
    history["rounds"].append({"round": rnd, "label": a.label, "timestamp": ts, "run_dir": run_dir,
                              "accuracy": {k: v["record_accuracy"] for k, v in summary["catalogs"].items()}})
    with open(rounds_path, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=1)

    if not a.no_workbook:
        from tests.names.build_review_workbook import build_workbook
        path = build_workbook(run_dir, [r["catalog_id"] for r in rows])
        print("review workbook:", path)
    print(open(os.path.join(run_dir, "summary.md")).read())
    failed = any(v for r in rows for k, v in r["cmp"]["counts"].items() if k != "correct")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
