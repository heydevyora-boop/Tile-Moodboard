"""Catalogue product text for the web-upload extractor (extract.py).

RULE (project-wide): the Unified Metadata Engine is the ONLY source of catalogue product text. extract.py's own
heuristics (guess_name / detect_size / detect_one_of / detect_product_code on PDF text near the image) are guesses, so
their results are never put in a tile's catalogue fields. They still drive IMAGE processing (the aspect-ratio crop
reads detect_size internally) -- that is image handling, not metadata.

For every tile this module decides ONE of:
  * ``verified``      engine text for a SUPPORTED catalogue profile, associated by page + bbox evidence.
  * ``needs_review``  supported profile but the engine could not verify this image -> text left blank.
  * ``unsupported``   no matching profile -> text left blank (the PDF is never forced through a profile).
  * ``unavailable``   engine disabled / not installed / failed -> text left blank (fail closed).
Blank means: size/finish/colorTone/productCode None and ``name`` a positional placeholder ("<brand> -- Page N Tile M"),
because Tile.name is a required column. The placeholder is not product text; it only identifies the position.
Product ID semantics are untouched: productCode is the legacy detected code (now always None); SKU is a separate field.

No network, no Google, no database in this module. The engine is imported lazily from ``UNIFIED_ENGINE_ROOT``
(default: ../../catalog_processor) and only when ``UNIFIED_METADATA_ENABLED=true``.
"""
import hashlib
import os
import sys
from typing import Any, Callable, Dict, List, Optional

CATALOGUE_TEXT_KEYS = ("name", "size", "finish", "colorTone", "productCode")
ENV_ENABLED = "UNIFIED_METADATA_ENABLED"
ENV_ROOT = "UNIFIED_ENGINE_ROOT"


def placeholder_name(brand: str, page: int, index: int, catalog_id: Optional[str] = None) -> str:
    """Positional identifier for the required Tile.name column. The catalogue id keeps it unique ACROSS catalogues:
    the Node service de-duplicates by brand + name + size, so without it Page 3 Tile 1 of catalogue B would be
    skipped as a duplicate of Page 3 Tile 1 of catalogue A."""
    base = f"{brand} -- Page {page} Tile {index}"
    return f"{base} [{catalog_id}]" if catalog_id else base


def blank_text(tile: Dict[str, Any], brand: str, index: int, status: str, reason: str = "",
               catalog_id: Optional[str] = None) -> Dict[str, Any]:
    """Remove every catalogue text value from a tile (in place) and record why."""
    tile["name"] = placeholder_name(brand, tile.get("sourcePage") or 0, index, catalog_id)
    tile["size"] = None
    tile["finish"] = None
    tile["colorTone"] = None
    tile["productCode"] = None
    tile["collection"] = None
    tile["thickness"] = None
    tile["sku"] = None
    tile["metadataStatus"] = status
    tile["metadataSource"] = "none"
    tile["metadataReason"] = reason
    return tile


def apply_engine_product(tile: Dict[str, Any], product: Any) -> Dict[str, Any]:
    """Copy ENGINE values (and only those) onto a tile. A product that is not verified keeps blank text."""
    status = getattr(product, "verification_status", None)
    if status not in ("verified", "structural") or not getattr(product, "product_name", None):
        reason = ";".join(getattr(product, "flags", []) or []) or getattr(product, "association_basis", "") or "not_verified"
        tile["metadataStatus"] = "needs_review"
        tile["metadataReason"] = reason
        return tile
    tile["name"] = product.product_name
    tile["size"] = product.size or None
    tile["finish"] = product.finish or None
    tile["colorTone"] = product.colour_variant or None
    tile["productCode"] = None                      # engine has no product code; SKU is kept apart
    tile["collection"] = product.collection or None
    tile["thickness"] = product.thickness or None
    tile["sku"] = product.product_code if getattr(product, "sku_status", "") == "generated" else None
    tile["metadataStatus"] = "verified" if status == "verified" else "structural"
    tile["metadataSource"] = "unified_metadata_engine"
    tile["metadataReason"] = ""
    return tile


def engine_root(env: Optional[Dict[str, str]] = None) -> str:
    env = os.environ if env is None else env
    return env.get(ENV_ROOT) or os.path.abspath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "catalog_processor"))


