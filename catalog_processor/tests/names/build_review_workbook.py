"""Excel review workbook: real extracted tile images next to their metadata.

Sheets: Product Gallery, Missing Product Names, Needs Verification,
Catalogue Summary, Source Mapping. Reads only the staging run directory
(records.json / stats.json / regression.json) and writes
``<run_dir>/review_workbook.xlsx``. Nothing is sent anywhere.

Usage: python -m tests.names.build_review_workbook <run_dir>
"""

from __future__ import annotations

import io
import json
import os
import sys
from typing import Any, Dict, List, Optional

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
from openpyxl.utils import get_column_letter
from PIL import Image

HEADER_FILL = PatternFill("solid", fgColor="1F3A5F")
HEADER_FONT = Font(bold=True, color="FFFFFF")
STATUS_FILL = {
    "verified": PatternFill("solid", fgColor="D9EAD3"),
    "structural": PatternFill("solid", fgColor="FFF2CC"),
    "needs_review": PatternFill("solid", fgColor="FCE5CD"),
    "missing_name": PatternFill("solid", fgColor="F4CCCC"),
}
STATUS_LABEL = {
    "verified": "Verified (printed next to this tile)",
    "structural": "Structural inference (check)",
    "needs_review": "Needs review",
    "missing_name": "Missing name",
}
THIN = Side(style="thin", color="BBBBBB")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
WRAP = Alignment(wrap_text=True, vertical="top")
THUMB = 150          # px, longest side of an embedded thumbnail


def _load_catalog(run_dir: str, cid: str, pages: Optional[set] = None) -> Dict[str, Any]:
    base = os.path.join(run_dir, cid)
    with open(os.path.join(base, "records.json"), encoding="utf-8") as f:
        rec = json.load(f)
    with open(os.path.join(base, "stats.json"), encoding="utf-8") as f:
        stats = json.load(f)
    reg_path = os.path.join(base, "regression.json")
    reg = json.load(open(reg_path, encoding="utf-8")) if os.path.isfile(reg_path) else None
    records = rec["records"]
    if pages:
        from tests.names.run_names_regression import compare, load_json, GOLDEN_DIR
        records = [r for r in records if r["page"] in pages]
        g = load_json(os.path.join(GOLDEN_DIR, f"{cid}.golden.json"))
        g = {**g, "pages_covered": [p for p in g["pages_covered"] if p in pages],
             "expected": [e for e in g["expected"] if e["page"] in pages]}
        reg = compare(g, records)
        tiles = [r for r in records if r["record_type"] == "tile"]
        stats = {**stats, "pages_processed": len(pages), "tile_records": len(tiles),
                 "scene_records": len(records) - len(tiles),
                 "tile_status": {k: sum(1 for r in tiles if r["status"] == k) for k in {r["status"] for r in tiles}},
                 "tile_method": {k: sum(1 for r in tiles if r["method"] == k) for k in {r["method"] for r in tiles}},
                 "flagged_records": sum(1 for r in records if r["flags"])}
    return {"cid": cid, "base": base, "pdf": rec["pdf_name"], "records": records, "stats": stats, "reg": reg}


def _thumb(base: str, rel: Optional[str], size: int = THUMB):
    if not rel:
        return None
    path = os.path.join(base, rel)
    if not os.path.isfile(path):
        return None
    try:
        img = Image.open(path).convert("RGB")
        img.thumbnail((size, size))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=82)
        buf.seek(0)
        x = XLImage(buf)
        x.width, x.height = img.width, img.height
        return x
    except Exception:
        return None


def _header(ws, headers: List[str], widths: List[float]) -> None:
    ws.append(headers)
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
        c = ws.cell(row=1, column=i)
        c.fill, c.font, c.alignment, c.border = HEADER_FILL, HEADER_FONT, Alignment(wrap_text=True, vertical="center"), BORDER
    ws.row_dimensions[1].height = 32
    ws.freeze_panes = "B2"


def _place(ws, row: int, col: int, img, row_px: int) -> None:
    if img is None:
        ws.cell(row=row, column=col, value="(no image)")
        return
    ws.add_image(img, f"{get_column_letter(col)}{row}")
    ws.row_dimensions[row].height = max(ws.row_dimensions[row].height or 15, row_px * 0.75 + 6)


