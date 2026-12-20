"""Record schema for the product / design name extraction engine.

This module is self-contained and read-only with respect to everything else in
``catalog_processor``: it does not import the image-extraction pipeline, the
Gemini service, Google Sheets/Drive helpers or any ERP/CASA client.

One ``NameRecord`` describes ONE tile image (or one scene reference) found on
ONE catalogue page. Series name, product name, colour/variant and size are
always separate fields. Anything that could not be read or could not be tied
to the tile with reliable evidence is left ``None`` and explained in ``flags``
and ``evidence`` -- it is never guessed.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

# ---- record types ---------------------------------------------------------
RECORD_TILE = "tile"                      # an extracted tile image
RECORD_SCENE = "scene_reference"          # room/scene photo that names a tile

# ---- verification status --------------------------------------------------
# verified     : name printed directly next to / under exactly this tile.
# structural   : one caption covers several tiles and independent evidence
#                (e.g. "Comes with N Faces" == number of tiles) supports it.
# needs_review : name could not be tied to this tile with reliable evidence,
#                or the read is low-confidence / suspicious.
# missing_name : no name could be found for this tile.
STATUS_VERIFIED = "verified"
STATUS_STRUCTURAL = "structural"
STATUS_NEEDS_REVIEW = "needs_review"
STATUS_MISSING = "missing_name"
ALL_STATUSES = (STATUS_VERIFIED, STATUS_STRUCTURAL, STATUS_NEEDS_REVIEW, STATUS_MISSING)

# ---- extraction methods ---------------------------------------------------
METHOD_TEXT = "Text"
METHOD_OCR = "OCR"
METHOD_GEMINI = "Gemini"
METHOD_NONE = "None"


@dataclass
class NameRecord:
    record_id: str
    catalog_id: str
    pdf_name: str
    page: int
    record_type: str = RECORD_TILE
    tile_index: Optional[int] = None          # order on the page (left->right, top->bottom)
    bbox: Optional[List[float]] = None        # tile rectangle on the page (pt)

    # --- image -------------------------------------------------------------
    image_file: Optional[str] = None          # path relative to the run directory
    image_source: Optional[str] = None        # "xref" (original bytes) | "clip_render"
    image_note: Optional[str] = None          # e.g. orientation fix applied

    # --- metadata (always separate fields) ---------------------------------
    brand: Optional[str] = None
    collection: Optional[str] = None
    series_name: Optional[str] = None
    product_name: Optional[str] = None
    colour_variant: Optional[str] = None
    size: Optional[str] = None                # normalised, e.g. "800x1600mm"
    thickness: Optional[str] = None
    finish: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)  # faces, packing, shade, ...

    # --- provenance --------------------------------------------------------
    raw_text: Dict[str, Optional[str]] = field(default_factory=dict)  # as printed
    method: str = METHOD_NONE
    confidence: float = 0.0
    status: str = STATUS_MISSING
    flags: List[str] = field(default_factory=list)
    candidate_names: List[str] = field(default_factory=list)  # hints only, NOT assertions
    evidence: str = ""
    evidence_bboxes: Dict[str, List[float]] = field(default_factory=dict)
    variant_group: Optional[str] = None       # same product, several sizes

    # --- catalogue / collection separation (Step 2) --------------------------
    # catalogue_name: the catalogue the PDF belongs to (from the PDF title / file
    #   name via the profile). Never derived from `collection`.
    # collection: a collection / sub-collection name ONLY when it is actually
    #   printed in the source. `collection_raw` keeps the printed text exactly as
    #   found and `collection_source_page` the page it was found on. All three are
    #   None when the source prints no collection; nothing is inferred or copied
    #   from the catalogue name.
    # product_code: SKU / product code printed in the source. The name modules
    #   have no extraction logic for it yet, so it stays None unless a later
    #   step supplies a real source (never invented).
    catalogue_name: Optional[str] = None
    collection_raw: Optional[str] = None
    collection_source_page: Optional[int] = None
    product_code: Optional[str] = None

    def add_flag(self, flag: str) -> None:
        if flag not in self.flags:
            self.flags.append(flag)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def new_record_id(catalog_id: str, page: int, tile_index: Optional[int], rtype: str) -> str:
    """Deterministic id so re-running on the same input yields the same ids."""
    tag = "s" if rtype == RECORD_SCENE else "t"
    idx = 0 if tile_index is None else tile_index
    return f"{catalog_id}:p{page:03d}:{tag}{idx}"
