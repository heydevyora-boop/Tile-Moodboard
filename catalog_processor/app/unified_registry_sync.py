"""Make the extractor's LOCAL duplicate memory agree with what is really in Google Drive.

Why: the catalogue pipeline remembers every image it processed in local JSON registries (source_image_registry.json,
tile_fingerprint_registry_v2.json, product_master_registry.json, drive_folder_registry.json). When someone deletes the
uploaded images / folders from Drive (and the rows from the sheet) the registries still say "already processed", so the next
run treats every image as a DUPLICATE: nothing is extracted, uploaded or published.

Rule (nothing is guessed): a registered product whose Drive file no longer exists (404) or is in the trash is forgotten, together
with every registry entry that points at that product, ONLY for the PDF being processed. Anything uncertain (no Drive link
stored, network/permission error) is KEPT: a registry entry is never dropped on doubt. The registry files are copied to
output/_registry_backups/<timestamp>/ first. No Drive/Sheets write happens here, only ``files.get`` reads.
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
from typing import Any, Callable, Dict, List, Optional, Set

from app.unified_drive_handoff import file_id_from_url

__all__ = ["sync_registries", "drive_file_state"]


def _load(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: str, data: Dict[str, Any]) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def drive_file_state(drive: Any, file_id: str) -> str:
    """'present' | 'missing' | 'unknown'. Only a definite 404 or trashed=true is 'missing'."""
    try:
        meta = drive.files().get(fileId=file_id, fields="id,trashed", supportsAllDrives=True).execute()
    except Exception as exc:  # noqa: BLE001 -- googleapiclient may not be importable here; read the status generically
        status = getattr(getattr(exc, "resp", None), "status", None) or getattr(exc, "status_code", None)
        return "missing" if str(status) == "404" else "unknown"
    return "missing" if (meta or {}).get("trashed") else "present"


def sync_registries(pdf_path: str, files: Dict[str, str], drive_factory: Callable[[], Any], backup_root: str,
                    log: Callable[[str], None] = print) -> Dict[str, Any]:
    """``files``: keys product / source / visual / old_visual / folders -> registry file paths."""
    pdf_name = os.path.basename(str(pdf_path))
    prod = _load(files.get("product", ""))
    mine: Dict[str, str] = {}           # product_id -> Drive file id, for this PDF's registered products
    for meta in prod.values():
        if isinstance(meta, dict) and meta.get("pdf_name") == pdf_name and meta.get("product_id"):
            fid = file_id_from_url(meta.get("drive_url"))
            if fid:
                mine[str(meta["product_id"])] = fid
    # A product whose name/code is too generic to identify it (a size, the series title) has no entry in the product registry;
    # its uploaded tile is remembered by the visual registries only -- look there too.
    for vname in ("visual", "old_visual"):
        for entry in (_load(files.get(vname, "")) if files.get(vname) else {}).values():
            meta = entry.get("metadata") if isinstance(entry, dict) else None
            if isinstance(meta, dict) and meta.get("pdf_name") == pdf_name and meta.get("product_id"):
                fid = file_id_from_url(meta.get("drive_url"))
                if fid:
                    mine.setdefault(str(meta["product_id"]), fid)
    report: Dict[str, Any] = {"pdf": pdf_name, "checked": len(mine), "forgotten_products": [], "kept_unknown": 0,
                              "folders_forgotten": [], "backup": None}
    if not files:
        return report
    drive = None
    state: Dict[str, str] = {}
    try:
        drive = drive_factory()
    except Exception as exc:  # noqa: BLE001 -- no Drive access = no evidence = nothing is forgotten
        log(f"[unified-metadata] registry check skipped (Drive not reachable: {type(exc).__name__}: {exc})")
        return report
    for pid, fid in mine.items():
        state[pid] = drive_file_state(drive, fid)
    stale: Set[str] = {pid for pid, s in state.items() if s == "missing"}
    report["kept_unknown"] = sum(1 for s in state.values() if s == "unknown")

    # cached Drive folder ids (a deleted catalogue folder would otherwise be reused and the upload would fail / land in the trash)
    folders_path = files.get("folders", "")
    folders = _load(folders_path) if folders_path else {}
    dead_folder_keys: List[str] = []
    for key, data in folders.items():
        ids = [data.get(k) for k in ("brand_folder_id", "catalog_folder_id")] if isinstance(data, dict) else []
        if any(i and drive_file_state(drive, i) == "missing" for i in ids):
            dead_folder_keys.append(key)
    if not stale and not dead_folder_keys:
        return report

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bdir = os.path.join(backup_root, "_registry_backups", stamp)
    os.makedirs(bdir, exist_ok=True)
    for p in files.values():
        if p and os.path.isfile(p):
            shutil.copy2(p, bdir)                      # backup BEFORE any change; if this raises nothing is changed
    report["backup"] = bdir

    def pid_of(meta: Any) -> str:
        if not isinstance(meta, dict):
            return ""
        return str(meta.get("product_id") or (meta.get("metadata") or {}).get("product_id") or "")

    if stale:
        before = len(prod)
        prod = {k: v for k, v in prod.items() if pid_of(v) not in stale}
        _save(files["product"], prod)
        removed = {"product": before - len(prod)}
        for name in ("source", "visual", "old_visual"):
            path = files.get(name, "")
            reg = _load(path) if path else {}
            if not reg:
                continue
            keep = {}
            for k, v in reg.items():
                pid = pid_of(v)
                same_pdf = isinstance(v, dict) and (v.get("pdf_name") == pdf_name
                                                    or (v.get("metadata") or {}).get("pdf_name") == pdf_name)
                if pid in stale or (name == "source" and same_pdf and not pid):
                    continue                           # points at a deleted Drive file (or cannot be verified for this PDF)
                keep[k] = v
            removed[name] = len(reg) - len(keep)
            if removed[name]:
                _save(path, keep)
        report["forgotten_products"] = sorted(stale)
        report["removed"] = removed
        log(f"[unified-metadata] registry sync {pdf_name}: {len(stale)} registered product(s) no longer exist in Drive -> forgotten "
            f"({removed}); they are extracted again. Backup: {bdir}")
    if dead_folder_keys:
        for k in dead_folder_keys:
            folders.pop(k, None)
        _save(folders_path, folders)
        report["folders_forgotten"] = dead_folder_keys
        log(f"[unified-metadata] registry sync: {len(dead_folder_keys)} cached Drive folder(s) no longer exist -> they are re-created. "
            f"Backup: {bdir}")
    return report
