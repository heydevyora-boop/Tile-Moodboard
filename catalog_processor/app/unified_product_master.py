"""UNIFIED_PRODUCT_MASTER schema, row builder and validation gate (LOCAL, pure, no Google imports).

SINGLE SOURCE OF TRUTH
----------------------
Existing image extractor  -> owns IMAGES only (file, size, hash, page position, Drive upload).
Unified Metadata Engine   -> owns ALL product text. Every text column below is read from a ``UnifiedProduct``
                             (the engine's record). The builder has NO parameter through which legacy
                             extractor / legacy MASTER text could enter: legacy data may only supply
                             identifiers (Product ID) and the Drive upload result (file id, URL).
Missing/uncertain metadata is written blank / ``needs_review`` with a reason. It is never filled from a legacy
source, never autocorrected, never invented, and a SKU exists only when the approved SKU rules produced one.

UPM-v2: the first 15 columns are the owner's required product fields. Product ID is the ONLY unique product identifier
(there is no Unified ID column); SKU stays a separate commercial code. A row without a printed Product Name is never written.
Reserved columns (Colour, Texture, Surface Type, Pattern / Design, Other Printed Attributes) are filled only if the
engine's record carries that attribute; today it does not, so they are blank -- never inferred.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

from app.unified_drive_handoff import DriveResult, LINKED_STATUSES, file_id_from_url
from app.unified_record import UnifiedProduct

UPM_TAB_NAME = "UNIFIED_PRODUCT_MASTER"          # default worksheet name
ENV_WORKSHEET = "UNIFIED_PRODUCT_MASTER_WORKSHEET"  # override WITHOUT a code change
UPM_SCHEMA_VERSION = "UPM-v2"

#: Tabs the new writer must never touch (existing production tabs + the staging tab).
PROTECTED_TABS = frozenset({"BRANDS", "CATALOGS", "MASTER", "SANITARY", "FAUCETS", "BASINS", "WC", "FLUSH_PLATES",
                            "SETTINGS", "UNIFIED_STAGING"})

#: UPM-v2. The first 15 columns are the owner's required product fields in the owner's order. There is NO separate
#: Unified ID and NO Image Index column: Product ID is the one unique product identifier (the row key).
UPM_FULL_COLUMNS: List[str] = [
    "Product ID", "Brand", "Product Name", "Catalogue", "Collection", "Sub-Collection", "Series", "Size", "Thickness",
    "Finish", "Colour / Variant", "Catalogue Page", "Product Code / SKU", "Drive Link", "Original Printed Text",
    # supporting / audit columns
    "PDF Name", "Image File", "Image SHA256", "Drive File ID", "Drive Link Status", "Catalogue Source",
    "Collection Source", "Method", "Confidence", "Verification Status", "Association Basis", "Flags",
    "Candidate Names", "Missing Fields", "Duplicate Of", "Notes", "SKU Status", "SKU Issues",
    "Image Format", "Image Width", "Image Height", "Bbox Recovered", "Needs Review", "Review Reason",
    "Original Printed Dimensions", "Normalized Dimensions", "Length", "Width", "Measurement Unit",
    "Colour", "Texture", "Surface Type", "Pattern / Design", "Other Printed Attributes",
    "Metadata Status", "Field Status", "Metadata Source", "Source Reference", "Extraction Timestamp", "Schema Version",
    "Extracted At",          # LAST on purpose: appended after the 34 existing sheet columns, never inserted in the middle
]
FULL_IDX: Dict[str, int] = {c: i for i, c in enumerate(UPM_FULL_COLUMNS)}
assert len(UPM_FULL_COLUMNS) == len(set(UPM_FULL_COLUMNS)) == 56

#: Computed internally (validation, review) but NEVER written to the Google Sheet: the owner removed these columns.
SHEET_EXCLUDED = frozenset({
    "Missing Fields", "Duplicate Of", "Notes", "SKU Status", "SKU Issues", "Image Format", "Image Width", "Image Height",
    "Bbox Recovered", "Needs Review", "Review Reason", "Texture", "Surface Type", "Pattern / Design",
    "Other Printed Attributes", "Metadata Status", "Field Status", "Metadata Source", "Source Reference",
    "Extraction Timestamp", "Schema Version",
})
#: What the sheet shows: header, row order and every sheet-side index.
UPM_COLUMNS: List[str] = [c for c in UPM_FULL_COLUMNS if c not in SHEET_EXCLUDED]
IDX: Dict[str, int] = {c: i for i, c in enumerate(UPM_COLUMNS)}
assert len(UPM_COLUMNS) == len(set(UPM_COLUMNS)) == 35 and UPM_COLUMNS[-1] == "Extracted At"
#: The sheet layout before "Extracted At" existed (34 columns). A tab that still has exactly this header is upgraded by
#: adding ONE header cell at the end; nothing else in the tab is touched.
PREVIOUS_COLUMNS: List[str] = UPM_COLUMNS[:-1]
assert len(PREVIOUS_COLUMNS) == 34


def project_row(full_row: Sequence[Any]) -> List[Any]:
    """Internal full row -> the row that is written to the sheet (owner-removed columns dropped, order kept)."""
    return [full_row[FULL_IDX[c]] for c in UPM_COLUMNS]

#: Excluded when deciding whether an existing row differs (a re-run must not rewrite unchanged rows).
VOLATILE_COLUMNS = ("Extracted At",)     # the extraction time never makes an otherwise identical row "changed"

#: The only metadata methods the engine produces (app.product_name_schema). Anything else is not engine output.
ENGINE_METHODS = {"Text", "OCR", "Gemini", "None", "", None}
#: The image extractor's own reading of the page, allowed ONLY for a catalogue no profile describes and only when the record
#: says so: method 'extractor', status needs_review and the flag. Those catalogues published nothing at all before; the owner
#: asked for the row, with the reading marked as the extractor's (see app/unified_extractor_names.py).
EXTRACTOR_METHOD = "extractor"
EXTRACTOR_FLAG = "name_read_by_image_extractor"
UNNAMED_FLAG = "product_name_not_printed"
METADATA_SOURCE = "unified_metadata_engine"

#: text fields whose per-field status is reported
FIELD_ATTRS = (("product_name", "product_name"), ("series", "series_name"), ("colour_variant", "colour_variant"),
               ("brand", "brand"), ("collection", "collection"), ("size", "size"), ("thickness", "thickness"),
               ("finish", "finish"))

ST_VERIFIED, ST_REVIEW, ST_MISSING = "verified", "needs_review", "missing"
ST_REJECTED, ST_NO_META = "rejected_association", "no_metadata"

_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*[xX\u00d7]\s*(\d+(?:\.\d+)?)\s*(mm|cm)?\s*$", re.I)
_SHA = re.compile(r"^[0-9a-f]{64}$")
_SKU = re.compile(r"^[A-Z0-9]+(-[A-Z0-9]+){4,5}$")


class WorksheetNameError(ValueError):
    """The configured worksheet name is unusable or would point at an existing production tab."""


_BAD_TITLE_CHARS = re.compile(r"[\[\]*?:/\\'\"!]")


def resolve_worksheet_name(env: Optional[Dict[str, str]] = None) -> str:
    """Worksheet for the new master data: ``UNIFIED_PRODUCT_MASTER_WORKSHEET`` or the default.

    Refuses (never silently falls back) a blank-after-strip override, an invalid Google tab title, and any name equal
    to an existing production/staging tab -- the writer must never be pointed at MASTER or friends by configuration."""
    import os
    source = os.environ if env is None else env
    raw = source.get(ENV_WORKSHEET)
    name = UPM_TAB_NAME if raw is None or str(raw).strip() == "" else str(raw).strip()
    if len(name) > 100 or _BAD_TITLE_CHARS.search(name):
        raise WorksheetNameError(f"invalid worksheet name {name!r}")
    if name.upper() in {t.upper() for t in PROTECTED_TABS}:
        raise WorksheetNameError(f"worksheet name {name!r} is a protected existing tab")
    return name


class AuthorityError(TypeError):
    """Something other than the Unified Metadata Engine's record tried to supply product text."""


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


