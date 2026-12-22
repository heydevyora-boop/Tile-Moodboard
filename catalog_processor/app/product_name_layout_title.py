"""Resolver ``layout_title``: one product per page, its name printed as a large title, its size / thickness / finish printed under
small labels (the Seron 120x180 slab catalogues and the Shape Touch catalogues).

Everything is read from the page's own text and positions; nothing is guessed:
  * name      = the span(s) in the profile's ``title.size`` range (optionally above ``title.max_y``), printed spelling kept;
  * size / thickness / finish / body type = the value printed directly BELOW the matching label, in the same column;
  * the page's pictures (big enough, not duplicates of each other) each get a record carrying the same name -- the largest is
    ``verified``, the others ``structural`` (one title covers several pictures), exactly the meaning of that status.
A field whose label or value is not on the page stays empty. Records are tied to pictures by the page + bbox join like every
other resolver."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from app.product_name_classifier import PageClass
from app.product_name_layout import (ImageGroup, PageModel, Span, join_spans_reading_order, select_tile_groups)
from app.product_name_normalizer import clean_ws, normalize_size
from app.product_name_schema import (METHOD_TEXT, NameRecord, STATUS_MISSING, STATUS_STRUCTURAL, STATUS_VERIFIED)


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def distinct_tiles(tiles: List[ImageGroup], max_iou: float) -> List[ImageGroup]:
    """Largest first; a picture drawn twice (a mask over its own copy) counts once."""
    out: List[ImageGroup] = []
    for t in sorted(tiles, key=lambda g: -((g.bbox[2] - g.bbox[0]) * (g.bbox[3] - g.bbox[1]))):
        if all(_iou(t.bbox, o.bbox) <= max_iou for o in out):
            out.append(t)
    return out


def label_value(model: PageModel, label_res: List[str], max_dx: float, max_dy: float) -> Tuple[Optional[Span], Optional[Span]]:
    """-> (label span, the value span directly under it in the same column) or (None, None)."""
    rx = [re.compile(rf"^\s*(?:{p})\s*:?\s*$", re.I) for p in label_res]
    for lab in sorted(model.spans, key=lambda s: (s.y0, s.x0)):
        if not any(r.match(lab.text) for r in rx):
            continue
        mid = (lab.y0 + lab.y1) / 2

        def centre_below(s: Span) -> float:        # centres, not box edges: boxes of two lines may overlap by a point or two
            return (s.y0 + s.y1) / 2 - mid
        below = [s for s in model.spans
                 if s is not lab and s.text.strip() and abs(s.x0 - lab.x0) <= max_dx and s.size >= lab.size - 0.5
                 and 0.6 * lab.size <= centre_below(s) and s.y0 - lab.y1 <= max_dy]
        if below:
            return lab, min(below, key=lambda s: (centre_below(s), abs(s.x0 - lab.x0)))
    return None, None


def resolve_layout_title(ctx, doc, page, model: PageModel, pc: PageClass) -> Tuple[List[NameRecord], Dict]:
    from app.product_name_resolver import (_attach_tile_image, _bbox_union, _finalize_name, _new_record)
    prof: Dict[str, Any] = ctx.profile
    tcfg = prof.get("tile", {})
    lo, hi = prof["title"]["size"]
    max_y = prof["title"].get("max_y")
    title = [s for s in model.spans if lo <= s.size <= hi and (max_y is None or s.y0 <= max_y) and s.text.strip()]
    name = clean_ws(join_spans_reading_order(title))
    tiles = distinct_tiles(select_tile_groups(model, tcfg.get("min_px", 200), tcfg.get("min_pt", 60),
                                              tcfg.get("max_area_frac", 0.9)), tcfg.get("dedupe_iou", 0.85))
    notes: Dict[str, Any] = {}
    if not tiles:
        return [], {"warning": "a product title is printed but no picture of tile size is on the page"}
    if not name:
        return [], {"warning": "pictures on a page classified as product but no title text"}

    max_dx, max_dy = prof.get("label_max_dx", 30), prof.get("label_max_dy", 40)
    found: Dict[str, Tuple[Span, str]] = {}
    for key, labels in prof.get("labels", {}).items():
        _lab, val = label_value(model, labels, max_dx, max_dy)
        if val is not None:
            found[key] = (val, val.text.strip())

    records: List[NameRecord] = []
    for i, t in enumerate(tiles):
        rec = _new_record(ctx, model.page_no, i)
        _attach_tile_image(ctx, doc, rec, t)
        rec.product_name = _finalize_name(rec, "product_name", name)
        rec.method = METHOD_TEXT
        rec.evidence_bboxes["name"] = _bbox_union(title) or []
        if "size" in found:
            rec.size = normalize_size(found["size"][1]) or None
            rec.raw_text["size"] = found["size"][1]
            rec.evidence_bboxes["size"] = [round(v, 1) for v in found["size"][0].bbox]
        if "thickness" in found:
            m = re.search(r"(\d+(?:\.\d+)?)\s*mm", found["thickness"][1], re.I)
            if m:
                rec.thickness = f"{m.group(1)}mm"
                rec.raw_text["thickness"] = found["thickness"][1]
        if "finish" in found:
            rec.finish = clean_ws(found["finish"][1])
            rec.raw_text["finish"] = found["finish"][1]
        if "body_type" in found:
            rec.extra["body_type"] = clean_ws(found["body_type"][1])
        if i == 0:
            rec.status, rec.confidence = STATUS_VERIFIED, 0.97
            rec.evidence = f"title printed at {lo:g}-{hi:g}pt on this page; labelled size/thickness/finish read from the same page"
        else:
            rec.status, rec.confidence = STATUS_STRUCTURAL, 0.85
            rec.add_flag("secondary_picture_of_page_title")
            rec.evidence = "one page title covers this picture and the main picture of the page"
        records.append(rec)
    if len(tiles) > 1:
        notes["pictures"] = len(tiles)
    return records, notes