def _style_row(ws, row: int, ncols: int, status: Optional[str] = None, status_col: Optional[int] = None) -> None:
    for c in range(2, ncols + 1):
        cell = ws.cell(row=row, column=c)
        cell.alignment, cell.border = WRAP, BORDER
    ws.cell(row=row, column=1).border = BORDER
    if status and status_col:
        ws.cell(row=row, column=status_col).fill = STATUS_FILL.get(status, PatternFill())


def _collection_source(r: Dict[str, Any]) -> Optional[str]:
    """Printed text and page that support the collection; empty when none is printed."""
    if not r.get("collection"):
        return None
    raw = r.get("collection_raw")
    page = r.get("collection_source_page")
    if not raw and page is None:
        return None
    return f'"{raw}" (p.{page})' if page is not None else f'"{raw}"'


def _conf(r: Dict[str, Any]) -> Optional[float]:
    return round(r["confidence"], 3) if r.get("confidence") is not None else None


def _reason(r: Dict[str, Any]) -> str:
    bits = []
    if r["status"] != "verified":
        bits.append(STATUS_LABEL.get(r["status"], r["status"]))
    if r.get("evidence") and r["status"] != "verified":
        bits.append(r["evidence"])
    flags = r.get("flags") or []
    if flags:
        bits.append("flags: " + ", ".join(flags))
    if r.get("candidate_names"):
        bits.append("caption candidates (NOT assigned): " + " | ".join(r["candidate_names"]))
    return " — ".join(bits)


