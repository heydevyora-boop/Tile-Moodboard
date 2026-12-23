"""Resolver `generic_page`: read the product name and the tile size off ANY catalogue, with no profile written for it.

The owner's rule is that these two fields must be found in every catalogue they run, not only in the families
somebody wrote a profile for. They taught us where those fields live by marking their own catalogues
(tests/names/REFERENCE_CATALOGUES.md): the product name is a short label in a corner of the panel that holds the
tile, or a caption directly under or over the swatch; the tile size is printed along the bottom edge, as WxH with a
unit. Every reference catalogue we have been shown is printed that way.

That knowledge is what this module looks with. It is NOT a licence to guess:

  * the PDF's own text layer is read first, when it has one -- exact, free and unarguable;
  * a page with no text layer is read by the Gemini page reader, which is told where to look and told to answer
    null for anything it cannot read (see PAGE_PROMPT in product_name_gemini_fallback);
  * a label that is the brand, the series line, a size, a finish, a page number, a web address or a badge is never
    taken for a product name;
  * nothing read here is ever marked `verified`. No profile confirms this catalogue's layout, so every record
    carries `needs_review` and the flag `read_without_profile`, and a person can see exactly what was assumed.

A catalogue that prints no name at all still publishes its row with an empty Product Name (unified_extractor_names).
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.product_name_classifier import PageClass
from app.product_name_layout import PageModel, select_tile_groups
from app.product_name_normalizer import clean_ws
from app.product_name_schema import NameRecord, STATUS_MISSING, STATUS_NEEDS_REVIEW

#: written on every record this resolver makes: the catalogue had no profile describing its layout
FLAG = "read_without_profile"

# The rules live in product_name_rules so that every reader -- this one, and the extractor reading in
# unified_extractor_names -- refuses the same things. They are re-exported here for the callers that had them.
from app.product_name_rules import (FINISH_WORDS, FURNITURE, FURNITURE_WORD, SERIES_WORDS, SIZE_RE,  # noqa: E402
                                    THICKNESS_RE, plausible_label, size_in)


def _lines(model: PageModel) -> List[Dict[str, Any]]:
    """The page's text as lines with their boxes, biggest type first within a line."""
    out: List[Dict[str, Any]] = []
    for s in model.spans:
        t = clean_ws(s.text)
        if t:
            out.append({"text": t, "x0": s.x0, "y0": s.y0, "x1": s.x1, "y1": s.y1, "size": getattr(s, "size", 0.0)})
    return out


def _blocks(model: PageModel) -> List[Dict[str, Any]]:
    """Lines joined into labels. A name printed on two lines ('Nordic' over 'Beige') is ONE label, so the lines are
    joined when they share a column, share a type size and sit within about one line of each other."""
    lines = sorted(_lines(model), key=lambda l: (round(l["y0"], 1), l["x0"]))
    out: List[Dict[str, Any]] = []
    for ln in lines:
        prev = out[-1] if out else None
        h = max(ln["y1"] - ln["y0"], 1.0)
        joins = (prev is not None
                 and min(prev["x1"], ln["x1"]) - max(prev["x0"], ln["x0"]) > 0        # same column
                 and abs(prev["size"] - ln["size"]) <= 0.6                            # same type
                 and -h * 0.4 <= ln["y0"] - prev["y1"] <= h * 0.8)                    # the very next line
        if joins:
            prev.update(text=f"{prev['text']} {ln['text']}", x0=min(prev["x0"], ln["x0"]),
                        x1=max(prev["x1"], ln["x1"]), y1=ln["y1"])
        else:
            out.append(dict(ln))
    return out


def _spec_band(model: PageModel) -> Optional[Tuple[float, float]]:
    """The y-band of the line that prints the tile size: the spec strip, where the finish is printed too."""
    for ln in _lines(model):
        if size_in(ln["text"]):
            return ln["y0"] - 1.0, ln["y1"] + 1.0
    return None


