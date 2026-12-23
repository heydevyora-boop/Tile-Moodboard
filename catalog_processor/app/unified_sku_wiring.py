"""Apply the approved SKU rules (app/unified_sku.py) to unified product records.

Local and pure: no Google, Drive, ERP or backend import, no file written.

* Only `tile` records are candidates. Scene references and images without metadata get
  sku_status "not_applicable" and stay blank.
* A SKU is set only when unified_sku generated one. Missing, ambiguous, unmapped and
  collision rows keep product_code = None (blank); the reason is in sku_status / sku_issues.
* Repeated records of the same product keep their OWN record (never merged) and share the SKU;
  `sku_repeat_of` points to the first one.
* Collisions are checked across every record passed in, so call it with the records of ALL
  catalogues of a dataset (or pass `existing` = {sku: identity} from earlier runs).
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.unified_join import FLAG_NAME_NEEDS_REVIEW
from app.unified_sku import ST_UNCONFIRMED_NAME, assign_skus, load_dictionary


def sku_fields(rec) -> Dict[str, Any]:
    return {"brand": rec.brand, "product_name": rec.product_name, "collection": rec.collection,
            "size": rec.size, "finish": rec.finish, "colour_variant": rec.colour_variant}


def sku_identity(rec) -> Tuple[str, ...]:
    """The identity tuple assign_skus compares (normalised: case, spacing, None). Register accepted SKUs with THIS, so the same
    product met again is a repeat, never a collision with itself."""
    from app.unified_sku import _identity
    return _identity(sku_fields(rec))


def apply_skus_to_products(products: Iterable[Any], dic: Optional[Dict[str, Any]] = None,
                           existing: Optional[Dict[str, Tuple[str, ...]]] = None) -> Dict[str, Any]:
    products: List[Any] = list(products)
    dic = dic or load_dictionary()
    tiles = [p for p in products if p.record_type == "tile"]
    for p in products:                                    # reset: idempotent, order independent
        p.product_code, p.sku_status, p.sku_issues, p.sku_candidate, p.sku_repeat_of = None, "not_applicable", [], None, None
    results, report = assign_skus([sku_fields(p) for p in tiles], dic=dic, existing=existing)
    for p, r in zip(tiles, results):
        if r.sku and FLAG_NAME_NEEDS_REVIEW in (getattr(p, "flags", None) or []):
            # The Product Name on this row was read but not confirmed, so it is written to the sheet with
            # needs_review. A SKU is a commercial code that must not change later, so it is held as a candidate
            # until a person confirms the name -- the owner's rule: never a SKU from unconfirmed metadata.
            r.candidate_sku, r.sku = r.sku, None
            r.status = ST_UNCONFIRMED_NAME
            r.issues = list(r.issues) + ["product name read but not confirmed (flag name_needs_review)"]
        p.product_code = r.sku
        p.sku_status = r.status
        p.sku_issues = list(r.issues)
        p.sku_candidate = r.candidate_sku
        if r.repeated_product_of is not None:
            p.sku_repeat_of = tiles[r.repeated_product_of].unified_id
    report["non_tile_records"] = len(products) - len(tiles)
    return report
