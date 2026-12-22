"""Drive upload result -> unified record hand-off (LOCAL, no network, no Google imports).

THE CURRENT STATE (verified, not assumed)
-----------------------------------------
``main_step6_complete.persist_tile`` (around the ``upload_file`` call) holds everything needed -- the legacy
Product ID, ``image["filename"]``, page, image index and the upload response ``uploaded`` (``id`` and
``webViewLink``) -- but it only writes ``webViewLink`` into the legacy MASTER row. It does NOT hand the upload
result to anything the unified hook can see, and the hook today stages with a dry-run Drive adapter.

TWO WAYS TO CLOSE THE GAP (neither edits protected code in this phase)
----------------------------------------------------------------------
A. READ-BACK (no protected edit): after the legacy ``process_drive`` returns, read the legacy MASTER tab
   (read-only ``values.get``) and index it with ``index_master_rows``. The MASTER row already carries
   Product ID, Page, Image Index, Drive URL and Image Filename, so the join is exact.
B. CALLBACK (needs approval to touch ``persist_tile``): a single additive call right after ``uploaded = upload_file(...)``:

       on_drive_upload(product_id, image, uploaded)       # image = persist_tile's ``image`` dict

   ``DriveResultCollector.record`` has exactly that signature. ``image`` supplies filename / page /
   image_index / path; ``uploaded`` supplies ``id`` and ``webViewLink``. THIS IS THE FUTURE INTEGRATION POINT.

JOIN RULES (never guess)
------------------------
A URL is attached to a unified record only when ALL hold: the legacy Product ID matches, the Drive-side image
filename equals the record's ``image_file``, page and image index agree (when known), the URL parses to a Drive
file id and -- when the collector knows the local file's SHA-256 -- it equals the record's ``image_sha256``.
Anything else yields an explicit non-linked status and a blank URL; nothing is ever matched by position or SKU.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Sequence

LINKED_FROM_COLLECTOR = "UPLOADED"
LINKED_FROM_MASTER = "LINKED_FROM_MASTER"
NO_PRODUCT_ID = "NO_PRODUCT_ID"
NOT_FOUND = "DRIVE_RESULT_NOT_FOUND"
FILENAME_MISMATCH = "FILENAME_MISMATCH"
POSITION_MISMATCH = "PAGE_INDEX_MISMATCH"
HASH_MISMATCH = "HASH_MISMATCH"
NO_URL = "NO_DRIVE_URL"
BAD_URL = "UNPARSEABLE_DRIVE_URL"
LINKED_STATUSES = {LINKED_FROM_COLLECTOR, LINKED_FROM_MASTER}

_FILE_ID = re.compile(r"/file/d/([A-Za-z0-9_-]{10,})")
_OPEN_ID = re.compile(r"[?&]id=([A-Za-z0-9_-]{10,})")


def file_id_from_url(url: Optional[str]) -> str:
    """Drive file id from a ``webViewLink`` (/file/d/<id>/view) or an open?id= link; '' if not recognisable."""
    text = str(url or "")
    m = _FILE_ID.search(text) or _OPEN_ID.search(text)
    return m.group(1) if m else ""


@dataclass(frozen=True)
class DriveResult:
    status: str
    url: str = ""
    file_id: str = ""
    filename: str = ""
    page: Optional[int] = None
    image_index: Optional[int] = None
    local_sha256: str = ""
    source: str = ""
    image_type: str = ""        # the extractor's own tile-type label (image classification, not catalogue text)

    @property
    def linked(self) -> bool:
        return self.status in LINKED_STATUSES


def _int(v: Any) -> Optional[int]:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


class DriveResultCollector:
    """Receives the existing uploader's result. ``record`` is the future ``on_drive_upload`` callback."""

    def __init__(self) -> None:
        self._by_product_id: Dict[str, DriveResult] = {}
        #: what the image extractor itself read for each picture, (page, image index) -> its record. Used only where no profile
        #: describes the catalogue, so that it still reaches the sheet (see app/unified_extractor_names.py).
        self.readings: Dict[Any, Dict[str, Any]] = {}

    def record(self, product_id: str, image: Mapping[str, Any], uploaded: Mapping[str, Any]) -> None:
        url = str((uploaded or {}).get("webViewLink") or "")
        file_id = str((uploaded or {}).get("id") or "") or file_id_from_url(url)
        sha = ""
        path = image.get("path")
        if path:
            try:
                with open(path, "rb") as fh:
                    sha = hashlib.sha256(fh.read()).hexdigest()
            except OSError:
                sha = ""
        read = str(image.get("product_name") or "").strip()
        if read:
            key = (_int(image.get("page")), _int(image.get("image_index")))
            self.readings.setdefault(key, {"page": key[0], "image_index": key[1], "product_name": read,
                                           "brand": image.get("brand"), "dimensions": image.get("dimensions"),
                                           "confidence": image.get("confidence")})
        self._by_product_id[str(product_id)] = DriveResult(
            status=LINKED_FROM_COLLECTOR if (url and file_id) else NO_URL, url=url, file_id=file_id,
            filename=str(image.get("filename") or ""), page=_int(image.get("page")),
            image_index=_int(image.get("image_index")), local_sha256=sha, source="collector",
            image_type=str(image.get("image_type") or ""))

    def get(self, product_id: Optional[str]) -> Optional[DriveResult]:
        return self._by_product_id.get(str(product_id)) if product_id else None

    def __len__(self) -> int:
        return len(self._by_product_id)