def _name_from_text_layer(model: PageModel, tile, brand: Any) -> Optional[Dict[str, Any]]:
    """The printed label nearest this tile: its caption, or the label in the corner of the tile's own panel.

    'Nearest' is measured the way these catalogues are laid out -- a caption sits directly under or over the swatch
    and shares its column; a corner label sits above the swatch in the same panel. A line that shares no column with
    the tile is not its label, however close it looks on the page.
    """
    tx0, ty0, tx1, ty1 = tile.bbox
    band = _spec_band(model)
    best = None
    for ln in _blocks(model):
        label = plausible_label(ln["text"], brand=brand)
        if not label:
            continue
        if band and ln["y0"] < band[1] and ln["y1"] > band[0]:
            continue                                           # on the size line: the spec strip, not a name
        overlap = min(tx1, ln["x1"]) - max(tx0, ln["x0"])
        if overlap <= 0:                                       # not in the tile's column: not its label
            continue
        if ln["y0"] >= ty1:                                    # a caption under the swatch
            gap, where = ln["y0"] - ty1, "caption under the tile"
        elif ln["y1"] <= ty0:                                  # a label over it / in the panel's corner
            gap, where = ty0 - ln["y1"], "label over the tile, in its panel"
        else:
            continue                                           # printed across the picture: not a caption
        if gap > model.height * 0.35:
            continue
        key = (gap, -ln["size"])
        if best is None or key < best[0]:
            best = (key, {"text": label, "where": where, "bbox": [ln["x0"], ln["y0"], ln["x1"], ln["y1"]]})
    return best[1] if best else None


def _size_from_text_layer(model: PageModel) -> Optional[Dict[str, str]]:
    """The tile size printed on the page. The lowest one wins: these catalogues print it along the bottom edge."""
    found = [(ln["y0"], size_in(ln["text"])) for ln in _lines(model)]
    found = [(y, s) for y, s in found if s]
    if not found:
        return None
    found.sort(key=lambda p: -p[0])
    return found[0][1]


def _page_images(page, dpi_list: Sequence[int]) -> List[Any]:
    from app.product_name_ocr import render_crop
    rect = page.rect
    return [render_crop(page, [rect.x0, rect.y0, rect.x1, rect.y1], dpi=dpi) for dpi in dpi_list]


def _gemini_page(ctx, page) -> Dict[str, Any]:
    """Ask the page reader where the two fields are printed. Returns empty when Gemini is off or unavailable."""
    from app.product_name_gemini_fallback import read_page_fields
    if not getattr(ctx, "use_gemini", False):
        return {}
    try:
        imgs = _page_images(page, ctx.profile.get("page_read_dpi", (110, 150)))
    except Exception:  # noqa: BLE001 -- a page that will not render is simply left unread
        return {}
    return read_page_fields(imgs, stats=getattr(ctx, "gemini_stats", None), enabled=True,
                            client_factory=getattr(ctx, "gemini_client_factory", None)) or {}


#: written on a row whose name a profile could not read and the page reader found
FLAG_PAGE_READ = "name_read_from_page_image"


def fill_names_from_page(ctx, doc, page, model: PageModel, records: List[NameRecord]) -> Dict[str, Any]:
    """Last resort for a page whose profile read no name: ask the reader to read the WHOLE page.

    A profile reads a fixed corner of the page, which is exact when the catalogue is laid out as the profile
    says and blind when it is not -- a scanned page, a page whose label sits elsewhere, a corner holding the
    maker's logo. The owner's rule is that a product name must reach the sheet for ANY catalogue, so when the
    profile's own reading came back empty the page itself is read, the same way a catalogue with no profile is.
    Nothing is invented: an answer that is not a product name (the brand, a series line, a size, a badge) is
    refused by the shared rules and the row keeps its empty name.
    """
    unnamed = [r for r in records if not r.product_name]
    if not unnamed:
        return {}
    from app.unified_usb_hook import generic_reader_allowed     # the one switch that governs reading a page image
    if not generic_reader_allowed(os.environ):
        return {}
    was = getattr(ctx, "use_gemini", False)
    ctx.use_gemini = True             # for THIS read only: a profile run does not otherwise send pages to the reader
    try:
        asked = _gemini_page(ctx, page)
    finally:
        ctx.use_gemini = was
    name = plausible_label((asked or {}).get("product_name"), brand=ctx.profile.get("brand"))
    if name:
        from app.product_name_rules import _brand_words
        title = _brand_words(getattr(ctx, "pdf_name", "")) | _brand_words(ctx.profile.get("catalogue_name"))
        if _brand_words(name) and _brand_words(name) <= title:
            name = None            # 'Premium Surfaces' out of the catalogue's own title: a category, not a product
    if not name:
        return {"page_read": bool(asked), "page_read_name": None}
    where = (asked or {}).get("where") or "page reader"
    for rec in unnamed:
        rec.product_name, rec.method = name, "Gemini"
        rec.confidence = 0.7 if (asked or {}).get("agreed") else 0.6
        rec.raw_text["product_name"] = (asked or {}).get("product_name")
        rec.status = STATUS_NEEDS_REVIEW                     # read off the picture, not off a profile: a person checks it
        rec.evidence = f"printed label read from the page image, {where} (the profile's own reading found none)"
        rec.add_flag(FLAG_PAGE_READ)
    return {"page_read": True, "page_read_name": name, "page_read_filled": len(unnamed), "page_read_where": where}