#: Asia/Kolkata = UTC+05:30 all year (India has no daylight saving). A fixed offset is identical to the tz database entry and,
#: unlike ``zoneinfo``, needs no extra ``tzdata`` package on Windows.
IST = timezone(timedelta(hours=5, minutes=30), "Asia/Kolkata")
_IST_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+05:30$")


def now_ist() -> str:
    """Unambiguous ISO-8601 time in Asia/Kolkata, e.g. ``2026-12-22T14:38:25+05:30`` (the "Extracted At" column)."""
    return datetime.now(IST).isoformat(timespec="seconds")


def parse_dimensions(size: Optional[str]) -> Dict[str, str]:
    """Printed size -> normalized dims / length / width / unit. Only what the printed text states.

    * Normalized: ``<a>X<b>`` in printed order (same shape as the SKU size segment).
    * Length = the larger number, Width = the smaller (geometric, orientation is not inferred).
    * Unit only when printed (mm / cm); a bare ``800x1600`` has NO unit recorded.
    Anything not a plain pair -> all blank (the original printed text is kept in its own column)."""
    m = _SIZE.match(size or "")
    if not m:
        return {"normalized": "", "length": "", "width": "", "unit": ""}
    a, b = m.group(1), m.group(2)
    num = lambda s: f"{float(s):g}"
    hi, lo = (a, b) if float(a) >= float(b) else (b, a)
    return {"normalized": f"{num(a)}X{num(b)}", "length": num(hi), "width": num(lo),
            "unit": (m.group(3) or "").lower()}