def index_master_rows(header: Sequence[Any], rows: Sequence[Sequence[Any]]) -> Dict[str, DriveResult]:
    """Index the legacy MASTER tab (read-only data) by Product ID. Only the image-side columns are read:
    Product ID, Page, Image Index, Drive URL, Image Filename. No product text column is ever read."""
    col = {str(h).strip(): i for i, h in enumerate(header)}
    need = ("Product ID", "Drive URL", "Image Filename")
    if any(n not in col for n in need):
        raise ValueError(f"MASTER header lacks required column(s): {[n for n in need if n not in col]}")
    out: Dict[str, DriveResult] = {}
    for r in rows:
        get = lambda name: (str(r[col[name]]).strip() if name in col and len(r) > col[name] else "")
        pid = get("Product ID")
        if not pid:
            continue
        url = get("Drive URL")
        fid = file_id_from_url(url)
        status = LINKED_FROM_MASTER if (url and fid) else (NO_URL if not url else BAD_URL)
        out[pid] = DriveResult(status=status, url=url if status == LINKED_FROM_MASTER else "", file_id=fid,
                               filename=get("Image Filename"), page=_int(get("Page")),
                               image_index=_int(get("Image Index")), source="legacy_master_readback")
    return out


def resolve_drive_result(product: Any, product_id: Optional[str],
                         source: Any) -> DriveResult:
    """Match ONE unified record to ITS Drive upload. ``source`` is a ``DriveResultCollector`` or the dict from
    ``index_master_rows``. Returns a DriveResult whose ``status`` says why when it is not linked."""
    if not product_id:
        return DriveResult(status=NO_PRODUCT_ID, source="none")
    found = source.get(product_id) if isinstance(source, DriveResultCollector) else (source or {}).get(product_id)
    if found is None:
        return DriveResult(status=NOT_FOUND, source="none")
    if not found.linked:
        return DriveResult(status=found.status, filename=found.filename, source=found.source)
    if found.filename != product.image_file:
        return DriveResult(status=FILENAME_MISMATCH, filename=found.filename, source=found.source)
    if found.page is not None and found.page != product.original_page:
        return DriveResult(status=POSITION_MISMATCH, filename=found.filename, source=found.source)
    if found.image_index is not None and found.image_index != product.image_index:
        return DriveResult(status=POSITION_MISMATCH, filename=found.filename, source=found.source)
    if found.local_sha256 and found.local_sha256 != product.image_sha256:
        return DriveResult(status=HASH_MISMATCH, filename=found.filename, source=found.source)
    return found
