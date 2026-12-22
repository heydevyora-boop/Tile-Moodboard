"""Resolver ``caption_panels``: image-only catalogues (no text layer) whose product pages show big tile panels with the product
name printed in a small caption directly under each panel (Morson Picket Series Luxotic+ 600x1200).

Everything is READ from the page, nothing is guessed:
  * name       = the caption strip directly under the panel, read by OCR (tesseract). Where tesseract is not installed, or it
                 cannot read the strip, the SAME strip is read from two different renderings of the page by the Gemini label
                 reader; the value is used only when both transcriptions agree exactly, otherwise it stays a candidate;
  * series     = the page heading (large title at the top of the page), read by OCR;
  * thickness  = "Thickness <n>mm" printed under the heading, read by OCR;
  * collection = the word(s) after the brand in the footer line ("Morson / Luxotic+"), read by OCR from the first product page;
  * size       = the size printed on the catalogue's size page (OCR); when that cannot be read, the size in the catalogue title
                 (flagged ``size_from_catalogue_title``).
A value that cannot be read stays empty and is flagged. The four smaller sample images shown under each panel repeat the panel and
get no record of their own (one product = one record = the big panel). Scene pages (one big picture, at most one panel) get none."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.product_name_classifier import PageClass
from app.product_name_layout import ImageGroup, PageModel, select_tile_groups
from app.product_name_normalizer import clean_ws, normalize_size
import os

from app.product_name_ocr import (ink_fraction, plausible_name, plausible_thickness, read_text, render_crop,
                                  tesseract_available)
from app.product_name_schema import (METHOD_GEMINI, METHOD_OCR, NameRecord, STATUS_MISSING, STATUS_NEEDS_REVIEW,
                                     STATUS_VERIFIED)

_CACHE = "_caption_panels"


def _key(text: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _frac_box(model: PageModel, frac: Sequence[float]) -> List[float]:
    return [frac[0] * model.width, frac[1] * model.height, frac[2] * model.width, frac[3] * model.height]


def _caption_box(model: PageModel, tile: ImageGroup, tiles: Sequence[ImageGroup], cfg: Dict[str, Any]) -> List[float]:
    """The strip under ``tile``: from just below its bottom edge, down to the next picture (or ``max_height``), same column."""
    top = tile.y1 + cfg.get("gap", 3.0)
    limit = top + cfg.get("max_height", 48.0)
    for o in model.images:                                   # never read into a picture drawn below (the small samples)
        if min(o.w, o.h) < cfg.get("min_picture_pt", 40.0):  # a text strip / icon is not a picture
            continue
        if o.bbox[1] > tile.y1 and o.bbox[0] < tile.x1 and o.bbox[2] > tile.x0:
            limit = min(limit, o.bbox[1] - 2.0)
    return [tile.x0 - cfg.get("pad_x", 4.0), top, tile.x1 + cfg.get("pad_x", 4.0), max(top + 8.0, limit)]


def _ocr(ctx, page, bbox, kind: str, plausible, psms=(7, 6), accept: Optional[float] = None) -> Dict[str, Any]:
    """OCR one strip; Gemini only when OCR is low-confidence/implausible (and only if the caller / profile allows it)."""
    from app.product_name_gemini_fallback import read_label_many
    ocr_cfg = ctx.profile.get("ocr", {})
    accept, review = (accept if accept is not None else ocr_cfg.get("accept_confidence", 0.90)), ocr_cfg.get("review_confidence", 0.70)
    st = ctx.ocr_stats
    st.crops += 1
    img = render_crop(page, bbox, dpi=ocr_cfg.get("dpi", 300))
    if ink_fraction(img) < ocr_cfg.get("min_ink", 0.0008):   # nothing printed here: never read, never ask Gemini (it invents text)
        st.implausible += 1
        return {"text": None, "confidence": 0.0, "method": METHOD_OCR, "flags": [f"no_text_in_region:{kind}"],
                "accepted": False, "ocr_text": None}
    have_ocr = tesseract_available()
    res, ok = None, False
    if have_ocr:
        best = None
        for psm in psms:
            r = read_text(img, psm=psm, plausible=plausible)
            key = (bool(r.text) and plausible(r.text), r.confidence)
            if best is None or key > best[0]:
                best = (key, r)
        res = best[1]
        st.confidences.append(res.confidence)
        ok = bool(res.text) and plausible(res.text)
    out: Dict[str, Any] = {"text": (res.text if ok else None) if res else None,
                           "confidence": res.confidence if res else 0.0, "method": METHOD_OCR,
                           "flags": [] if have_ocr else ["tesseract_not_installed"],
                           "accepted": bool(ok and res and res.confidence >= accept),
                           "ocr_text": res.text if res else None}
    if out["accepted"]:
        st.accepted += 1
        return out
    st.low_confidence += 1 if ok else 0
    st.implausible += 0 if ok else 1
    if have_ocr:
        out["flags"].append(f"ocr_{'low_confidence' if ok else 'implausible'}:{kind}")
    # The Gemini label reader stands in where tesseract cannot read the page: it is used when tesseract is not installed, when the
    # profile asks for it, when the caller does (use_gemini), or with UNIFIED_NAMES_GEMINI_FALLBACK=true.
    use_g = (ctx.use_gemini or bool(ocr_cfg.get("gemini_fallback")) or not have_ocr
             or os.getenv("UNIFIED_NAMES_GEMINI_FALLBACK", "").strip().lower() in ("1", "true", "yes"))
    st.to_gemini += 1
    crops = [img, render_crop(page, _widen(bbox, ocr_cfg), dpi=ocr_cfg.get("second_dpi", 400))] if use_g else []
    g = read_label_many(crops, kind, stats=ctx.gemini_stats, enabled=use_g, client_factory=ctx.gemini_client_factory)
    if g.available and g.legible and g.text:
        # two renderings of the same printed strip, read separately: only an exact agreement may stand as the printed value
        agreed = bool(g.agreed and plausible(g.text))
        out.update(text=g.text, confidence=g.confidence, method=METHOD_GEMINI, accepted=agreed)
        out["flags"].append(f"{'read_from_page_image' if agreed else 'read_by_gemini_fallback'}:{kind}")
        if agreed:
            st.accepted += 1
        elif g.reads >= 2 and not g.agreed:
            out["flags"].append(f"gemini_reads_disagree:{kind}")
    else:
        out["flags"].append(f"gemini_{'no_answer' if g.available else 'unavailable'}:{kind}")
        if not (ok and res and res.confidence >= review):
            out["text"] = None
    return out


def _widen(bbox: Sequence[float], ocr_cfg: Dict[str, Any]) -> List[float]:
    """The same strip, framed a little wider: a second, independent look at the printed text."""
    pad = float(ocr_cfg.get("second_pad", 3.0))
    return [bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad]


def _cached(ctx, key: str, compute):
    cache = ctx.series_context.setdefault(_CACHE, {})
    if cache.get(key) is None:                               # a failed read is retried on the next product page
        cache[key] = compute()
    return cache[key]


def _catalogue_size(ctx, doc) -> Dict[str, Any]:
    """Size: printed on the profile's size page (OCR) -> else the size written in the catalogue title; else None."""
    def compute():
        prof = ctx.profile
        spec = prof.get("size_page") or {}
        pno = spec.get("page")
        if pno and 1 <= pno <= len(doc):
            page = doc[pno - 1]
            box = _frac_box(PageModel(pno, page.rect.width, page.rect.height), spec["region"])
            r = _ocr(ctx, page, box, "size", lambda t: bool(re.search(r"\d{3,4}\s*[xX×]\s*\d{3,4}", t or "")), psms=(6, 7),
                     accept=ctx.profile.get("ocr", {}).get("size_accept_confidence", 0.85))
            size = normalize_size(r["text"]) if r["text"] else None
            if size:
                return {"size": size, "raw": r["text"], "page": pno, "flags": r["flags"], "basis": "printed"}
        m = re.search(r"\d{3,4}\s*[xX×]\s*\d{3,4}", ctx.pdf_name or "")
        if m:
            return {"size": normalize_size(m.group(0)), "raw": m.group(0), "page": None,
                    "flags": ["size_from_catalogue_title"], "basis": "catalogue_title"}
        return {"size": None, "raw": None, "page": None, "flags": ["size_not_found"], "basis": None}
    return _cached(ctx, "size", compute)