def assert_metadata_authority(record: Any) -> UnifiedProduct:
    """Only the Unified Metadata Engine's record may feed text columns."""
    if not isinstance(record, UnifiedProduct):
        raise AuthorityError(f"product text must come from the Unified Metadata Engine record; got {type(record).__name__}")
    if record.method == EXTRACTOR_METHOD:
        if EXTRACTOR_FLAG not in record.flags or record.verification_status == "verified":
            raise AuthorityError("a name read by the image extractor must carry "
                                 f"{EXTRACTOR_FLAG!r} and must not claim 'verified'")
        return record
    if record.method not in ENGINE_METHODS:
        raise AuthorityError(f"metadata method {record.method!r} is not a Unified Metadata Engine method")
    return record


def field_statuses(p: UnifiedProduct) -> Dict[str, str]:
    present = ST_VERIFIED if p.verification_status == "verified" else ST_REVIEW
    return {name: (present if (getattr(p, attr) or "").strip() else ST_MISSING) for name, attr in FIELD_ATTRS}


def metadata_status(p: UnifiedProduct) -> str:
    if p.record_type != "tile":
        return ST_NO_META
    if "association_conflict" in p.flags:
        return ST_REJECTED
    if not (p.product_name or "").strip():
        return ST_MISSING
    return ST_VERIFIED if p.verification_status == "verified" else ST_REVIEW


def review_reason(p: UnifiedProduct, status: str) -> str:
    if status == ST_VERIFIED and not p.flags:
        return ""
    parts: List[str] = []
    if status != ST_VERIFIED:
        parts.append(f"status={status}")
    parts += [f"flag:{f}" for f in p.flags]
    if p.missing_fields:
        parts.append("missing:" + ",".join(p.missing_fields))
    parts += [f"sku:{i}" for i in p.sku_issues]
    if p.notes:
        parts.append(f"note:{p.notes}")
    return "; ".join(parts)


