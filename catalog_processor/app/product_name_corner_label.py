"""Resolver `corner_label`: the product name is printed in a CORNER of the page and the tile size along an edge.

The owner marked this layout for us on three Grafite Ceramics catalogues (see tests/names/REFERENCE_CATALOGUES.md):

    +---------------------------------------+----------------+
    |                                       | Grafite   Rock |   <- name, right corner, 1-2 lines
    |            room scene                 |        Olive   |
    |                                       |  +----------+  |
    |                                       |  |  tile    |  |
    |                                       |  +----------+  |
    |                                       |  +---+ +---+   |
    |                                       |  |   | |   |   |
    |                                       | 1200x1800mm  Frost   <- size, bottom edge; finish beside it
    +---------------------------------------+----------------+

It is a very common tile-catalogue layout, so the regions are profile data, not code: a profile gives each field's
region as fractions of the page and this module reads it, from the text layer when the PDF has one and by OCR
(with the usual Gemini label fallback) when it does not.

Both of the owner's compulsory fields come from here: every tile picture on the page gets the page's printed
product name AND the printed size. Nothing is invented -- a region that prints nothing leaves its field empty.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.product_name_caption_panels import _frac_box, _ocr
from app.product_name_classifier import PageClass
from app.product_name_layout import PageModel, select_tile_groups
from app.product_name_normalizer import clean_ws
from app.product_name_schema import (METHOD_GEMINI, NameRecord, STATUS_MISSING, STATUS_NEEDS_REVIEW,
                                     STATUS_VERIFIED)
from app.product_name_ocr import plausible_name

SIZE_RE = re.compile(r"(\d{3,4})\s*[xX\u00d7*]\s*(\d{3,4})\s*(mm|cm)?", re.I)
# words printed in a name corner that are the brand's own furniture, never the product's name
FURNITURE = {"grafite", "ceramics", "live", "photo", "taphere", "tap", "here", "series", "collection"}


def _norm_size(text: Optional[str]) -> Optional[Dict[str, str]]:
    """'1200x1800mm' / '1200 X 1800' -> {'size': '1200x1800mm', 'raw': <as printed>}; None when nothing size-like."""
    m = SIZE_RE.search(str(text or ""))
    if not m:
        return None
    w, h, unit = int(m.group(1)), int(m.group(2)), (m.group(3) or "mm").lower()
    if unit == "cm":                                  # catalogues print both; the sheet keeps mm
        w, h = w * 10, h * 10
    return {"size": f"{w}x{h}mm", "raw": clean_ws(str(text))}


def _region_text(ctx, page, model: PageModel, region: Sequence[float], kind: str,
                 plausible, psms=(7, 6)) -> Dict[str, Any]:
    """The text printed in one region: the text layer when this PDF has one, otherwise OCR/Gemini."""
    box = _frac_box(model, region)
    spans = [s for s in model.spans_in(*box) if s.text.strip()]
    if spans:                                          # a real text layer: exact, free, and never invented
        lines: List[Tuple[float, float, str]] = [(round(s.y0, 1), s.x0, s.text.strip()) for s in spans]
        lines.sort()
        text = clean_ws(" ".join(t for _y, _x, t in lines))
        return {"text": text or None, "confidence": 1.0, "method": "Text", "flags": [],
                "accepted": bool(text), "ocr_text": text or None}
    return _ocr(ctx, page, box, kind, plausible, psms=psms)


def _name_from_corner(text: Optional[str]) -> Optional[str]:
    """Drop the brand furniture the corner shares with the name ('Grafite ceramics Rock Olive' -> 'Rock Olive')."""
    words = [w for w in re.split(r"\s+", clean_ws(str(text or ""))) if w]
    kept = [w for w in words if re.sub(r"[^a-z0-9]+", "", w.lower()) not in FURNITURE]
    out = clean_ws(" ".join(kept))
    return out or None


def _not_the_maker(name: Optional[str], ctx) -> Optional[str]:
    """None when the corner gave the maker's name or the catalogue's own title instead of the product's.

    The corner holds the brand logo as well as the label, so a reading can come back as 'Grafite ceramics',
    'Grafite' or 'Premium Surfaces'. The shared rules refuse those for every other reader; the corner reader
    passes through them too, so no row ever takes the brand as its Product Name.
    """
    from app.product_name_rules import _brand_words, plausible_label
    brand = (ctx.profile or {}).get("brand")
    out = plausible_label(name, brand=brand)
    if not out:
        return None
    title = _brand_words(getattr(ctx, "pdf_name", "")) | _brand_words((ctx.profile or {}).get("catalogue_name"))
    if _brand_words(out) and _brand_words(out) <= title:
        return None
    return out


def _covers(big: str, small: str) -> bool:
    """True when `small`'s words appear, in order and next to each other, inside `big`."""
    b = [w.lower() for w in re.split(r"\s+", clean_ws(big)) if w]
    s = [w.lower() for w in re.split(r"\s+", clean_ws(small)) if w]
    if not s or len(s) > len(b):
        return False
    return any(b[i:i + len(s)] == s for i in range(len(b) - len(s) + 1))