def build_workbook(run_dir: str, catalog_ids: List[str], out_name: str = "review_workbook.xlsx",
                   page_filter: Optional[Dict[str, set]] = None) -> str:
    cats = [_load_catalog(run_dir, c, (page_filter or {}).get(c)) for c in catalog_ids]
    wb = Workbook()

    # ------------------------------------------------------------ gallery
    ws = wb.active
    ws.title = "Product Gallery"
    gh = ["Tile image", "Product name", "Series name", "Brand", "Collection", "Colour / variant", "Size",
          "Thickness", "Finish", "Original PDF", "Page", "Extraction method", "Confidence", "Verification status", "Flags / notes",
          "Catalogue name", "Collection source (printed text, page)"]
    _header(ws, gh, [24, 26, 18, 10, 16, 20, 13, 10, 18, 30, 6, 12, 10, 24, 46, 28, 40])
    n_gallery = 0
    for c in cats:
        for r in c["records"]:
            if r["record_type"] != "tile":
                continue
            row = ws.max_row + 1
            ws.append([None, r.get("product_name"), r.get("series_name"), r.get("brand"), r.get("collection"),
                       r.get("colour_variant"), r.get("size"), r.get("thickness"), r.get("finish"), c["pdf"],
                       r["page"], r.get("method"), _conf(r), STATUS_LABEL.get(r["status"], r["status"]),
                       "; ".join(r.get("flags") or []), r.get("catalogue_name"), _collection_source(r)])
            img = _thumb(c["base"], r.get("image_file"))
            _place(ws, row, 1, img, img.height if img else 20)
            _style_row(ws, row, len(gh), r["status"], 14)
            n_gallery += 1
    ws.auto_filter.ref = f"A1:{get_column_letter(len(gh))}{max(ws.max_row, 2)}"

    # --------------------------------------------------- missing names
    wm = wb.create_sheet("Missing Product Names")
    mh = ["Tile image", "Series name", "Colour / variant", "Size", "Original PDF", "Page", "Tile # on page",
          "Why missing / evidence", "Caption candidates (hints only, NOT assigned)", "Extraction method", "Confidence", "Record id"]
    _header(wm, mh, [24, 18, 18, 13, 30, 6, 9, 60, 36, 12, 10, 28])
    for c in cats:
        for r in c["records"]:
            if r["record_type"] != "tile" or r.get("product_name"):
                continue
            row = wm.max_row + 1
            wm.append([None, r.get("series_name"), r.get("colour_variant"), r.get("size"), c["pdf"], r["page"],
                       r.get("tile_index"), _reason(r) or r.get("evidence"), " | ".join(r.get("candidate_names") or []),
                       r.get("method"), _conf(r), r["record_id"]])
            img = _thumb(c["base"], r.get("image_file"))
            _place(wm, row, 1, img, img.height if img else 20)
            _style_row(wm, row, len(mh), r["status"], None)
    if wm.max_row == 1:
        wm.append(["", "No tile without a product name in this run."])
    wm.auto_filter.ref = f"A1:{get_column_letter(len(mh))}{max(wm.max_row, 2)}"

    # ----------------------------------------------- needs verification
    wv = wb.create_sheet("Needs Verification")
    vh = ["Tile image", "Product name", "Series name", "Colour / variant", "Size", "Original PDF", "Page", "Tile # on page",
          "Status", "Why it needs a human look", "Extraction method", "Confidence", "Record id"]
    _header(wv, vh, [24, 26, 18, 20, 13, 30, 6, 9, 22, 70, 12, 10, 28])
    for c in cats:
        for r in c["records"]:
            if r["record_type"] != "tile":
                continue
            if r["status"] == "verified" and not r.get("flags"):
                continue
            row = wv.max_row + 1
            wv.append([None, r.get("product_name"), r.get("series_name"), r.get("colour_variant"), r.get("size"),
                       c["pdf"], r["page"], r.get("tile_index"), STATUS_LABEL.get(r["status"], r["status"]),
                       _reason(r), r.get("method"), _conf(r), r["record_id"]])
            img = _thumb(c["base"], r.get("image_file"))
            _place(wv, row, 1, img, img.height if img else 20)
            _style_row(wv, row, len(vh), r["status"], 9)
    if wv.max_row == 1:
        wv.append(["", "Nothing needs verification in this run."])
    wv.auto_filter.ref = f"A1:{get_column_letter(len(vh))}{max(wv.max_row, 2)}"

    # --------------------------------------------------------- summary
    wsu = wb.create_sheet("Catalogue Summary")
    sh = ["Catalogue", "PDF", "Pages processed / total", "Tile records", "Scene references", "Verified", "Structural",
          "Needs review", "Missing name", "Flagged records", "Method: Text", "Method: OCR", "Method: Gemini",
          "Golden expectations", "Record accuracy", "Name accuracy", "Ambiguity compliance",
          "Missing", "Incorrect", "False assignment", "Association mismatch", "Status/flag/field mismatch"]
    _header(wsu, sh, [24, 34, 14, 9, 10, 9, 10, 9, 9, 9, 9, 9, 9, 11, 10, 10, 11, 8, 9, 10, 11, 12])
    for c in cats:
        st, reg = c["stats"], c["reg"]
        ts, tm = st["tile_status"], st["tile_method"]
        cnt = reg["counts"] if reg else {}
        wsu.append([c["cid"], c["pdf"], f"{st['pages_processed']} / {st['pdf_pages']}", st["tile_records"],
                    st["scene_records"], ts.get("verified", 0), ts.get("structural", 0), ts.get("needs_review", 0),
                    ts.get("missing_name", 0), st["flagged_records"], tm.get("Text", 0), tm.get("OCR", 0), tm.get("Gemini", 0),
                    reg["expectations"] if reg else None, reg["record_accuracy"] if reg else None,
                    reg["name_accuracy"] if reg else None, reg["ambiguity_compliance"] if reg else None,
                    cnt.get("missing"), cnt.get("incorrect"), cnt.get("false_assignment"), cnt.get("association_mismatch"),
                    (cnt.get("status_mismatch", 0) + cnt.get("flag_missing", 0) + cnt.get("field_mismatch", 0)) if reg else None])
        for col in range(1, len(sh) + 1):
            wsu.cell(row=wsu.max_row, column=col).border = BORDER
            wsu.cell(row=wsu.max_row, column=col).alignment = WRAP
    wsu.append([])
    wsu.append(["OCR / Gemini fallback statistics"])
    wsu.cell(row=wsu.max_row, column=1).font = Font(bold=True)
    wsu.append(["Catalogue", "OCR crops", "Accepted by OCR", "Low confidence", "Implausible", "Sent to Gemini fallback",
                "Mean OCR confidence", "Min OCR confidence", "Gemini called", "Gemini answered", "Gemini unavailable", "Gemini errors"])
    for col in range(1, 13):
        wsu.cell(row=wsu.max_row, column=col).font = HEADER_FONT
        wsu.cell(row=wsu.max_row, column=col).fill = HEADER_FILL
        wsu.cell(row=wsu.max_row, column=col).alignment = Alignment(wrap_text=True)
    for c in cats:
        o, g = c["stats"].get("ocr"), c["stats"]["gemini_fallback"]
        if o:
            wsu.append([c["cid"], o["crops"], o["accepted_by_ocr"], o["low_confidence"], o["implausible"],
                        o["sent_to_gemini_fallback"], o["mean_confidence"], o["min_confidence"],
                        g["called"], g["answered"], g["unavailable"], g["errors"]])
    wsu.append([])
    wsu.append(["Legend: Verified = name printed directly next to this tile. Structural = one caption covers several tiles and "
                "an independent count agrees (check). Needs review = no reliable evidence / low confidence. Missing = no name found."])
    wsu.cell(row=wsu.max_row, column=1).alignment = Alignment(wrap_text=False)

    # ------------------------------------------------- source mapping
    wsm = wb.create_sheet("Source Mapping")
    mh2 = ["Image", "Record id", "Record type", "Original PDF", "Page", "Tile # on page", "Tile / scene rectangle on page (pt)",
           "Image source", "Image note", "Product name (as extracted)", "Name printed as (raw)", "Name evidence rectangle (pt)",
           "How the name was tied to this image", "Method", "Confidence", "Status", "Extracted image file (staging)"]
    _header(wsm, mh2, [22, 28, 14, 28, 6, 8, 22, 12, 22, 24, 24, 22, 60, 9, 9, 18, 40])
    for c in cats:
        for r in c["records"]:
            row = wsm.max_row + 1
            raw = (r.get("raw_text") or {}).get("product_name") or (r.get("raw_text") or {}).get("label")
            ev = r.get("evidence_bboxes", {})
            wsm.append([None, r["record_id"], "tile" if r["record_type"] == "tile" else "scene (not a tile)", c["pdf"],
                        r["page"], r.get("tile_index"), str(r.get("bbox")), r.get("image_source"), r.get("image_note"),
                        r.get("product_name"), raw, str(ev.get("name") or ev.get("label_strip") or ""),
                        r.get("evidence"), r.get("method"), _conf(r), STATUS_LABEL.get(r["status"], r["status"]),
                        os.path.join(c["base"], r["image_file"]) if r.get("image_file") else None])
            img = _thumb(c["base"], r.get("image_file"), 110)
            _place(wsm, row, 1, img, img.height if img else 20)
            _style_row(wsm, row, len(mh2), r["status"], 16)
    wsm.auto_filter.ref = f"A1:{get_column_letter(len(mh2))}{max(wsm.max_row, 2)}"

    for sheet in wb.worksheets:
        sheet.sheet_view.zoomScale = 90
    out = os.path.join(run_dir, out_name)
    wb.save(out)
    return out