def _image_format(name: str) -> str:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return {"jpg": "jpeg"}.get(ext, ext)


def build_row(product: Any, *, product_id: Optional[str] = None, drive: Optional[DriveResult] = None,
              extracted_at: Optional[str] = None) -> List[Any]:
    """One UNIFIED_PRODUCT_MASTER row. Text from the engine record only; ``product_id`` and ``drive`` are
    identifiers / image-side data, never product text."""
    p = assert_metadata_authority(product)
    status = metadata_status(p)
    fs = field_statuses(p)
    dims = parse_dimensions(p.size)
    linked = bool(drive and drive.status in LINKED_STATUSES and drive.url)
    row: Dict[str, Any] = {
        "Product ID": product_id or "", "Brand": p.brand or "", "Product Name": p.product_name or "",
        "Catalogue": p.catalogue_name, "Collection": p.collection or "", "Sub-Collection": p.sub_collection or "",
        "Series": p.series_name or "", "Size": p.size or "", "Thickness": p.thickness or "", "Finish": p.finish or "",
        "Colour / Variant": p.colour_variant or "", "Catalogue Page": p.original_page,
        "Product Code / SKU": p.product_code or "", "Drive Link": drive.url if linked else "",
        "Original Printed Text": p.printed_text or "",
        "PDF Name": p.pdf_name, "Image File": p.image_file, "Image SHA256": p.image_sha256,
        "Drive File ID": (drive.file_id or file_id_from_url(drive.url)) if linked else "",
        "Drive Link Status": (drive.status if drive else p.drive_link_status),
        "Catalogue Source": p.catalogue_source, "Collection Source": p.collection_source or "",
        "Method": p.method or "", "Confidence": "" if p.confidence is None else p.confidence,
        "Verification Status": p.verification_status, "Association Basis": p.association_basis,
        "Flags": "; ".join(p.flags), "Candidate Names": "; ".join(p.candidate_names),
        "Missing Fields": ", ".join(p.missing_fields), "Duplicate Of": p.duplicate_of or "", "Notes": p.notes,
        "SKU Status": p.sku_status, "SKU Issues": "; ".join(p.sku_issues),
        "Image Format": _image_format(p.image_file), "Image Width": p.image_width or "",
        "Image Height": p.image_height or "",
        "Bbox Recovered": "TRUE" if "bbox_recovered_by_pixel_match" in p.flags else "FALSE",
        "Needs Review": "FALSE" if status == ST_VERIFIED else "TRUE",
        "Review Reason": review_reason(p, status),
        "Original Printed Dimensions": (p.size or ""), "Normalized Dimensions": dims["normalized"],
        "Length": dims["length"], "Width": dims["width"], "Measurement Unit": dims["unit"],
        # reserved attributes: only if the ENGINE record carries them (it does not today)
        "Colour": getattr(p, "colour", None) or "", "Texture": getattr(p, "texture", None) or "",
        "Surface Type": getattr(p, "surface_type", None) or "", "Pattern / Design": getattr(p, "pattern", None) or "",
        "Other Printed Attributes": getattr(p, "other_attributes", None) or "",
        "Metadata Status": status, "Field Status": "; ".join(f"{k}={v}" for k, v in fs.items()),
        "Metadata Source": ("image_extractor" if p.method == EXTRACTOR_METHOD else
                            f"{METADATA_SOURCE}/{p.method}" if p.method not in (None, "", "None") else METADATA_SOURCE),
        "Source Reference": f"{p.pdf_name} | p{p.original_page} | {p.association_basis}",
        "Extraction Timestamp": extracted_at or now_utc(), "Schema Version": UPM_SCHEMA_VERSION,
        "Extracted At": now_ist(),   # the writer re-stamps it at the moment of an INSERT and keeps the original on an update
    }
    return [row[c] for c in UPM_FULL_COLUMNS]       # the FULL internal row; project_row() drops what the sheet omits


