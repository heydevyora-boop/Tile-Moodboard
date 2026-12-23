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
    COLOUR       OPTIONAL. Present only when the source gives a colour: the Colour field
                 and/or an explicitly printed colour word in the product name (Option B),
                 mapped ONLY through the approved dictionary. Omitted entirely otherwise
                 (no NA / XX / 00 / blank placeholder).

Example: SE-ORA-UN-1200X1800-MAT-CRM  (colour known)   SE-ORA-UN-1200X1800-MAT (no colour)

Rules enforced here:
  * nothing is invented. Brand, product, collection, size and finish are mandatory;
    if one is missing or unusable NO SKU is produced and the reason is reported.
  * a colour that IS printed but has no entry in the dictionary withholds the SKU
    (reported for approval). It is never dropped silently and never abbreviated by guess.
  * Option B (colour printed in the product name): a whole word of the product name that is an
    approved colour word supplies the colour segment. Name and Colour field must agree: the same
    code is added once (never duplicated); different codes, or several different colour words in
    one name, withhold the SKU as a colour conflict. A trailing name word that is NOT an approved
    colour but distinguishes the product from siblings of the same range (same brand, collection,
    size, finish and identical leading words, e.g. "Craft Dior Thunder" next to "Craft Dior Grey")
    is an unapproved variant: the SKU is withheld, never guessed. The printed product name is never
    changed or corrected.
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
ST_CONFLICT = "colour_conflict"
#: every segment was there, but the Product Name itself is not confirmed yet: the SKU waits as a candidate
ST_UNCONFIRMED_NAME = "name_not_confirmed"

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


_NAME_SPLIT = re.compile(r"[\s,/;&+()_\-]+")


def name_colour_tokens(product_name: Optional[str], dic: Dict[str, Any]) -> List[Tuple[str, str]]:
    """[(word as printed, abbreviation)] for whole words of the name that are approved colour words."""
    out = []
    for w in _NAME_SPLIT.split(str(product_name or "")):
        k = word_key(w)
        if k and k in dic["colours"]:
            out.append((w, dic["colours"][k]))
    return out


def resolve_colour_for_row(fields: Dict[str, Any], dic: Dict[str, Any]) -> Tuple[Optional[str], List[str], Dict[str, Any]]:
    """Combine the Colour field and the colour word printed in the product name.

    -> (abbr or None, problems, info). One code from both sources is added once; nothing is guessed.
    """
    field_abbr, fproblem, field_present = resolve_colour(fields.get("colour_variant"), dic)
    tokens = name_colour_tokens(fields.get("product_name"), dic)
    codes = sorted({a for _, a in tokens})
    info = {"colour_field_present": field_present, "name_colour_tokens": [w for w, _ in tokens],
            "colour_source": None}
    problems: List[str] = []
    if fproblem:
        problems.append(fproblem)                                   # present but unmapped: withhold
    if len(codes) > 1:
        problems.append("colour conflict: product name carries several colour words "
                        f"({', '.join(w for w, _ in tokens)} -> {', '.join(codes)})")
    elif codes and field_abbr and codes[0] != field_abbr:
        problems.append(f"colour conflict: product name says {tokens[0][0]!r} ({codes[0]}) but the colour field says "
                        f"{str(fields.get('colour_variant')).strip()!r} ({field_abbr})")
    if problems:
        return None, problems, info
    if field_abbr and codes:
        info["colour_source"] = "name+field"
    elif field_abbr:
        info["colour_source"] = "field"
    elif codes:
        info["colour_source"] = "name"
    return (field_abbr or (codes[0] if codes else None)), [], info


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
    colour, cproblems, colour_info = resolve_colour_for_row(fields, dic)
    problems.extend(cproblems)

    res.segments = {"brand": brand2, "product": product3, "collection": coll2, "size": size, "finish": finish,
                    "colour": colour, "product_word_skipped": skipped_word,
                    "colour_source": colour_info["colour_source"],
                    "colour_words_in_name": ", ".join(colour_info["name_colour_tokens"]) or None}
    if problems:
        ambiguous = any("several finish types" in p or "no finish type" in p for p in problems)
        unmapped = any("not in dictionary" in p for p in problems)
        conflict = any(p.startswith("colour conflict") for p in problems)
        res.status = (ST_CONFLICT if conflict else ST_AMBIGUOUS if ambiguous and not unmapped
                      else (ST_UNMAPPED if unmapped else ST_MISSING))
        res.issues = problems
        return res

    parts = [brand2, product3, coll2, size, finish] + ([colour] if colour else [])
    # identity = the printed values plus the colour code actually used (name and field agree), so the
    # same product listed with and without the colour field is one product, not a collision
    res.identity = res.identity[:-1] + (colour or "",)
    res.candidate_sku = "-".join(parts)
    res.sku = res.candidate_sku
    res.status = ST_GENERATED
    return res