# =========================================================================
# Unified catalogue workbook (the 12 approved product fields + the real tile
# image). Deliberately EXCLUDES: other printed specifications, original PDF
# file name, image path / reference, extraction status, verification status,
# confidence and source evidence. Nothing is guessed: a value the source does
# not provide stays empty.
# =========================================================================
UNIFIED_COLUMNS = [
    "Brand Name", "Product Name", "Catalogue Name", "Collection / Sub-collection", "Series",
    "Tile Size / Dimensions", "Thickness", "Finish", "Colour / Variant", "Product Code / SKU",
    "Original PDF Page Number", "Actual Extracted Tile Image",
]
UNIFIED_FIELD_KEYS = ["brand", "product_name", "catalogue_name", "collection", "series", "size", "thickness",
                      "finish", "colour_variant", "product_code", "page"]
# Row identity (image_index) stays in the row dicts for mapping / tests but is NOT a workbook column.


def apply_skus(rows: List[Dict[str, Any]], existing=None) -> Dict[str, Any]:
    """Fill `product_code` (shown as "Product Code / SKU") with the generated SKU.

    The original extracted product code, if any, is kept in `product_code_extracted` and is
    never overwritten. A row whose SKU cannot be generated (missing field, unmapped colour or
    finish, collision) keeps an EMPTY SKU cell; the reason is in the returned report only.
    """
    from app.unified_sku import assign_skus
    results, report = assign_skus(rows, existing=existing)
    for row, res in zip(rows, results):
        row["product_code_extracted"] = row.get("product_code")
        row["product_code"] = res.sku
        row["_sku_status"] = res.status
        row["_sku_issues"] = res.issues
    report["row_results"] = [r.to_dict() for r in results]
    return report