def _merge_lines(parts: Sequence[str]) -> Optional[str]:
    """Join the lines of the corner, never repeating a reading that another reading already holds.

    The two strips overlap by a hair so that no printed line is cut in half, and a reader looking at the lower
    strip can see the line above it: it then answers with the WHOLE label. Joining the two answers as they come
    turns 'Rock' + 'Rock Olive' into 'Rock Rock Olive'. When one reading already contains the other, the longer
    one IS the label; genuinely different lines ('Essenziale' + 'Grey') are still joined.
    """
    kept: List[str] = []
    for p in parts:
        if any(_covers(k, p) for k in kept):
            continue
        kept = [k for k in kept if not _covers(p, k)]
        kept.append(p)
    return clean_ws(" ".join(kept)) or None


def _two_line_name(ctx, page, model: PageModel, region: Sequence[float], whole: Dict[str, Any],
                   whole_name: Optional[str]) -> Tuple[Dict[str, Any], Optional[str]]:
    """Read the name corner line by line and keep whichever reading has more of the printed name in it."""
    x0, y0, x1, y1 = region
    mid = y0 + (y1 - y0) / 2.0
    parts, confs, flags = [], [], []
    for strip in ([x0, y0, x1, mid + 0.004], [x0, mid - 0.004, x1, y1]):
        r = _region_text(ctx, page, model, strip, "name", plausible_name, psms=(7,))
        word = _name_from_corner(r["text"])
        if word and word.lower() not in [p.lower() for p in parts]:
            parts.append(word)
            confs.append(float(r["confidence"]))
        flags += r["flags"]
    joined = _merge_lines(parts)
    if not joined or (whole_name and len(whole_name.split()) >= len(joined.split())):
        return whole, whole_name
    res = {"text": joined, "confidence": min(confs) if confs else 0.0, "method": whole["method"],
           "flags": flags, "accepted": bool(confs) and min(confs) >= ctx.profile.get("ocr", {}).get("accept_confidence", 0.9),
           "ocr_text": joined}
    return res, joined


