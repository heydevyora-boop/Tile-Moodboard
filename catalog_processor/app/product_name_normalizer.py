"""Normalisation and suspicion flags for printed catalogue names.

Rules (from CLAUDE.md / the audit):
  * Printed spelling is PRESERVED. Nothing is "corrected" silently.
  * Only text-encoding damage is repaired: broken ligature code points
    (Morson PDFs map fi/fl/ff to ǟ/Ǡ/Ľ/ǝ) and Unicode ligature glyphs.
    The original string is always kept in ``raw_text``.
  * Suspected typos, spelling variants and odd sizes are FLAGGED only.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Dict, Iterable, List, Optional, Tuple

# Broken ligature code points observed in the Morson Earthen catalogue.
LIGATURE_MAP = {
    "ǟ": "fi",   # "Vitriǟed"  -> Vitrified,  "ǟnishes" -> finishes
    "Ǡ": "fl",   # "reǠects"   -> reflects,   "Ǡoors"   -> floors
    "Ľ": "fl",   # "Ľawless"   -> flawless (second font)
    "ǝ": "ff",   # "Eǝortlessly" -> Effortlessly
}

_SIZE_RE = re.compile(r"(\d{2,4}(?:\.\d+)?)\s*[xX×]\s*(\d{2,4}(?:\.\d+)?)")


def clean_ws(text: Optional[str]) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def repair_ligatures(text: Optional[str]) -> Tuple[str, bool]:
    """Return (repaired_text, changed). Only encoding damage is touched."""
    original = text or ""
    out = original
    for bad, good in LIGATURE_MAP.items():
        out = out.replace(bad, good)
    # Standard Unicode ligature glyphs (ﬁ ﬂ ﬀ ...) -> letters.
    out = unicodedata.normalize("NFKC", out)
    return out, out != original


def has_ligature_damage(text: Optional[str]) -> bool:
    return any(ch in (text or "") for ch in LIGATURE_MAP)


def name_key(text: Optional[str]) -> str:
    """Comparison key only (never stored as the name)."""
    return re.sub(r"[^a-z0-9]", "", (text or "").casefold())


def normalize_size(text: Optional[str]) -> Optional[str]:
    """'800x 1600mm' / '150 X 259' / '600x1200 mm' -> '800x1600mm'.

    Returns None when no WxH pair is present (never guesses a size).
    """
    m = _SIZE_RE.search(text or "")
    if not m:
        return None

    def num(v: str) -> str:
        f = float(v)
        return str(int(f)) if f == int(f) else str(f)

    return f"{num(m.group(1))}x{num(m.group(2))}mm"


def size_flags(size: Optional[str]) -> List[str]:
    """Flag sizes whose mm dimensions are not multiples of 5 (e.g. 150 X 259)."""
    flags: List[str] = []
    m = _SIZE_RE.search(size or "")
    if m:
        for part in (m.group(1), m.group(2)):
            try:
                if float(part) % 5 != 0:
                    flags.append(f"size_not_multiple_of_5:{part}")
            except ValueError:
                pass
    return flags


def strip_series_prefix(name: Optional[str], series: Optional[str]) -> Optional[str]:
    """'Grace Stone Bianco' minus 'Grace Stone' -> 'Bianco'. None if no prefix."""
    n, s = clean_ws(name), clean_ws(series)
    if n and s and n.casefold().startswith(s.casefold() + " "):
        rest = n[len(s):].strip()
        return rest or None
    return None


# ---- suspicion flags ------------------------------------------------------

def _levenshtein_le1(a: str, b: str) -> bool:
    if a == b:
        return False
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(1 for x, y in zip(a, b) if x != y) == 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    i = j = diffs = 0
    while i < len(short) and j < len(long_):
        if short[i] == long_[j]:
            i += 1
            j += 1
        else:
            diffs += 1
            j += 1
            if diffs > 1:
                return False
    return True


def spelling_variant_flags(
    names: Iterable[Tuple[str, str]],
    suspect_tokens: Optional[Dict[str, str]] = None,
    min_token_len: int = 4,
    rare_max: int = 2,
) -> Dict[str, List[str]]:
    """Flag suspected typos / spelling variants. Never changes any name.

    ``names`` is an iterable of (record_id, printed_name).
    Returns {record_id: [flags]}.
      * possible_spelling_variant:<a>~<b>  -- two tokens in the same catalogue
        differ by exactly one letter (Artic/Arctic, Grey/Gray).
      * suspected_typo:<tok>->?<hint>       -- profile-supplied suspects
        (hypotheses taken from the audit, e.g. Send -> Sand).
    """
    suspect_tokens = {k.casefold(): v for k, v in (suspect_tokens or {}).items()}
    items = [(rid, clean_ws(n)) for rid, n in names if n]
    tokens: Dict[str, int] = {}
    unique_names = {n.casefold(): n for _, n in items}      # count each printed name once
    for n in unique_names.values():
        for t in set(re.findall(r"[A-Za-z]+", n)):
            if len(t) >= min_token_len:
                tokens[t.casefold()] = tokens.get(t.casefold(), 0) + 1
    token_list = sorted(tokens)
    variant_of: Dict[str, List[str]] = {}
    for i, a in enumerate(token_list):
        for b in token_list[i + 1:]:
            # two common spellings (e.g. Grey 12x / Gray 9x) are a style choice,
            # not a typo; only flag when the rarer token is itself rare.
            if _levenshtein_le1(a, b) and min(tokens[a], tokens[b]) <= rare_max:
                variant_of.setdefault(a, []).append(b)
                variant_of.setdefault(b, []).append(a)

    out: Dict[str, List[str]] = {}
    for rid, n in items:
        flags: List[str] = []
        for t in re.findall(r"[A-Za-z]+", n):
            tl = t.casefold()
            for other in variant_of.get(tl, []):
                flags.append(f"possible_spelling_variant:{tl}~{other}")
            if tl in suspect_tokens:
                flags.append(f"suspected_typo:{tl}->?{suspect_tokens[tl]}")
        if flags:
            out[rid] = sorted(set(out.get(rid, []) + flags))
    return out