def _collection(ctx, doc, page, model: PageModel) -> Optional[Dict[str, Any]]:
    """Collection = what follows the brand in the footer line ('Morson / Luxotic+'), read once from the first product page."""
    def compute():
        spec = ctx.profile.get("footer") or {}
        if not spec.get("region"):
            return None
        r = _ocr(ctx, page, _frac_box(model, spec["region"]), "name", lambda t: bool(re.search(r"[A-Za-z]{3,}", t or "")))
        text = clean_ws(r["text"])
        brand = (ctx.profile.get("brand") or "").strip()
        if not text or not brand:
            return None
        m = re.match(rf"^{re.escape(brand)}\s*[/|\\-]?\s*(.+)$", text, re.I)
        if m:
            value = clean_ws(m.group(1))
        elif _key(text) and _key(text) != _key(brand):
            value = text                      # the reader answered with the part after the brand only
        else:
            value = None                      # nothing but the brand itself: no collection was read
        if not value or len(value) < 3:
            return None
        return {"value": value, "raw": text, "page": model.page_no, "flags": r["flags"], "method": r["method"]}
    return _cached(ctx, "collection", compute)


def resolve_caption_panels(ctx, doc, page, model: PageModel, pc: PageClass) -> Tuple[List[NameRecord], Dict]:
    from app.product_name_resolver import _attach_tile_image, _new_record
    prof: Dict[str, Any] = ctx.profile
    tcfg = prof.get("tile", {})
    tiles = select_tile_groups(model, tcfg.get("min_px", 600), tcfg.get("min_pt", 200), tcfg.get("max_area_frac", 0.30))
    if not tiles:
        return [], {"warning": "page classified as panels but no panel picture of the expected size"}
    ccfg = prof.get("caption", {})

    series = None
    reg = prof.get("series_title") or {}
    series_flags: List[str] = []
    if reg.get("region"):
        r = _ocr(ctx, page, _frac_box(model, reg["region"]), "name", plausible_name)
        series, series_flags = (clean_ws(r["text"]) or None), r["flags"]
    thickness, thickness_raw, th_flags = None, None, []
    reg = prof.get("thickness") or {}
    if reg.get("region"):
        r = _ocr(ctx, page, _frac_box(model, reg["region"]), "thickness",
                 lambda t: bool(re.search(r"\d+(?:\.\d+)?\s*mm", t or "", re.I)), psms=(7, 6))
        text = r["text"] or ""
        m = (re.search(r"Thickness\s*(\d+(?:\.\d+)?)\s*mm", text, re.I)      # the whole printed line
             or re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*mm\s*", text, re.I))     # ... or the value alone
        if m:
            thickness, thickness_raw = f"{m.group(1)}mm", text
        th_flags = r["flags"]
    size = _catalogue_size(ctx, doc)
    coll = _collection(ctx, doc, page, model)

    records: List[NameRecord] = []
    for i, t in enumerate(tiles):
        rec = _new_record(ctx, model.page_no, i)
        _attach_tile_image(ctx, doc, rec, t)
        box = _caption_box(model, t, tiles, ccfg)
        r = _ocr(ctx, page, box, "name", plausible_name)
        rec.evidence_bboxes["name"] = [round(v, 1) for v in box]
        rec.raw_text["product_name"] = r["ocr_text"] or None
        if r["text"]:
            rec.product_name = clean_ws(r["text"])
            rec.method, rec.confidence = r["method"], round(float(r["confidence"]), 3)
            if r["accepted"]:
                rec.status = STATUS_VERIFIED
                rec.evidence = ("name printed in the caption directly under this panel, read from the page image "
                                "(two renderings agree)" if r["method"] == METHOD_GEMINI else
                                "name printed in the caption directly under this panel (OCR: the PDF has no text layer)")
            else:
                rec.status = STATUS_NEEDS_REVIEW
                rec.evidence = "caption under this panel read with low OCR confidence / by the Gemini label fallback"
        else:
            rec.status = STATUS_MISSING
            rec.evidence = "no readable caption under this panel"
        for f in r["flags"]:
            rec.add_flag(f)
        rec.series_name = series
        if series:
            rec.raw_text["series_name"] = series
        for f in series_flags:
            rec.add_flag(f"series_{f}")
        rec.thickness = thickness
        if thickness_raw:
            rec.raw_text["thickness"] = thickness_raw
        for f in th_flags:
            rec.add_flag(f"thickness_{f}")
        rec.size = size["size"]
        rec.raw_text["size"] = size["raw"]
        for f in size["flags"]:
            rec.add_flag(f)
        if coll:
            rec.collection, rec.collection_raw, rec.collection_source_page = coll["value"], coll["raw"], coll["page"]
            rec.raw_text["collection"] = coll["raw"]
        records.append(rec)
    return records, {"series": series, "thickness": thickness, "panels": len(tiles)}
