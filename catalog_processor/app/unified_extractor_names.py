"""The product name the image extractor itself read from the catalogue page.

The Unified Metadata Engine reads a catalogue's printed text itself, but only where a profile
(``config/name_profiles/*.json``) describes that catalogue. A catalogue with no profile used to publish nothing at all: every
row was held back for a missing Product Name, although the extractor had just read that very name off the same page (its page
analysis prints ``Product: Volakas Grigio``). The images reached Drive and the sheet stayed empty.

This module lets those rows be published with the extractor's own reading, and marks them as such: method ``extractor``,
verification ``needs_review`` and the flag ``name_read_by_image_extractor``, so an extractor reading is never mistaken for a
name the engine verified in the catalogue. Where the engine HAS read a name, that name always wins: this only fills a record
that would otherwise carry none.

Nothing is invented here. A name is refused when it is empty, a placeholder ("UNKNOWN", "N/A"), only a size, only the brand,
or only the catalogue's own title -- the four ways the extractor's reading was wrong before.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

#: written on a row whose tile size could only be taken from the catalogue's own name, never off the page itself
FLAG_SIZE_FROM_NAME = "size_from_catalogue_name"
#: written on a row whose brand is the one the pipeline resolved for the whole catalogue (its brand folder), not one
#: read off this page
FLAG_BRAND_FROM_CATALOGUE = "brand_from_catalogue_folder"
#: written on a row whose brand nobody could establish. The owner asked for a flag rather than a wrong brand.
FLAG_BRAND_UNVERIFIED = "brand_not_verified"
#: method and flag written on a record filled from the extractor's reading
METHOD = "extractor"
FLAG = "name_read_by_image_extractor"
#: a picture NOBODY could name: neither the engine (no profile, or nothing printed) nor the extractor. Its row is still
#: written -- the Drive link, the page and the catalogue are real -- with the Product Name left empty and this flag saying so.
#: Without it a whole catalogue could end up invisible in the sheet, which is what the owner asked never to happen again.
FLAG_UNNAMED = "product_name_not_printed"
BASIS = "same extracted image"
STATUS = "needs_review"

#: an extractor answer that names nothing
PLACEHOLDERS = frozenset({"unknown", "none", "null", "n/a", "na", "nil", "untitled", "no name", "unnamed", "-", "--"})

_SIZE_ONLY = re.compile(r"^\s*\d+(?:\.\d+)?\s*[x×*]\s*\d+(?:\.\d+)?\s*(?:mm|cm|m|ft|inch|in)?\s*$", re.I)
_SIZE_IN_TEXT = re.compile(r"\d+(?:\.\d+)?\s*[x×*]\s*\d+(?:\.\d+)?\s*(?:mm|cm)?", re.I)
_SIZE_WITH_UNIT = re.compile(r"(\d{2,4}(?:\.\d+)?)\s*[x×*]\s*(\d{2,4}(?:\.\d+)?)\s*(mm|cm)?", re.I)
_FILLER = frozenset({"collection", "catalogue", "catalog", "series", "tiles", "tile", "ceramics", "ceramic", "vitrified",
                     "porcelain", "slab", "slabs", "edition", "book", "ltd", "pvt", "india", "the", "and", "of", "new"})


def _key(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _words(text: Any) -> set:
    return {w for w in re.split(r"[^a-z0-9]+", str(text or "").lower()) if w and w not in _FILLER}


def usable_name(name: Any, *, catalogue_text: Any = None, brand: Any = None) -> Optional[str]:
    """The extractor's reading when it really names a product, else None. Never repairs or invents a name.

    A row the sheet shows with Method `extractor` passes exactly the same rules as one the engine read: the
    owner asked for that. app/product_name_rules.py holds them, learned from the catalogues they marked --
    a series or catalogue line, a badge, a web address, a bare surface word and a sentence are all refused here
    as they are there. A refused reading leaves the Product Name column empty; the row is still published.
    """
    from app.product_name_rules import plausible_label
    text = re.sub(r"\s+", " ", str(name or "")).strip(" \t\r\n-|/")
    if len(text) < 2 or _key(text) in PLACEHOLDERS or not re.search(r"[a-z]", text, re.I):
        return None
    if _SIZE_ONLY.match(text):                                   # "600x1200mm" is a size, not a product
        return None
    if brand and _key(text) == _key(brand):                      # the brand alone names no product
        return None
    if brand and _words(text) and _words(text) <= _words(brand):
        return None                                              # 'Grafite' out of 'Grafite Ceramics': still the brand
    if plausible_label(text, brand=brand) is None:               # the same rules every other reader applies
        return None
    words = _words(text)
    if not words:                                                # nothing but filler ("Collection", "Tiles")
        return None
    if catalogue_text and words and words <= _words(catalogue_text):
        return None                                              # only the catalogue's own title, repeated
    return text


def first_size(dimensions: Any) -> Optional[str]:
    """The first printed size in the extractor's dimensions string ("800x3200mm, 800x3000mm" -> "800x3200mm")."""
    m = _SIZE_IN_TEXT.search(str(dimensions or ""))
    return re.sub(r"\s+", "", m.group(0)) if m else None


