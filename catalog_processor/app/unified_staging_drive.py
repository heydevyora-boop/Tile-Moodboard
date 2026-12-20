"""Create-only Drive staging adapter -- LOCAL, MOCK-CLIENT ONLY.

Never imports or calls the legacy ``upload_file``; never updates or replaces a Drive file; never changes
permissions (the client interface has no permission call, so uploads stay private to the staging owner).

Identity of an upload = (Unified ID, SHA-256 of the bytes). The Drive file name embeds both
(``<unified_id>__<sha12>.<ext>``) so a name can never be shared by different content, and both values are
stored as ``appProperties`` for lookup. Decisions, in order:
  1. local bytes' SHA-256 must equal the record's Image SHA256 (else IMAGE_HASH_MISMATCH, nothing sent)
  2. same Unified ID + same hash already on Drive      -> ALREADY_UPLOADED  (reuse id/url, no write)
  3. same Unified ID but DIFFERENT hash on Drive        -> CONFLICT_DIFFERENT_CONTENT (refused, no overwrite)
  4. same hash under another Unified ID                 -> DUPLICATE_CONTENT_REUSED (links to the existing file;
     the record stays its own row)
  5. otherwise create a new file                        -> UPLOADED
The original image file is only opened for reading.
Client interface: find_files(app_properties: dict)->list[{"id","webViewLink","appProperties"}],
create_file(name, parent_id, local_path, app_properties)->{"id","webViewLink"}.
"""
from __future__ import annotations

import hashlib
import os
import re
from typing import Any, Dict, Optional

from app.unified_staging_adapter import (LiveWritesRefused, PermanentStagingError, StagingError,
                                         assert_target_isolated, refuse_real_google_client, run_bounded,
                                         DEFAULT_DELAY, DEFAULT_RETRIES)

UPLOADED = "UPLOADED"
ALREADY_UPLOADED = "ALREADY_UPLOADED"
DUPLICATE_CONTENT_REUSED = "DUPLICATE_CONTENT_REUSED"
CONFLICT = "CONFLICT_DIFFERENT_CONTENT"
HASH_MISMATCH = "IMAGE_HASH_MISMATCH"
FILE_MISSING = "IMAGE_FILE_NOT_FOUND"
DRY_RUN = "DRY_RUN_NOT_UPLOADED"
FAILED = "UPLOAD_FAILED"


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:                      # read-only
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def drive_name(unified_id: str, sha: str, image_file: str) -> str:
    ext = os.path.splitext(image_file)[1].lower() or ".bin"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", unified_id)
    return f"{safe}__{sha[:12]}{ext}"


class StagingDriveAdapter:
    def __init__(self, client: Any = None, *, dry_run: bool = True, staging_folder_id: Optional[str] = None,
                 production_folder_ids=(), retries: int = DEFAULT_RETRIES, delay: float = DEFAULT_DELAY):
        self.client, self.dry_run, self.folder = client, bool(dry_run), staging_folder_id
        self.retries, self.delay = retries, delay
        if not self.dry_run:
            if client is None:
                raise LiveWritesRefused("live mode needs a (mock) client")
            refuse_real_google_client(client)
            assert_target_isolated(staging_folder_id, production_folder_ids)

    def upload(self, unified_id: str, image_path: str, expected_sha256: str, image_file: str = "") -> Dict[str, Any]:
        """Return {"status", "file_id", "url", "name", "detail"}. Never raises for per-image problems."""
        out = {"status": "", "file_id": "", "url": "", "name": "", "detail": ""}
        if not os.path.isfile(image_path):
            return {**out, "status": FILE_MISSING, "detail": image_path}
        actual = sha256_of(image_path)
        if actual != expected_sha256:
            return {**out, "status": HASH_MISMATCH, "detail": f"file {actual[:12]} != record {expected_sha256[:12]}"}
        name = drive_name(unified_id, actual, image_file or os.path.basename(image_path))
        out["name"] = name
        if self.dry_run or self.client is None:
            return {**out, "status": DRY_RUN}
        try:
            same_id = run_bounded(self.client.find_files, {"unified_id": unified_id},
                                  retries=self.retries, delay=self.delay)
            for f in same_id:
                if f.get("appProperties", {}).get("sha256") == actual:
                    return {**out, "status": ALREADY_UPLOADED, "file_id": f["id"], "url": f.get("webViewLink", "")}
            if same_id:
                return {**out, "status": CONFLICT,
                        "detail": "Unified ID already has different content on Drive; not overwriting"}
            same_hash = run_bounded(self.client.find_files, {"sha256": actual},
                                    retries=self.retries, delay=self.delay)
            if same_hash:
                f = same_hash[0]
                return {**out, "status": DUPLICATE_CONTENT_REUSED, "file_id": f["id"],
                        "url": f.get("webViewLink", ""), "detail": "identical bytes already on Drive"}
            props = {"unified_id": unified_id, "sha256": actual}
            created = self._create_once(name, image_path, props)
            return {**out, "status": UPLOADED, "file_id": created["id"], "url": created.get("webViewLink", "")}
        except StagingError as e:
            return {**out, "status": FAILED, "detail": f"{type(e).__name__}: {e}"}

    def _create_once(self, name, path, props):
        state = {"n": 0}

        def op():
            state["n"] += 1
            if state["n"] > 1:                           # uncertain earlier attempt may have landed
                hit = [f for f in self.client.find_files(props)
                       if f.get("appProperties", {}).get("sha256") == props["sha256"]]
                if hit:
                    return hit[0]
            return self.client.create_file(name, self.folder, path, props)
        return run_bounded(op, retries=self.retries, delay=self.delay)
