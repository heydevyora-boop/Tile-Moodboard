"""Image <-> metadata association for the unified pipeline.

Only geometry is used: a name record (from the product_name_* modules) belongs
to an extracted image when the page matches AND the record's tile box overlaps
one of the image's placements on that page (IoU >= MIN_IOU). Nothing is ever
assigned by "nearest caption" guessing.

Rules (uncertain => needs_review, never a silent guess):
  * the image has no overlapping name record  -> image_without_metadata, needs_review
  * several name records with DIFFERENT names/sizes claim one image -> conflict,
    names kept only as candidates, needs_review
  * the name record was read but not confirmed -> the name IS written (Product Name must reach the sheet) and
    the row carries verification_status=needs_review, the flag name_needs_review and the name in candidates
  * the name record read nothing at all -> name stays empty, needs_review (never a guess)
  * verified / structural name records keep their own status; the association
    basis (the IoU) is written to the record.
Duplicates are flagged, never removed (the extractors keep them):
  * identical image content (SHA-256) -> duplicate_of the first occurrence
  * same product name + size on the same page with different content -> flagged
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from app.unified_record import UnifiedProduct, set_collection

MIN_IOU = 0.5
#: the Product Name on this row was read but not confirmed: it is written, and this says a person should check it
FLAG_NAME_NEEDS_REVIEW = "name_needs_review"
#: a reading that CONTRADICTS another reading of the same label. One unconfirmed reading is still what the page
#: says and is written; two readings that differ are not, because writing one would be choosing between them.
CONTESTED = ("gemini_reads_disagree:name", "ocr_gemini_disagree:name")


def contested(rec: Dict[str, Any]) -> bool:
    return any(f in CONTESTED for f in (rec.get("flags") or []))
RECOVERED_BBOX_CONFIDENCE_CAP = 0.90   # a recovered position is weaker evidence than an extractor-supplied one


@dataclass
class ExtractedImage:
    original_page: int
    image_index: int
    file: str
    sha256: str
    width: int
    height: int
    xref: Optional[int] = None
    bboxes: List[Tuple[float, float, float, float]] = field(default_factory=list)   # page placements
    bbox_recovered: bool = False                    # True when bboxes came from app/unified_bbox_recovery (pixel proof)
    bbox_recovery_score: Optional[float] = None


def iou(a, b) -> float:
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def best_overlap(image: ExtractedImage, name_bbox) -> float:
    if not image.bboxes or not name_bbox:
        return 0.0
    return max(iou(b, name_bbox) for b in image.bboxes)


def validate_association(image: ExtractedImage, name_rec: Dict[str, Any]) -> Tuple[bool, float]:
    """True only when the page matches and the geometry overlaps enough."""
    if int(name_rec.get("page", -1)) != image.original_page:
        return False, 0.0
    o = best_overlap(image, name_rec.get("bbox"))
    return o >= MIN_IOU, round(o, 3)


def _key(rec: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    return (rec.get("product_name") or "").strip().lower() or None, rec.get("size")


def join(images: List[ExtractedImage], name_records: List[Dict[str, Any]], *, catalog_id: str, pdf_name: str,
         catalogue_name: str, catalogue_source: str, collection_printed: Optional[str] = None,
         collection_evidence: Optional[str] = None, profile_collection_hint: Optional[str] = None
         ) -> Tuple[List[UnifiedProduct], Dict[str, Any]]:
    claims: Dict[int, List[Tuple[Dict[str, Any], float]]] = {i: [] for i in range(len(images))}
    claimed_names = set()
    for ni, nr in enumerate(name_records):
        for ii, img in enumerate(images):
            ok, o = validate_association(img, nr)
            if ok:
                claims[ii].append((nr, o))
                claimed_names.add(ni)

    out: List[UnifiedProduct] = []
    for ii, img in enumerate(images):
        uid = f"{catalog_id}:p{img.original_page:03d}:i{img.image_index:02d}"
        rec = UnifiedProduct(
            unified_id=uid, catalogue_name=catalogue_name, catalogue_source=catalogue_source, pdf_name=pdf_name,
            original_page=img.original_page, image_index=img.image_index, image_file=img.file,
            image_sha256=img.sha256, image_width=img.width, image_height=img.height,
            profile_collection_hint=profile_collection_hint)
        cl = claims[ii]
        if not cl:
            rec.record_type = "image_without_metadata"
            rec.verification_status = "needs_review"
            rec.association_basis = "no name record overlaps this image"
            rec.add_flag("no_metadata_for_image")
            out.append(rec)
            continue

        kinds = {c[0].get("record_type") for c in cl}
        distinct = {_key(c[0]) for c in cl}
        rec.record_type = "scene_reference" if kinds == {"scene_reference"} else "tile"
        rec.name_record_id = ", ".join(sorted(c[0]["record_id"] for c in cl))
        if len(kinds) > 1 or len(distinct) > 1:
            rec.verification_status = "needs_review"
            rec.association_basis = f"conflict: {len(cl)} name records overlap this image"
            rec.add_flag("association_conflict")
            rec.candidate_names = sorted({c[0].get("product_name") for c in cl if c[0].get("product_name")})
            out.append(rec)
            continue

        nr, o = max(cl, key=lambda c: c[1])
        rec.association_basis = f"page={img.original_page}; bbox_iou={o}"
        if img.bbox_recovered:       # position proven by pixels, not supplied by the extractor
            rec.association_basis += f"; bbox recovered by pixel match (score={img.bbox_recovery_score})"
            rec.add_flag("bbox_recovered_by_pixel_match")
        rec.series_name = nr.get("series_name")
        rec.brand = nr.get("brand")
        rec.size = nr.get("size")
        rec.thickness = nr.get("thickness")
        rec.finish = nr.get("finish")
        rec.colour_variant = nr.get("colour_variant")
        raw = nr.get("raw_text") or {}
        rec.printed_text = " | ".join(f"{k}: {v}" for k, v in raw.items() if v and str(v).strip())
        sub = (nr.get("extra") or {}).get("sub_collection")
        rec.sub_collection = str(sub).strip() if sub and str(sub).strip() else None
        rec.method = nr.get("method")
        rec.confidence = nr.get("confidence")
        if img.bbox_recovered and rec.confidence is not None:
            rec.confidence = min(float(rec.confidence), RECOVERED_BBOX_CONFIDENCE_CAP)
        rec.candidate_names = list(nr.get("candidate_names") or [])
        status = nr.get("status") or "needs_review"
        if nr.get("product_name") and not contested(nr):
            # A name that was READ off the catalogue is written to the row, whatever confidence the reading
            # carries. The owner's rule is that Product Name must reach the sheet for every product, and the
            # uncertainty is not lost: it is carried by Verification Status, Candidate Names and the flags, which
            # is what those columns are for. Nothing is invented here -- a name only reaches this point after the
            # shared rules refused the brand, the series line, a size, a badge and the rest.
            rec.product_name = nr["product_name"]
            if status in ("verified", "structural"):
                rec.verification_status = status
            else:
                rec.verification_status = "needs_review"
                rec.add_flag(FLAG_NAME_NEEDS_REVIEW)
                rec.candidate_names = sorted(set(rec.candidate_names) | {nr["product_name"]})
        else:        # nothing was read, or two readings of the same label differ: never choose one, never guess
            rec.product_name = None
            rec.verification_status = "needs_review"
            if nr.get("product_name"):
                rec.candidate_names = sorted(set(rec.candidate_names) | {nr["product_name"]})
        for f in nr.get("flags") or []:
            rec.add_flag(f)
        set_collection(rec, collection_printed, collection_evidence)
        if rec.collection is None and nr.get("collection") and nr.get("collection_source_page"):
            # collection printed in the source, found by the name module WITH its page evidence
            set_collection(rec, nr["collection"],
                           f"printed, page {nr['collection_source_page']}: {nr.get('collection_raw') or nr['collection']}")
        out.append(rec)

    # duplicate prevention: flag only
    first_by_hash: Dict[str, str] = {}
    first_by_key: Dict[Tuple[int, Optional[str], Optional[str]], str] = {}
    for rec in out:
        if rec.image_sha256 in first_by_hash:
            rec.duplicate_of = first_by_hash[rec.image_sha256]
            rec.add_flag("duplicate_content")
        else:
            first_by_hash[rec.image_sha256] = rec.unified_id
        k = (rec.original_page,) + _key({"product_name": rec.product_name, "size": rec.size})
        if rec.product_name and k in first_by_key and not rec.duplicate_of:
            rec.add_flag(f"duplicate_name_size_of:{first_by_key[k]}")
        elif rec.product_name:
            first_by_key.setdefault(k, rec.unified_id)

    unmatched_names = [name_records[i] for i in range(len(name_records)) if i not in claimed_names]
    report = {
        "images": len(images), "name_records": len(name_records),
        "images_with_metadata": sum(1 for r in out if r.record_type != "image_without_metadata"),
        "images_without_metadata": sum(1 for r in out if r.record_type == "image_without_metadata"),
        "conflicts": sum(1 for r in out if "association_conflict" in r.flags),
        "duplicate_content": sum(1 for r in out if r.duplicate_of),
        "name_records_without_image": [
            {"record_id": n.get("record_id"), "page": n.get("page"), "product_name": n.get("product_name"),
             "status": n.get("status")} for n in unmatched_names],
    }
    return out, report