def _norm_text(v: Any) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip().casefold()


def _name_words(fields: Dict[str, Any]) -> List[str]:
    """Words of the product name after skipping a first word that repeats the printed collection's first word."""
    pw, cw = str(fields.get("product_name") or "").split(), str(fields.get("collection") or "").split()
    if pw and cw and word_key(pw[0]) and word_key(pw[0]) == word_key(cw[0]):
        pw = pw[1:]
    return pw


def _family(fields: Dict[str, Any], dic: Dict[str, Any]) -> Tuple[str, ...]:
    """Records of one range: same brand, collection, size and finish."""
    fin, _ = resolve_finish(fields.get("finish"), dic)
    return (_norm_text(fields.get("brand")), _norm_text(fields.get("collection")),
            format_size(fields.get("size")) or _norm_text(fields.get("size")), fin or _norm_text(fields.get("finish")))


def _flag_unapproved_variants(rows: List[Dict[str, Any]], results: List["SkuResult"], dic: Dict[str, Any]) -> None:
    """Withhold a record whose only distinguishing trailing word is not an approved colour.

    "Craft Dior Thunder" next to "Craft Dior Grey": same range, identical leading words, different last word.
    Grey is approved (GRY); Thunder is not, so its SKU is withheld instead of silently becoming the
    colourless SKU of the range. Names with no sibling, or with an approved colour, are untouched.
    """
    words = [_name_words(r) for r in rows]
    fam = [_family(r, dic) for r in rows]
    by_base: Dict[Tuple[Any, ...], List[int]] = {}
    for i, w in enumerate(words):
        if len(w) >= 2:
            by_base.setdefault((fam[i], len(w), tuple(word_key(x) for x in w[:-1])), []).append(i)
    for i, res in enumerate(results):
        if res.candidate_sku is None or res.segments.get("colour") or len(words[i]) < 2:
            continue
        last = words[i][-1]
        if not word_key(last):
            continue
        sibs = [j for j in by_base.get((fam[i], len(words[i]), tuple(word_key(x) for x in words[i][:-1])), [])
                if j != i and word_key(words[j][-1]) != word_key(last)]
        if sibs:
            res.segments["would_be_sku"] = res.candidate_sku
            res.segments["variant_word"] = last
            res.candidate_sku, res.sku, res.status = None, None, ST_UNMAPPED
            res.issues = [f"variant not in approved colour dictionary: {last!r} (same range as "
                          f"{', '.join(repr(' '.join(words[j])) for j in sorted(sibs)[:3])})"]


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
    _flag_unapproved_variants(rows, results, dic)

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
    variants = sorted({r.segments["variant_word"] for r in results if r.segments.get("variant_word")})
    unmapped_finish = sorted({p for r in results for p in r.issues if p.startswith("finish word(s) not in dictionary")})
    report = {
        "rows": len(results), "status_counts": counts, "skus_accepted": len(accepted),
        "unique_skus_accepted": len(set(accepted)),
        "repeated_product_rows": sum(1 for r in results if r.repeated_product_of is not None),
        "collision_groups": collision_groups, "colours_awaiting_dictionary_entry": unmapped_colours,
        "finish_values_awaiting_dictionary_entry": unmapped_finish,
        "variants_awaiting_dictionary_entry": variants,
        "colour_conflict_rows": sum(1 for r in results if r.status == ST_CONFLICT),
        "dictionary_version": dic.get("version"),
    }
    return results, report