def validate_row(row: Sequence[Any]) -> List[str]:
    """Problems ([] = valid). Nothing here repairs a row: a problem means the row is not written."""
    if len(row) != len(UPM_FULL_COLUMNS):
        return [f"row has {len(row)} cells, schema has {len(UPM_FULL_COLUMNS)}"]
    t = lambda c: ("" if row[FULL_IDX[c]] is None else str(row[FULL_IDX[c]]).strip())
    p: List[str] = []
    mandatory = ["Product ID", "Catalogue", "PDF Name", "Image File", "Verification Status", "SKU Status",
                 "Metadata Status", "Schema Version"]
    if UNNAMED_FLAG not in t("Flags"):
        # A Product Name is required, UNLESS the record says plainly that nobody could read one: that row is still written, so a
        # catalogue is never invisible in the sheet, and the empty name column says the truth (see unified_extractor_names).
        mandatory.insert(1, "Product Name")
    for c in mandatory:
        if not t(c):
            p.append(f"missing mandatory '{c}'")
    if re.search(r"\s", t("Product ID")):
        p.append("Product ID contains whitespace")
    if t("Schema Version") and t("Schema Version") != UPM_SCHEMA_VERSION:
        p.append(f"unexpected Schema Version {t('Schema Version')!r}")
    for c, lo in (("Catalogue Page", 1),):
        v = row[FULL_IDX[c]]
        if isinstance(v, bool) or not (isinstance(v, int) or (isinstance(v, str) and v.strip().lstrip("-").isdigit())):
            p.append(f"'{c}' is not an integer")
        elif int(v) < lo:
            p.append(f"'{c}' must be >= {lo}")
    if t("Extracted At") and not _IST_STAMP.match(t("Extracted At")):
        p.append(f"'Extracted At' is not an Asia/Kolkata ISO-8601 time: {t('Extracted At')!r}")
    if not _SHA.match(t("Image SHA256")):
        p.append("'Image SHA256' is not a 64-char lowercase hex digest")
    status = t("Metadata Status")
    sku, sku_status = t("Product Code / SKU"), t("SKU Status")
    if sku and not _SKU.match(sku):
        p.append(f"malformed SKU {sku!r}")
    if sku and sku_status != "generated":
        p.append("SKU present but SKU Status is not 'generated'")
    if sku_status == "generated" and not sku:
        p.append("SKU Status 'generated' but SKU is blank")
    if sku and not (t("Product Name") and t("Size") and t("Finish")):
        p.append("SKU present although a mandatory SKU input (product name / size / finish) is blank")
    if status == ST_VERIFIED and not t("Product Name"):
        p.append("Metadata Status 'verified' without a Product Name")
    if status == ST_VERIFIED and t("Verification Status") != "verified":
        p.append("Metadata Status 'verified' but the engine's Verification Status is not 'verified'")
    if status != ST_VERIFIED and t("Needs Review") != "TRUE":
        p.append("record is not verified but Needs Review is not TRUE")
    url, fid, link_status = t("Drive Link"), t("Drive File ID"), t("Drive Link Status")
    if url and not (fid and file_id_from_url(url) == fid):
        p.append("Drive Link present without a matching Drive File ID")
    if url and link_status not in LINKED_STATUSES:
        p.append(f"Drive Link present but Drive Link Status is {link_status!r}")
    if fid and not url:
        p.append("Drive File ID present without a Drive Link")
    return p


def comparable(row: Sequence[Any]) -> List[str]:
    """Sheet row as strings, volatile columns blanked: the basis for 'is this row unchanged?'."""
    vol = {IDX[c] for c in VOLATILE_COLUMNS}
    cells = list(row) + [""] * (len(UPM_COLUMNS) - len(row))      # a row written before a column existed is shorter, not different
    return ["" if (v is None or i in vol) else str(v) for i, v in enumerate(cells)]
