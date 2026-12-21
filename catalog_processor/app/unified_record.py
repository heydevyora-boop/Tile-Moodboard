"""Unified product record: one extracted tile image + its metadata.

Phase 1 (local, dry-run). Catalogue and collection are SEPARATE fields:

  catalogue_name  the catalogue the PDF belongs to (from the PDF file name or an
                  explicit caller value). Always present, always recorded with
                  its source.
  collection      a collection / sub-collection name ONLY when it is actually
                  printed in the source (caller passes `collection_printed`
                  together with its page evidence). Never inferred, never copied
                  from the catalogue name, never taken from a profile default.
                  Absent -> None and the field is reported as missing.

A profile's static `collection` value is kept only as `profile_collection_hint`
(informational, not trusted) so nothing is silently promoted to "collection".
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

# fields whose absence is reported (a missing value is reported, never guessed)
REPORTED_FIELDS = ("product_name", "brand", "collection", "size", "thickness", "finish", "colour_variant")

UNIFIED_STAGING_COLUMNS = [
    "Unified ID", "Catalogue", "Catalogue Source", "PDF Name", "Original Page", "Image Index",
    "Image File", "Image SHA256", "Drive Link", "Drive Link Status",
    "Product Name", "Series", "Colour / Variant", "Brand", "Collection", "Collection Source",
    "Size", "Thickness", "Finish", "Method", "Confidence", "Verification Status",
    "Association Basis", "Flags", "Candidate Names", "Missing Fields", "Duplicate Of", "Notes",
    # appended at the END so every earlier column keeps its position
    "Product Code / SKU", "SKU Status", "SKU Issues",
]


def catalogue_from_pdf_name(pdf_name: str) -> str:
    """Catalogue name as it appears in the file name (no inference beyond cleaning separators)."""
    stem = os.path.splitext(os.path.basename(pdf_name))[0]
    stem = re.sub(r"^[0-9a-f]{8}-", "", stem)            # upload prefix, if any
    return re.sub(r"[_\s]+", " ", stem).strip()


@dataclass
class UnifiedProduct:
    unified_id: str
    catalogue_name: str
    catalogue_source: str
    pdf_name: str
    original_page: int
    image_index: int
    image_file: str
    image_sha256: str
    image_width: int = 0
    image_height: int = 0
    record_type: str = "tile"                  # tile | scene_reference | image_without_metadata
    drive_link: str = ""
    drive_link_status: str = "DRY_RUN_NOT_UPLOADED"
    product_name: Optional[str] = None
    series_name: Optional[str] = None
    colour_variant: Optional[str] = None
    brand: Optional[str] = None
    collection: Optional[str] = None
    collection_source: Optional[str] = None
    profile_collection_hint: Optional[str] = None
    size: Optional[str] = None
    thickness: Optional[str] = None
    finish: Optional[str] = None
    method: Optional[str] = None
    confidence: Optional[float] = None
    verification_status: str = "needs_review"
    association_basis: str = "none"
    flags: List[str] = field(default_factory=list)
    candidate_names: List[str] = field(default_factory=list)
    duplicate_of: Optional[str] = None
    name_record_id: Optional[str] = None
    notes: str = ""
    # Generated SKU (app/unified_sku.py). None = withheld / not applicable; never a placeholder.
    product_code: Optional[str] = None
    sku_status: str = "not_applicable"         # generated | missing_fields | unmapped_values | ambiguous_finish
                                               # | collision | not_applicable (scene / image without metadata)
    sku_issues: List[str] = field(default_factory=list)
    sku_candidate: Optional[str] = None        # what the SKU would have been (collision review); not exported
    sku_repeat_of: Optional[str] = None        # unified_id of the first record of the SAME product (kept as own record)
    # as printed in the catalogue, exactly as the name engine read it (never composed / corrected)
    printed_text: str = ""
    sub_collection: Optional[str] = None       # only when the engine record carries one; never inferred

    @property
    def missing_fields(self) -> List[str]:
        return [f for f in REPORTED_FIELDS if not getattr(self, f)]

    def add_flag(self, flag: str) -> None:
        if flag not in self.flags:
            self.flags.append(flag)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["missing_fields"] = self.missing_fields
        return d

    def to_staging_row(self) -> List[Any]:
        return [
            self.unified_id, self.catalogue_name, self.catalogue_source, self.pdf_name, self.original_page,
            self.image_index, self.image_file, self.image_sha256, self.drive_link, self.drive_link_status,
            self.product_name or "", self.series_name or "", self.colour_variant or "", self.brand or "",
            self.collection or "", self.collection_source or "", self.size or "", self.thickness or "",
            self.finish or "", self.method or "", "" if self.confidence is None else self.confidence,
            self.verification_status, self.association_basis, "; ".join(self.flags),
            "; ".join(self.candidate_names), ", ".join(self.missing_fields), self.duplicate_of or "", self.notes,
            self.product_code or "", self.sku_status, "; ".join(self.sku_issues),
        ]


def set_collection(rec: UnifiedProduct, collection_printed: Optional[str], evidence: Optional[str]) -> None:
    """Assign collection ONLY from printed text that comes with evidence."""
    value = (collection_printed or "").strip()
    if value and evidence:
        rec.collection = value
        rec.collection_source = evidence
    elif value and not evidence:
        rec.add_flag("collection_without_evidence_ignored")
