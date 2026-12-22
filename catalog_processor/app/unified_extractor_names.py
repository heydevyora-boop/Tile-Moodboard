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
_FILLER = frozenset({"collection", "catalogue", "catalog", "series", "tiles", "tile", "ceramics", "ceramic", "vitrified",
                     "porcelain", "slab", "slabs", "edition", "book", "ltd", "pvt", "india", "the", "and", "of", "new"})


def _key(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _words(text: Any) -> set:
    return {w for w in re.split(r"[^a-z0-9]+", str(text or "").lower()) if w and w not in _FILLER}


def usable_name(name: Any, *, catalogue_text: Any = None, brand: Any = None) -> Optional[str]:
    """The extractor's reading when it really names a product, else None. Never repairs or invents a name."""
    text = re.sub(r"\s+", " ", str(name or "")).strip(" \t\r\n-|/")
    if len(text) < 2 or _key(text) in PLACEHOLDERS or not re.search(r"[a-z]", text, re.I):
        return None
    if _SIZE_ONLY.match(text):                                   # "600x1200mm" is a size, not a product
        return None
    if brand and _key(text) == _key(brand):                      # the brand alone names no product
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
    return {"product_name": name, "size": first_size(record.get("dimensions")) if name else None,
            "confidence": record.get("confidence")}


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


def apply_extractor_names(products: Iterable[Any], by_image: Mapping[Tuple[int, int], Mapping[str, Any]], *,
                          catalogue_text: Any = None, enabled: bool = True, mark_unnamed: bool = True) -> Dict[str, int]:
    """Fill the Product Name of records the engine could not name, from the extractor's own reading of the same picture.

    A record the engine named is never touched. Returns what happened, for the run's report.
    """
    report = {"filled": 0, "already_named": 0, "no_reading": 0, "refused": 0, "unnamed": 0}
    unnamed = []
    for p in products or ():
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