def name_fields(record: Mapping[str, Any], *, catalogue_text: Any = None) -> Dict[str, Any]:
    """What may be taken from one extractor record: a usable product name, and the size it printed with it."""
    name = usable_name(record.get("product_name"), catalogue_text=catalogue_text, brand=record.get("brand"))
    return {"product_name": name, "size": first_size(record.get("dimensions")),
            "confidence": record.get("confidence")}


def size_from_catalogue_name(text: Any) -> Optional[str]:
    """The tile size the catalogue states in its own name: '600x1200mm CATALOGUES' -> '600x1200mm'.

    The owner's rule is that the tile size must never be missing. Where neither the engine nor the extractor read one
    off the page, the catalogue's own name is still printed evidence -- it is the size that catalogue is for. It is a
    last resort only: anything read from the page itself wins, and the row is flagged so the source stays visible.
    """
    m = _SIZE_WITH_UNIT.search(str(text or ""))
    if not m:
        return None
    w, h, unit = float(m.group(1)), float(m.group(2)), (m.group(3) or "mm").lower()
    if unit == "cm":                                             # '120x180cm' is the same tile as '1200x1800mm'
        w, h = w * 10, h * 10
    if not (50 <= w <= 4000 and 50 <= h <= 4000):                # a year or a code, not a tile
        return None
    return f"{int(w)}x{int(h)}mm"


def key_of(record: Mapping[str, Any]) -> Optional[Tuple[int, int]]:
    """(page, image index) of an extractor record, or None when it does not say."""
    try:
        return int(record["page"]), int(record["image_index"])
    except (KeyError, TypeError, ValueError):
        return None


def names_by_image(records: Iterable[Mapping[str, Any]]) -> Dict[Tuple[int, int], Dict[str, Any]]:
    """Index the extractor's records by the picture each one describes."""
    out: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for r in records or ():
        if isinstance(r, Mapping):
            k = key_of(r)
            if k is not None and k not in out:
                out[k] = dict(r)
    return out


def _fill_size(product: Any, rec: Optional[Mapping[str, Any]], catalogue_text: Any, report: Dict[str, int]) -> None:
    """The tile size, which the owner requires on every row: off the page first, the catalogue's own name last."""
    if (getattr(product, "size", None) or "").strip():
        return
    size = first_size((rec or {}).get("dimensions")) if rec else None     # what the extractor read on this page
    if size:
        product.size = size
        report["size_filled"] += 1
        return
    size = size_from_catalogue_name(catalogue_text) or size_from_catalogue_name(getattr(product, "pdf_name", None))
    if size:
        product.size = size
        if FLAG_SIZE_FROM_NAME not in product.flags:
            product.flags.append(FLAG_SIZE_FROM_NAME)
        report["size_from_name"] += 1


def usable_brand(brand: Any, *, pdf_name: Any = None) -> Optional[str]:
    """A brand when the reading really is one, else None.

    `pdf_name` is given only for a brand READ OFF THE PAGE: the owner's rule is that a collection, a series or a
    surface category is not a brand -- "Grafite Ceramics is the brand; Premium Surfaces is a catalogue category" --
    and a reading whose words all come from the catalogue's own file name is that title, not the maker. The brand
    the pipeline resolved for the catalogue is checked without it: it is the brand folder a person arranged, and a
    brand may of course appear in its own catalogue's file name.
    """
    from app.product_name_rules import plausible_brand
    text = plausible_brand(brand)
    if not text:
        return None
    if pdf_name and _words(text) and _words(text) <= _words(pdf_name):
        return None                                             # the catalogue's own title, not the maker
    return text


