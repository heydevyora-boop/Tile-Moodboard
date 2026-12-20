"""Step 0: record the EXISTING extractor's output as a baseline.

Calls app.image_extractor.extract_pdf_images exactly as it is (read-only use;
that module is never edited) on a PDF and records, per extracted image:
original page, image_index, xref, pixel size, extension and SHA-256 of the
written file, plus the pages the extractor skipped (parsed from its own stdout).

Usage: python -m tests.unified.tools.extractor_baseline <pdf> <out_dir>
out_dir must not exist (nothing is ever overwritten).
"""
import contextlib
import hashlib
import io
import json
import os
import re
import sys

import pymupdf

from app.image_extractor import extract_pdf_images


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run_baseline(pdf_path: str, out_dir: str) -> dict:
    if os.path.exists(out_dir):
        raise FileExistsError(f"refusing to overwrite: {out_dir}")
    doc = pymupdf.open(pdf_path)
    total = len(doc)
    doc.close()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        records = extract_pdf_images(pdf_path, os.path.join(out_dir, "images"))
    skipped = sorted(int(m.group(1)) for m in re.finditer(r"Skipping page (\d+):", buf.getvalue()))
    images = []
    for r in records:
        images.append({
            "page": r["page"], "pages": r["pages"], "image_index": r["image_index"], "xref": r["xref"],
            "width": r["width"], "height": r["height"], "extension": r["extension"],
            "file": os.path.basename(r["path"]), "sha256": sha256_file(r["path"]),
            "size_bytes": os.path.getsize(r["path"]),
        })
    per_page = {}
    for i in images:
        per_page[i["page"]] = per_page.get(i["page"], 0) + 1
    result = {
        "pdf": os.path.basename(pdf_path), "pdf_pages": total, "pages_processed_by_extractor": total,
        "skipped_pages": skipped, "image_count": len(images), "images_per_page": per_page,
        "unique_sha256": len({i["sha256"] for i in images}), "images": images,
        "extractor_stdout": buf.getvalue(),
    }
    with open(os.path.join(out_dir, "baseline.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    return result


if __name__ == "__main__":
    res = run_baseline(sys.argv[1], sys.argv[2])
    print(json.dumps({k: v for k, v in res.items() if k not in ("images", "extractor_stdout")}, indent=1))