def _reconcile_size(page_size: Optional[Dict[str, str]], name_size: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
    """The size read off the page, repaired by the catalogue's own name when OCR clearly dropped a digit.

    '200x1800mm' read from a crop of a catalogue called '1200X1800MM REGULAR SURFACES' is the same printed size with
    its first digit lost, so the catalogue's name wins. Two genuinely different sizes are left alone: the page is
    nearer the tile than the file name is.
    """
    if page_size is None:
        return name_size
    if name_size is None or page_size["size"] == name_size["size"]:
        return page_size
    if name_size["size"].endswith(page_size["size"]):          # '1200x1800mm'.endswith('200x1800mm')
        return {"size": name_size["size"], "raw": f"{page_size['raw']} (first digit restored from {name_size['raw']})"}
    return page_size


def _not_furniture(text: Optional[str]) -> Optional[str]:
    """A region that holds only the brand's furniture ('LIVE PHOTO', 'Tap Here') printed nothing of its own."""
    out = clean_ws(str(text or ""))
    if not out or all(re.sub(r"[^a-z0-9]+", "", w.lower()) in FURNITURE for w in re.split(r"\s+", out) if w):
        return None
    return out


def resolve_corner_label(ctx, doc, page, model: PageModel, pc: PageClass) -> Tuple[List[NameRecord], Dict]:
    from app.product_name_resolver import _attach_tile_image, _new_record

    prof: Dict[str, Any] = ctx.profile
    regions: Dict[str, Any] = prof.get("regions") or {}
    tcfg = prof.get("tile", {})
    tiles = select_tile_groups(model, tcfg.get("min_px", 400), tcfg.get("min_pt", 60), tcfg.get("max_area_frac", 0.45))
    if not tiles:
        return [], {"warning": "no tile picture of the expected size on this page"}

    name_res = _region_text(ctx, page, model, regions["name"], "name", plausible_name) if regions.get("name") else None
    name = _name_from_corner(name_res["text"]) if name_res else None
    if regions.get("name") and prof.get("name_lines") == 2 and name_res and name_res["method"] != "Text":
        # The corner prints the name on two lines ('Calacatta' / 'Bianco'). A single OCR pass over the whole corner
        # often returns the stronger line alone, so read each line in its own strip and keep the fuller reading.
        name_res, name = _two_line_name(ctx, page, model, regions["name"], name_res, name)
    name = _not_the_maker(name, ctx)

    size = None
    if regions.get("size"):
        r = _region_text(ctx, page, model, regions["size"], "size", lambda t: bool(SIZE_RE.search(t or "")))
        size = _norm_size(r["text"])
    if size is None and prof.get("size"):                 # the catalogue's one size, printed on its cover
        size = _norm_size(prof["size"])
    size = _reconcile_size(size, _norm_size(ctx.pdf_name))  # the catalogue's own name, e.g. '1200X1800MM REGULAR
                                                            # SURFACES', is printed evidence too

    finish = _not_furniture(_region_text(ctx, page, model, regions["finish"], "name", plausible_name)["text"]) \
        if regions.get("finish") else None
    series = _not_furniture(_region_text(ctx, page, model, regions["series"], "name", plausible_name)["text"]) \
        if regions.get("series") else None

    records: List[NameRecord] = []
    for i, t in enumerate(tiles):
        rec = _new_record(ctx, model.page_no, i)
        _attach_tile_image(ctx, doc, rec, t)
        if name_res:
            rec.evidence_bboxes["name"] = [round(v, 1) for v in _frac_box(model, regions["name"])]
            rec.raw_text["product_name"] = name_res["ocr_text"] or None
        if name:
            rec.product_name = name
            rec.method = name_res["method"]
            rec.confidence = round(float(name_res["confidence"]), 3)
            if name_res["accepted"] and name_res["method"] != METHOD_GEMINI:
                rec.status = STATUS_VERIFIED
                rec.evidence = (f"name printed in the page corner, read from the PDF's own text layer"
                                if name_res["method"] == "Text" else
                                "name printed in the page corner, read from the page image")
            else:
                rec.status = STATUS_NEEDS_REVIEW
                rec.evidence = "name printed in the page corner, read with low confidence / by the Gemini label fallback"
        else:
            rec.status = STATUS_MISSING
            rec.evidence = "no readable product name in the page's name corner"
        for flag in (name_res or {}).get("flags", []):
            rec.add_flag(flag)

        if size:
            rec.size, rec.raw_text["size"] = size["size"], size["raw"]
        if finish:
            rec.finish, rec.raw_text["finish"] = finish, finish
        if series:
            rec.series_name, rec.raw_text["series_name"] = series, series
        records.append(rec)

    return records, {"tiles": len(tiles), "name": name, "size": (size or {}).get("size"), "finish": finish}