def resolve_generic_page(ctx, doc, page, model: PageModel, pc: PageClass) -> Tuple[List[NameRecord], Dict]:
    from app.product_name_resolver import _attach_tile_image, _new_record

    prof: Dict[str, Any] = ctx.profile
    tcfg = prof.get("tile", {})
    tiles = select_tile_groups(model, tcfg.get("min_px", 250), tcfg.get("min_pt", 40), tcfg.get("max_area_frac", 0.60))
    if not tiles:
        return [], {"warning": "no tile picture of a readable size on this page"}
    brand = prof.get("brand")

    size = _size_from_text_layer(model)
    size_where = "printed on the page (text layer)" if size else None
    asked = None
    if not model.has_text:                                     # a scanned page: the reader is the only way to read it
        asked = _gemini_page(ctx, page)
        if size is None and asked.get("size"):
            size = size_in(asked["size"])
            size_where = f"read from the page image ({asked.get('where') or 'page reader'})"

    records: List[NameRecord] = []
    named = 0
    for i, t in enumerate(tiles):
        rec = _new_record(ctx, model.page_no, i)
        _attach_tile_image(ctx, doc, rec, t)
        rec.add_flag(FLAG)

        found = _name_from_text_layer(model, t, brand)
        if found:
            rec.product_name, rec.method, rec.confidence = found["text"], "Text", 0.75
            rec.raw_text["product_name"] = found["text"]
            rec.evidence = f"printed label, {found['where']} (read from the PDF's own text layer, no profile)"
            rec.evidence_bboxes["name"] = [round(v, 1) for v in found["bbox"]]
        else:
            if asked is None and not model.has_text:
                asked = _gemini_page(ctx, page)
            name = plausible_label((asked or {}).get("product_name"), brand=brand)
            if name:
                rec.product_name, rec.method = name, "Gemini"
                rec.confidence = 0.6 if not (asked or {}).get("agreed") else 0.7
                rec.raw_text["product_name"] = (asked or {}).get("product_name")
                rec.evidence = (f"printed label read from the page image, {(asked or {}).get('where') or 'page reader'} "
                                f"(no profile describes this catalogue)")
        if rec.product_name:
            rec.status = STATUS_NEEDS_REVIEW                   # no profile confirms this layout: a person checks it
            named += 1
        else:
            rec.status = STATUS_MISSING
            rec.evidence = rec.evidence or "no printed product name found near this picture"

        if size:
            rec.size, rec.raw_text["size"] = size["size"], size["raw"]
        if (asked or {}).get("finish"):
            fin = clean_ws(str(asked["finish"]))
            if fin and not FURNITURE.search(fin):
                rec.finish, rec.raw_text["finish"] = fin, fin
        records.append(rec)

    # One product per page: the swatches under the main picture are the same tile in another cut, and the page prints
    # its name once. Only when the page holds exactly ONE label is it shared -- a page of several different products
    # prints several, and then nothing is shared.
    shared = 0
    labels = {r.product_name for r in records if r.product_name}
    if len(labels) == 1:
        only = next(iter(labels))
        for rec in records:
            if not rec.product_name:
                rec.product_name, rec.method, rec.confidence = only, "Text" if model.has_text else "Gemini", 0.6
                rec.status = STATUS_NEEDS_REVIEW
                rec.evidence = "the one product name printed on this page, which shows one tile in several cuts"
                rec.add_flag("name_shared_from_page")
                shared += 1

    return records, {"tiles": len(tiles), "named": named + shared, "shared": shared,
                     "size": (size or {}).get("size"), "size_from": size_where,
                     "page_reader": bool(asked), "no_profile": True}