def _fill_brand(product: Any, rec: Optional[Mapping[str, Any]], catalogue_brand: Any, report: Dict[str, int]) -> None:
    """The Brand column, which was blank on every row the engine had not named.

    Order: what the engine read (never touched here) -> the brand the pipeline resolved for this catalogue, which
    is the brand folder its images were uploaded into -> the extractor's own reading of this page, when that is a
    brand at all. Nothing else; a row with no brand is flagged, never filled with a guess.
    """
    if (getattr(product, "brand", None) or "").strip():
        return
    pdf_name = getattr(product, "pdf_name", None)
    brand = usable_brand(catalogue_brand)        # the brand folder: a person arranged it, so the title rule is not applied
    if brand:
        product.brand = brand
        if FLAG_BRAND_FROM_CATALOGUE not in product.flags:
            product.flags.append(FLAG_BRAND_FROM_CATALOGUE)
        report["brand_from_catalogue"] += 1
        return
    brand = usable_brand((rec or {}).get("brand"), pdf_name=pdf_name) if rec else None
    if brand:
        product.brand = brand
        report["brand_filled"] += 1
        return
    if FLAG_BRAND_UNVERIFIED not in product.flags:
        product.flags.append(FLAG_BRAND_UNVERIFIED)
        report["brand_unverified"] += 1


def apply_extractor_names(products: Iterable[Any], by_image: Mapping[Tuple[int, int], Mapping[str, Any]], *,
                          catalogue_text: Any = None, enabled: bool = True, mark_unnamed: bool = True,
                          catalogue_brand: Any = None) -> Dict[str, int]:
    """Fill the Product Name of records the engine could not name, from the extractor's own reading of the same picture.

    A record the engine named is never touched. The tile size is filled on every record that has none, whoever named
    it. Returns what happened, for the run's report.
    """
    report = {"filled": 0, "already_named": 0, "no_reading": 0, "refused": 0, "unnamed": 0,
              "size_filled": 0, "size_from_name": 0,
              "brand_filled": 0, "brand_from_catalogue": 0, "brand_unverified": 0}
    unnamed = []
    for p in products or ():
        rec0 = by_image.get((int(getattr(p, "original_page", 0) or 0), int(getattr(p, "image_index", 0) or 0)))
        rec0 = rec0 if isinstance(rec0, Mapping) else None
        _fill_size(p, rec0, catalogue_text, report)
        _fill_brand(p, rec0, catalogue_brand, report)
        if (getattr(p, "product_name", None) or "").strip():
            report["already_named"] += 1
            continue
        if not enabled:
            continue
        rec = by_image.get((int(getattr(p, "original_page", 0) or 0), int(getattr(p, "image_index", 0) or 0)))
        if not isinstance(rec, Mapping):
            report["no_reading"] += 1
            unnamed.append(p)
            continue
        fields = name_fields(rec, catalogue_text=catalogue_text or getattr(p, "catalogue_name", None))
        if not fields["product_name"]:
            report["refused"] += 1
            unnamed.append(p)
            continue
        p.product_name = fields["product_name"]
        p.method = METHOD
        p.verification_status = STATUS
        p.association_basis = BASIS
        p.record_type = "tile"
        try:
            p.confidence = float(fields["confidence"]) if fields["confidence"] is not None else p.confidence
        except (TypeError, ValueError):
            pass
        if FLAG not in p.flags:
            p.flags.append(FLAG)
        if not (p.size or "").strip() and fields["size"]:
            p.size = fields["size"]
        report["filled"] += 1
    for p in (unnamed if mark_unnamed else ()):
        if not (getattr(p, "product_name", None) or "").strip() and FLAG_UNNAMED not in p.flags:
            p.flags.append(FLAG_UNNAMED)                  # the row is written; the name column stays honestly empty
            report["unnamed"] += 1
    return report
