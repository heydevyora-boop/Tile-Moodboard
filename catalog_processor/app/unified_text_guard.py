"""Output-boundary guard for the catalogue command-line pipeline (app/catalog_pipeline.py, run_catalog.py,
run_all_catalogs.py).

RULE: the Unified Metadata Engine is the only source of catalogue product text. The command-line pipeline's own Gemini
analysis guesses product_name / product_code / dimensions, so those values must never be *written out* as catalogue
metadata. Internal de-duplication state (identity keys, registries) may keep using them; every OUTPUT boundary
(Google Sheets rows, report JSON/CSV) passes through ``strip_catalogue_text`` first.

Pure functions, no I/O, no imports of Google / Gemini code.
"""
from typing import Any, Dict, Iterable, List

# every field that carries catalogue-printed product text on a legacy record
CATALOGUE_TEXT_FIELDS = (
    "product_name", "tile_name", "product_code", "dimensions", "size", "series", "collection", "finish",
    "colour", "color", "thickness", "texture", "surface", "pattern", "sku", "matched_product",
)


def strip_catalogue_text(record: Dict[str, Any]) -> Dict[str, Any]:
    """Copy of ``record`` with every legacy catalogue-text field blanked (the original is never mutated)."""
    out = dict(record)
    for key in CATALOGUE_TEXT_FIELDS:
        if key in out:
            out[key] = ""
    return out


def strip_catalogue_text_all(records: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [strip_catalogue_text(r) for r in records]