def enabled(env: Optional[Dict[str, str]] = None) -> bool:
    env = os.environ if env is None else env
    return (env.get(ENV_ENABLED) or "").strip().lower() == "true"


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class _Engine:
    """The few engine entry points used here; tests pass a fake with the same attributes."""

    def __init__(self, root: str):
        if root not in sys.path:
            sys.path.insert(0, root)
        from app.unified_join import ExtractedImage, join               # noqa: WPS433 (lazy on purpose)
        from app.unified_record import catalogue_from_pdf_name
        from app.unified_sku_wiring import apply_skus_to_products
        from app.unified_usb_hook import select_profile
        from app.product_name_backfill import run_catalog
        self.ExtractedImage, self.join, self.catalogue_from_pdf_name = ExtractedImage, join, catalogue_from_pdf_name
        self.apply_skus, self.select_profile, self.run_catalog = apply_skus_to_products, select_profile, run_catalog


def enrich_tiles(tiles: List[Dict[str, Any]], pdf_path: str, brand: str, output_dir: str, *,
                 env: Optional[Dict[str, str]] = None, engine_factory: Optional[Callable[[str], Any]] = None,
                 catalog_id: Optional[str] = None) -> Dict[str, Any]:
    """Set the catalogue text of every tile from the engine, or blank it. Never raises; returns a report."""
    report = {"status": "unavailable", "profile": None, "tiles": len(tiles), "verified": 0, "needs_review": 0, "reason": ""}

    def blank_all(status: str, reason: str) -> Dict[str, Any]:
        for i, t in enumerate(tiles, start=1):
            blank_text(t, brand, i, status, reason, catalog_id)
        report.update(status=status, reason=reason, needs_review=0, verified=0)
        return report

    if not enabled(env):
        return blank_all("unavailable", f"{ENV_ENABLED} is not true")
    try:
        engine = (engine_factory or _Engine)(engine_root(env))
    except Exception as exc:                                              # noqa: BLE001 -- engine not installed here
        return blank_all("unavailable", f"engine not importable: {type(exc).__name__}: {exc}")
    try:
        profile = engine.select_profile(os.path.basename(pdf_path))
    except Exception as exc:                                              # noqa: BLE001
        return blank_all("unavailable", f"profile lookup failed: {type(exc).__name__}: {exc}")
    if not profile:
        return blank_all("unsupported", "no catalogue profile matches this PDF; text left blank")
    report["profile"] = profile.get("catalog_id")
    try:
        images = []
        for i, t in enumerate(tiles, start=1):
            path = t.get("imageLocalPath")
            bbox = t.get("imageBbox")
            images.append(engine.ExtractedImage(
                original_page=int(t["sourcePage"]), image_index=i, file=os.path.basename(path or ""),
                sha256=_sha256(path) if path and os.path.isfile(path) else "", width=0, height=0, xref=None,
                bboxes=[tuple(float(v) for v in bbox)] if bbox else []))
        run_dir = os.path.join(output_dir, "_unified_names")
        res = engine.run_catalog(pdf_path, profile, run_dir, pages=None, use_gemini=False,
                              allow_full=(os.environ.get("UNIFIED_METADATA_ALLOW_FULL") or "").strip().lower() == "true" if env is None
                              else (env.get("UNIFIED_METADATA_ALLOW_FULL") or "").strip().lower() == "true")
        names = [r.to_dict() for r in res["records"]]
        products, _ = engine.join(
            images, names, catalog_id=profile.get("catalog_id") or "upload", pdf_name=os.path.basename(pdf_path),
            catalogue_name=profile.get("catalogue_name") or engine.catalogue_from_pdf_name(pdf_path),
            catalogue_source="profile", profile_collection_hint=profile.get("collection"))
        engine.apply_skus(products)
    except Exception as exc:                                              # noqa: BLE001 -- fail closed, never guess
        return blank_all("unavailable", f"engine failed: {type(exc).__name__}: {exc}")
    for i, (tile, prod) in enumerate(zip(tiles, products), start=1):
        blank_text(tile, brand, i, "needs_review", "", catalog_id)      # start blank, then take ENGINE values only if verified
        apply_engine_product(tile, prod)
        report["verified" if tile["metadataStatus"] in ("verified", "structural") else "needs_review"] += 1
    report["status"] = "metadata_extracted"
    return report