def rows_from_name_run(run_dir: str, catalog_ids: Optional[List[str]] = None,
                       page_filter: Optional[Dict[str, set]] = None) -> List[Dict[str, Any]]:
    """Rows from name-module output (records.json). Tiles only; scenes are not tiles.

    A name is shown only when the module assigned one: needs_review / missing
    records keep an empty Product Name (their caption candidates are not exported).
    """
    ids = catalog_ids or sorted(d for d in os.listdir(run_dir) if os.path.isfile(os.path.join(run_dir, d, "records.json")))
    rows = []
    for cid in ids:
        c = _load_catalog(run_dir, cid, (page_filter or {}).get(cid))
        for r in c["records"]:
            if r["record_type"] != "tile":
                continue
            rows.append({
                "brand": r.get("brand"), "product_name": r.get("product_name"),
                "catalogue_name": r.get("catalogue_name"), "collection": r.get("collection"),
                "series": r.get("series_name"), "size": r.get("size"), "thickness": r.get("thickness"),
                "finish": r.get("finish"), "colour_variant": r.get("colour_variant"),
                "product_code": r.get("product_code"), "page": r["page"], "image_index": r.get("tile_index"),
                "_image": os.path.join(c["base"], r["image_file"]) if r.get("image_file") else None})
    apply_skus(rows)
    return rows


def rows_from_unified_run(run_dir: str) -> List[Dict[str, Any]]:
    """Rows from a unified.json run (extractor images). Tiles and unmatched images; scenes excluded."""
    with open(os.path.join(run_dir, "unified.json"), encoding="utf-8") as f:
        data = json.load(f)
    rows = []
    for r in data["records"]:
        if r.get("record_type") == "scene_reference":
            continue
        rows.append({
            "brand": r.get("brand"), "product_name": r.get("product_name"), "catalogue_name": r.get("catalogue_name"),
            "collection": r.get("collection"), "series": r.get("series_name"), "size": r.get("size"),
            "thickness": r.get("thickness"), "finish": r.get("finish"), "colour_variant": r.get("colour_variant"),
            "product_code": r.get("product_code"), "page": r["original_page"], "image_index": r["image_index"],
            "_image": os.path.join(run_dir, "extractor_images", r["image_file"]) if r.get("image_file") else None})
    apply_skus(rows)
    return rows


def build_unified_workbook(rows: List[Dict[str, Any]], out_path: str) -> str:
    """One sheet, exactly the 12 approved columns, real tile images. Never overwrites."""
    if os.path.exists(out_path):
        raise FileExistsError(f"refusing to overwrite: {out_path}")
    wb = Workbook()
    ws = wb.active
    ws.title = "Unified Catalogue"
    _header(ws, UNIFIED_COLUMNS, [14, 28, 26, 24, 18, 14, 10, 20, 18, 26, 10, 26])
    ws.freeze_panes = "B2"
    for r in rows:
        row = ws.max_row + 1
        ws.append([r.get(k) for k in UNIFIED_FIELD_KEYS] + [None])
        path = r.get("_image")
        img = None
        if path and os.path.isfile(path):
            try:
                im = Image.open(path).convert("RGB")
                im.thumbnail((THUMB, THUMB))
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=82)
                buf.seek(0)
                img = XLImage(buf)
                img.width, img.height = im.width, im.height
            except Exception:
                img = None
        col = len(UNIFIED_COLUMNS)
        if img is not None:
            ws.add_image(img, f"{get_column_letter(col)}{row}")
            ws.row_dimensions[row].height = max(img.height * 0.75 + 6, 20)
        else:
            ws.cell(row=row, column=col, value="(no image)")
        for c in range(1, col + 1):
            ws.cell(row=row, column=c).alignment, ws.cell(row=row, column=c).border = WRAP, BORDER
    ws.auto_filter.ref = f"A1:{get_column_letter(len(UNIFIED_COLUMNS))}{max(ws.max_row, 2)}"
    wb.save(out_path)
    return out_path


if __name__ == "__main__":
    run = sys.argv[1]
    cids = sorted(d for d in os.listdir(run) if os.path.isfile(os.path.join(run, d, "records.json")))
    print(build_workbook(run, cids))
