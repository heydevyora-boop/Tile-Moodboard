"""Strict, deterministic SKU generation for catalogue products.

Approved format (do not change without approval):

    BRAND2-PRODUCT3-COLLECTION2-SIZE-FINISH[-COLOUR]

    BRAND2       first 2 letters of the brand name
    PRODUCT3     first 3 letters of the product name. Approved exception: when the FIRST
                 WORD of the product name equals the first word of the printed collection
                 (\"Craft Dior Grey\" in \"Craft Collection\") that redundant word is skipped
                 and the 3 letters come from the rest (DIO). Applied always, not only on
                 collision. The stored product name is never changed.
    COLLECTION2  first 2 letters of the PRINTED collection / sub-collection name
    SIZE         e.g. 1200X1800
    FINISH       standardised finish abbreviation (config/sku_dictionary.json)
    COLOUR       OPTIONAL. Present only when the source gives a colour. Omitted
                 entirely otherwise (no NA / XX / 00 / blank placeholder).

Example: SE-ORA-UN-1200X1800-MAT-CRM  (colour known)   SE-ORA-UN-1200X1800-MAT (no colour)

Rules enforced here:
  * nothing is invented. Brand, product, collection, size and finish are mandatory;
    if one is missing or unusable NO SKU is produced and the reason is reported.
  * a colour that IS printed but has no entry in the dictionary withholds the SKU
    (reported for approval). It is never dropped silently and never abbreviated by guess.
  * a finish that cannot be reduced to exactly one dictionary finish type withholds the SKU.
  * uniqueness is checked across the whole dataset passed in (plus optional earlier
    SKUs). Two DIFFERENT products that would share a SKU are a collision: BOTH are
    withheld and reported; no suffix or alternative format is added, nothing is merged.
    The same product listed twice (identical source values) keeps the identical SKU
    and is only flagged as a repeated product.
  * deterministic and order independent: the same input always yields the same SKU.
  * the original extracted values are never modified; a result only carries a SKU.

Pure functions, no I/O except reading the dictionary file. No Google/ERP/production imports.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

DEFAULT_DICTIONARY = os.path.join(os.path.dirname(__file__), "..", "config", "sku_dictionary.json")

ST_GENERATED = "generated"
ST_MISSING = "missing_fields"
ST_UNMAPPED = "unmapped_values"
ST_AMBIGUOUS = "ambiguous_finish"
ST_COLLISION = "collision"

MANDATORY = ("brand", "product_name", "collection", "size", "finish")
_ABBR_RE = re.compile(r"^[A-Z0-9]{2,4}$")
_SIZE_RE = re.compile(r"^\s*(\d{2,4})\s*[xX\u00d7]\s*(\d{2,4})\s*(?:mm)?\s*$", re.I)


class DictionaryError(ValueError):
    pass


def load_dictionary(path: Optional[str] = None) -> Dict[str, Any]:
    with open(path or DEFAULT_DICTIONARY, encoding="utf-8") as f:
        d = json.load(f)
    for section in ("finish_types", "colours"):
        seen = {}
        for key, abbr in (d.get(section) or {}).items():
            if key != key.upper() or not re.fullmatch(r"[A-Z0-9]+", key):
                raise DictionaryError(f"{section}: key must be uppercase A-Z0-9: {key!r}")
            if not _ABBR_RE.match(abbr):
                raise DictionaryError(f"{section}: bad abbreviation {abbr!r} for {key!r}")
            seen[key] = abbr
        d[section] = seen
    both = set(d["finish_types"]) & set(d.get("finish_attributes_ignored_for_sku", []))
    if both:
        raise DictionaryError(f"words are both a finish type and an ignored attribute: {sorted(both)}")
    return d


def letters(text: Optional[str]) -> str:
    """Uppercase ASCII letters only (accents folded, spaces and symbols removed)."""
    if not text:
        return ""
    folded = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Za-z]", "", folded).upper()


def word_key(text: Optional[str]) -> str:
    """Uppercase alphanumeric word (for dictionary lookup)."""
    folded = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Za-z0-9]", "", folded).upper()


def product_segment(product_name: Optional[str], collection: Optional[str]) -> Tuple[str, Optional[str], Optional[str]]:
    """-> (PRODUCT3 letters (may be shorter than 3), problem, skipped_word).

    If the first word of the product name equals the first word of the printed collection
    (whole-word, accent/case-insensitive) it is skipped. Nothing is skipped otherwise.
    """
    pwords = str(product_name or "").split()
    cwords = str(collection or "").split()
    skipped = None
    if pwords and cwords and word_key(pwords[0]) and word_key(pwords[0]) == word_key(cwords[0]):
        skipped = pwords[0]
        pwords = pwords[1:]
    seg = letters(" ".join(pwords))[:3]
    problem = None
    if len(seg) < 3:
        problem = ("product name has fewer than 3 letters after skipping the redundant collection word "
                   f"{skipped!r}" if skipped else "product name has fewer than 3 letters")
    return seg, problem, skipped


def format_size(size: Optional[str]) -> Optional[str]:
    """'1200x1800mm' / '1200 X 1800' -> '1200X1800'. As printed order; None if not a WxH pair."""
    m = _SIZE_RE.match(size or "")
    return f"{int(m.group(1))}X{int(m.group(2))}" if m else None


def resolve_finish(finish: Optional[str], dic: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    """-> (abbreviation, problem). problem is a short reason when no SKU segment can be made."""
    if not (finish or "").strip():
        return None, "finish missing"
    tokens = [word_key(t) for t in re.split(r"[\s,/;&+]+", finish) if word_key(t)]
    types, unknown = [], []
    for t in tokens:
        if t in dic["finish_types"]:
            abbr = dic["finish_types"][t]
            if abbr not in types:
                types.append(abbr)
        elif t in set(dic.get("finish_attributes_ignored_for_sku", [])):
            continue
        else:
            unknown.append(t)
    if unknown:
        return None, f"finish word(s) not in dictionary: {', '.join(unknown)}"
    if not types:
        return None, "finish has no finish type in the dictionary (only attribute words)"
    if len(types) > 1:
        return None, f"finish names several finish types ({', '.join(types)}); cannot choose one"
    return types[0], None


def resolve_colour(colour: Optional[str], dic: Dict[str, Any]) -> Tuple[Optional[str], Optional[str], bool]:
    """-> (abbreviation, problem, colour_present). Absent colour is not a problem."""
    if not (colour or "").strip():
        return None, None, False
    key = word_key(colour)
    if key in dic["colours"]:
        return dic["colours"][key], None, True
    return None, f"colour not in dictionary: {colour.strip()!r}", True


@dataclass
class SkuResult:
    sku: Optional[str]
    status: str
    issues: List[str] = field(default_factory=list)
    segments: Dict[str, Optional[str]] = field(default_factory=dict)
    candidate_sku: Optional[str] = None
    identity: Tuple[str, ...] = ()
    repeated_product_of: Optional[int] = None      # index of the first row with identical source values
    collides_with: List[int] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"sku": self.sku, "status": self.status, "issues": self.issues, "segments": self.segments,
                "candidate_sku": self.candidate_sku, "repeated_product_of": self.repeated_product_of,
                "collides_with": self.collides_with}


def _identity(f: Dict[str, Any]) -> Tuple[str, ...]:
    norm = lambda v: re.sub(r"\s+", " ", str(v or "")).strip().casefold()
    return tuple(norm(f.get(k)) for k in ("brand", "product_name", "collection", "size", "finish", "colour_variant"))


def build_sku(fields: Dict[str, Any], dic: Optional[Dict[str, Any]] = None) -> SkuResult:
    """SKU for ONE record, before the dataset-wide uniqueness check."""
    dic = dic or load_dictionary()
    missing = [k for k in MANDATORY if not str(fields.get(k) or "").strip()]
    res = SkuResult(sku=None, status=ST_MISSING, identity=_identity(fields))
    if missing:
        res.issues = [f"missing mandatory field: {k}" for k in missing]
        return res

    brand2, coll2 = letters(fields["brand"])[:2], letters(fields["collection"])[:2]
    product3, pproblem, skipped_word = product_segment(fields["product_name"], fields["collection"])
    size = format_size(fields["size"])
    problems: List[str] = []
    if len(brand2) < 2:
        problems.append("brand has fewer than 2 letters")
    if pproblem:
        problems.append(pproblem)
    if len(coll2) < 2:
        problems.append("collection has fewer than 2 letters")
    if size is None:
        problems.append(f"size is not a WxH pair: {fields['size']!r}")
    finish, fproblem = resolve_finish(fields["finish"], dic)
    if fproblem:
        problems.append(fproblem)
    colour, cproblem, present = resolve_colour(fields.get("colour_variant"), dic)
    if cproblem:
        problems.append(cproblem)

    res.segments = {"brand": brand2, "product": product3, "collection": coll2, "size": size, "finish": finish,
                    "colour": colour, "product_word_skipped": skipped_word}
    if problems:
        ambiguous = any("several finish types" in p or "no finish type" in p for p in problems)
        unmapped = any("not in dictionary" in p for p in problems)
        res.status = ST_AMBIGUOUS if ambiguous and not unmapped else (ST_UNMAPPED if unmapped else ST_MISSING)
        res.issues = problems
        return res

    parts = [brand2, product3, coll2, size, finish] + ([colour] if present else [])
    res.candidate_sku = "-".join(parts)
    res.sku = res.candidate_sku
    res.status = ST_GENERATED
    return res


def assign_skus(rows: Iterable[Dict[str, Any]], dic: Optional[Dict[str, Any]] = None,
                existing: Optional[Dict[str, Tuple[str, ...]]] = None) -> Tuple[List[SkuResult], Dict[str, Any]]:
    """SKUs for a whole dataset with collision detection (order independent).

    rows: dicts with brand, product_name, collection, size, finish, colour_variant.
    existing: optional {sku: identity tuple} of SKUs already accepted elsewhere; a
    candidate equal to one of them but for a different product is a collision too.
    """
    dic = dic or load_dictionary()
    rows = list(rows)
    results = [build_sku(r, dic) for r in rows]

    by_sku: Dict[str, List[int]] = {}
    for i, r in enumerate(results):
        if r.candidate_sku:
            by_sku.setdefault(r.candidate_sku, []).append(i)

    collision_groups = []
    for sku, idxs in sorted(by_sku.items()):
        identities = {results[i].identity for i in idxs}
        other_identity = (existing or {}).get(sku)
        clash = len(identities) > 1 or (other_identity is not None and other_identity not in identities)
        if clash:
            for i in idxs:
                results[i].sku = None
                results[i].status = ST_COLLISION
                results[i].collides_with = [j for j in idxs if j != i and results[j].identity != results[i].identity]
                results[i].issues = [f"SKU {sku} would be shared by different products"]
            collision_groups.append({"sku": sku, "rows": idxs,
                                     "products": sorted({" | ".join(results[i].identity) for i in idxs}),
                                     "also_in_existing_dataset": other_identity is not None})
        else:
            first = {}
            for i in idxs:
                ident = results[i].identity
                if ident in first:
                    results[i].repeated_product_of = first[ident]
                else:
                    first[ident] = i

    accepted = [r.sku for r in results if r.sku]
    assert len(set(r.sku for r in results if r.sku and r.repeated_product_of is None)) == \
        len([1 for r in results if r.sku and r.repeated_product_of is None])
    counts: Dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    unmapped_colours = sorted({p.split(": ", 1)[1].strip("'") for r in results for p in r.issues
                               if p.startswith("colour not in dictionary")})
    unmapped_finish = sorted({p for r in results for p in r.issues if p.startswith("finish word(s) not in dictionary")})
    report = {
        "rows": len(results), "status_counts": counts, "skus_accepted": len(accepted),
        "unique_skus_accepted": len(set(accepted)),
        "repeated_product_rows": sum(1 for r in results if r.repeated_product_of is not None),
        "collision_groups": collision_groups, "colours_awaiting_dictionary_entry": unmapped_colours,
        "finish_values_awaiting_dictionary_entry": unmapped_finish,
        "dictionary_version": dic.get("version"),
    }
    return results, report
