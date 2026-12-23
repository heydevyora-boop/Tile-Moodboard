"""What a product name is, and what it is not, on a tile catalogue page. One copy, used by every reader.

The owner taught us these by marking their own catalogues (tests/names/REFERENCE_CATALOGUES.md). They hold wherever
a name comes from -- the Unified Metadata Engine reading a page it has a profile for, the generic reader reading one
it has no profile for, or the image extractor's own reading of the picture it just cropped. A name the sheet shows
with Method `extractor` passes the same rules as one the engine read: the owner asked for exactly that.

The rules only ever REFUSE. Nothing here repairs a name, completes it, or invents one. A refused reading means the
row is published with its Product Name column empty, not that the row is lost.

This module imports nothing heavy on purpose, so the lightweight publishing path can use it.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

SIZE_RE = re.compile(r"(\d{2,4}(?:\.\d+)?)\s*[xX\u00d7*]\s*(\d{2,4}(?:\.\d+)?)\s*(mm|cm)?", re.I)
THICKNESS_RE = re.compile(r"^\s*\d+(?:\.\d+)?\s*(mm|cm)\s*$", re.I)

#: printed next to names on every catalogue page, and never one
FURNITURE = re.compile(r"(live\s*photo|tap\s*here|scan\s*here|www\.|http|@|\+\d|®|™|follow us|made in|page\s*\d+)", re.I)
#: the same furniture when a text layer or the extractor hands it over one word at a time
FURNITURE_WORD = re.compile(r"^(live|photo|tap|here|scan|new|available|also|in|size|sizes|finish|thickness|image|"
                            r"product|tile|tiles|sample|unknown|none|null|untitled|unnamed)$", re.I)
#: a catalogue / series / company line: it names the book or the maker, never the tile
SERIES_WORDS = re.compile(r"\b(series|collection|catalogue|catalog|edition|ceramics|ceramic|granito|tiles|exports|"
                          r"industries|pvt|ltd|llp|inc|gmbh)\b", re.I)
#: a surface word alone names no product ('Frost', 'Matt'); inside a longer name it is kept ('Satin Beige')
FINISH_WORDS = frozenset({"matt", "matte", "glossy", "gloss", "polished", "satin", "sugar", "lappato", "rustic",
                          "honed", "frost", "carving", "pearl", "pgvt", "gvt", "high", "super", "dark", "light",
                          "digital", "surface", "finish"})


def _key(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _brand_words(value: Any) -> set:
    """The words of a name, lower-cased, without punctuation: for comparing a label against the brand."""
    return {w for w in re.split(r"[^A-Za-z0-9]+", str(value or "").lower()) if w}


def plausible_label(text: Any, *, brand: Any = None) -> Optional[str]:
    """The text when it can be a printed product name, else None. Refuses; never repairs.

    Refused: nothing at all, a single letter, a sentence, the brand, a series / catalogue / company line, a size, a
    thickness, a page number, a web address, a phone number, a badge, and a bare surface word.
    """
    t = re.sub(r"\s+", " ", str(text or "")).strip(" \t\r\n-|/:•·")
    if len(t) < 3 or len(t) > 48:
        return None
    if not re.search(r"[A-Za-z]{2}", t):
        return None
    if len(t.split()) > 5:                                      # a sentence, not a label
        return None
    if FURNITURE.search(t) or SERIES_WORDS.search(t) or FURNITURE_WORD.match(t):
        return None
    if SIZE_RE.search(t) or THICKNESS_RE.match(t):              # a size or a thickness names no product
        return None
    if re.fullmatch(r"[\d\W_]+", t):
        return None
    if brand and _key(t) == _key(brand):
        return None
    if brand and _brand_words(t) and _brand_words(t) <= _brand_words(brand):
        return None            # 'Grafite' out of 'Grafite Ceramics': a piece of the maker's name, not a product
    if len(t.split()) == 1 and t.lower().strip(".") in FINISH_WORDS:
        return None
    if len(t.split()) == 1 and re.search(r"[A-Za-z][._/\\][A-Za-z]", t):
        return None            # 'touch.Shape', 'seron_v5': a file name or a machine token, not printed on paper
    return t


def plausible_brand(text: Any) -> Optional[str]:
    """The text when it can be a brand, else None.

    A brand is not a product name and does not follow the same rules: most tile makers have "Ceramics", "Granito"
    or "Industries" in their name, and those words are refused in a product name precisely because they belong to
    the maker. What a brand is still never: a size, a thickness, a badge, a web address, a phone number, a page
    number, a file-name token, or a sentence.
    """
    t = re.sub(r"\s+", " ", str(text or "")).strip(" \t\r\n-|/:•·")
    if len(t) < 2 or len(t) > 48 or not re.search(r"[A-Za-z]{2}", t):
        return None
    if len(t.split()) > 5:
        return None
    if FURNITURE.search(t) or FURNITURE_WORD.match(t):
        return None
    if SIZE_RE.search(t) or THICKNESS_RE.match(t):
        return None
    if re.fullmatch(r"[\d\W_]+", t):
        return None
    if len(t.split()) == 1 and re.search(r"[A-Za-z][._/\\][A-Za-z]", t):
        return None                                             # 'touch.Shape': a file name, not a maker
    return t


def size_in(text: Any) -> Optional[Dict[str, str]]:
    """'1200x1800mm' / '120x180cm' -> {'size': '1200x1800mm', 'raw': <as printed>}; None when nothing size-like.

    Centimetres are the same tile in millimetres, which is what the sheet keeps. A pair that could not be a tile
    (a year, a code) is refused.
    """
    m = SIZE_RE.search(str(text or ""))
    if not m:
        return None
    w, h, unit = float(m.group(1)), float(m.group(2)), (m.group(3) or "mm").lower()
    if unit == "cm":
        w, h = w * 10, h * 10
    if not (50 <= w <= 4000 and 50 <= h <= 4000):
        return None
    return {"size": f"{int(w)}x{int(h)}mm", "raw": re.sub(r"\s+", " ", m.group(0)).strip()}
