"""
Web-upload extractor: catalogue product text comes ONLY from the Unified Metadata Engine.

extract.py used to write guess_name / detect_size / detect_one_of / detect_product_code results (from PDF text near the
image) into every tile. These tests prove that no such guess can reach a tile, that a supported catalogue takes the
engine's values, that an unsupported PDF is never forced through a profile, that SKU needs verified fields, and that
image extraction and the Node-facing tile shape are unchanged. Offline: fake engine, fake validator, fake uploader --
no network, no database, no Google.
"""
import io
import os
import types

import numpy as np
import pytest
from PIL import Image

import extract
import unified_text as U

LEGACY_TEXT = "Marble Dream Collection\nVenice Beige 600x1200mm Matte Cream Ivory\nCode AB-12345"
ENABLED = {"UNIFIED_METADATA_ENABLED": "true"}


def make_pdf(path, text=LEGACY_TEXT):
    import pymupdf as fitz
    rng = np.random.default_rng(7)
    arr = (rng.integers(60, 200, (480, 240, 3))).astype("uint8")           # textured, tall -> passes content filters
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, "PNG")
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    rect = fitz.Rect(150, 150, 330, 510)
    page.insert_image(rect, stream=buf.getvalue())
    page.insert_text((150, 540), text.splitlines()[0], fontsize=14)
    for i, line in enumerate(text.splitlines()[1:], start=1):
        page.insert_text((150, 540 + 18 * i), line, fontsize=11)
    doc.save(path)
    doc.close()
    return rect


class FakeValidator:
    enabled = True

    def __init__(self, *a, **k):
        pass

    def verdict(self, image_bytes):
        return True, "approved", None


class NoUpload:
    enabled = False


class Prod:
    def __init__(self, **kw):
        base = dict(verification_status="verified", product_name="Real Engine Name", size="600X1200", finish="MATT",
                    colour_variant="BEIGE", collection="Marble", thickness="9 mm", product_code="SK-REA-MA-600X1200-MAT",
                    sku_status="generated", flags=[], association_basis="page=1; bbox_iou=0.9")
        base.update(kw)
        self.__dict__.update(base)


class FakeEngine:
    """Same attributes as unified_text._Engine."""

    def __init__(self, profile=True, products=None, boom=None):
        self.profile, self._products, self.boom = profile, products, boom
        self.calls = []

        class Img:
            def __init__(s, **kw):
                s.__dict__.update(kw)
        self.ExtractedImage = Img

    def select_profile(self, name):
        self.calls.append(("select_profile", name))
        return {"catalog_id": "marble", "catalogue_name": "Marble", "collection": None} if self.profile else None

    def run_catalog(self, *a, **k):
        self.calls.append(("run_catalog", k))
        if self.boom:
            raise self.boom
        return {"records": [types.SimpleNamespace(to_dict=lambda: {"page": 1})]}

    def catalogue_from_pdf_name(self, p):
        return "Marble"

    def join(self, images, names, **k):
        self.joined = images
        return (self._products if self._products is not None else [Prod() for _ in images]), {}

    def apply_skus(self, products):
        self.skus_applied = True


def run_extract(tmp_path, monkeypatch, *, engine=None, env=None, text=LEGACY_TEXT):
    pdf = str(tmp_path / "Upload.pdf")
    make_pdf(pdf, text)
    monkeypatch.setattr(extract, "SemanticTileValidator", FakeValidator)
    for k in ("UNIFIED_METADATA_ENABLED", "UNIFIED_METADATA_ALLOW_FULL", "UNIFIED_ENGINE_ROOT"):
        monkeypatch.delenv(k, raising=False)
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    real = U.enrich_tiles
    if engine is not None:
        monkeypatch.setattr(U, "enrich_tiles", lambda *a, **k: real(*a, engine_factory=lambda root: engine, **k))
    return extract.extract(pdf, "Seron", str(tmp_path / "out"), NoUpload())


def text_values(tile):
    return {tile[k] for k in ("name", "size", "finish", "colorTone", "productCode") if tile.get(k)}


# ---------------------------------------------------------------- legacy guesses can never reach a tile
@pytest.mark.parametrize("env,engine", [
    ({}, None),                                                      # engine disabled (default)
    (ENABLED, FakeEngine(profile=False)),                            # unsupported PDF
    (ENABLED, FakeEngine(boom=RuntimeError("ocr down"))),            # engine failure
])
def test_legacy_pdf_text_never_populates_catalogue_fields(tmp_path, monkeypatch, env, engine):
    result = run_extract(tmp_path, monkeypatch, engine=engine, env=env)
    assert result["tilesExtracted"] == 1
    tile = result["tiles"][0]
    joined = " ".join(str(v) for v in tile.values() if v)
    for guess in ("Marble Dream", "Venice", "600x1200", "Matte", "Cream", "Ivory", "AB-12345"):
        assert guess not in joined, guess
    assert tile["size"] is None and tile["finish"] is None and tile["colorTone"] is None and tile["productCode"] is None
    assert tile["name"] == "Seron -- Page 1 Tile 1"                 # positional placeholder, not product text
    assert tile["sku"] is None
    assert tile["metadataStatus"] in ("unavailable", "unsupported")


def test_unsupported_catalogue_is_not_forced_through_a_profile(tmp_path, monkeypatch):
    eng = FakeEngine(profile=False)
    result = run_extract(tmp_path, monkeypatch, engine=eng, env=ENABLED)
    assert result["metadata"]["status"] == "unsupported" and result["tiles"][0]["metadataStatus"] == "unsupported"
    assert [c[0] for c in eng.calls] == ["select_profile"]          # run_catalog was never called


def test_engine_failure_fails_closed(tmp_path, monkeypatch):
    result = run_extract(tmp_path, monkeypatch, engine=FakeEngine(boom=RuntimeError("ocr down")), env=ENABLED)
    assert result["metadata"]["status"] == "unavailable" and "ocr down" in result["metadata"]["reason"]
    assert text_values(result["tiles"][0]) == {"Seron -- Page 1 Tile 1"}


def test_engine_not_installed_fails_closed(tmp_path, monkeypatch):
    result = run_extract(tmp_path, monkeypatch, env={**ENABLED, "UNIFIED_ENGINE_ROOT": str(tmp_path / "nothing_here")})
    assert result["metadata"]["status"] == "unavailable"
    assert result["tiles"][0]["size"] is None


# ---------------------------------------------------------------- supported catalogue uses engine values
def test_supported_catalogue_takes_engine_values_not_pdf_text(tmp_path, monkeypatch):
    eng = FakeEngine()
    result = run_extract(tmp_path, monkeypatch, engine=eng, env=ENABLED)
    tile = result["tiles"][0]
    assert (tile["name"], tile["size"], tile["finish"], tile["colorTone"]) == ("Real Engine Name", "600X1200", "MATT", "BEIGE")
    assert (tile["collection"], tile["thickness"]) == ("Marble", "9 mm")
    assert tile["sku"] == "SK-REA-MA-600X1200-MAT" and tile["metadataStatus"] == "verified"
    assert tile["metadataSource"] == "unified_metadata_engine"
    assert tile["productCode"] is None                              # Product ID semantics untouched; SKU is separate
    assert "Venice" not in str(tile.values())
    assert eng.joined[0].original_page == 1 and len(eng.joined[0].bboxes) == 1     # page + bbox evidence supplied


def test_unverified_engine_record_leaves_text_blank(tmp_path, monkeypatch):
    prod = Prod(verification_status="needs_review", product_name=None, flags=["no_metadata_for_image"])
    result = run_extract(tmp_path, monkeypatch, engine=FakeEngine(products=[prod]), env=ENABLED)
    tile = result["tiles"][0]
    assert tile["metadataStatus"] == "needs_review" and "no_metadata_for_image" in tile["metadataReason"]
    assert tile["size"] is None and tile["finish"] is None and tile["sku"] is None
    assert tile["name"] == "Seron -- Page 1 Tile 1"


def test_missing_mandatory_sku_field_means_no_sku(tmp_path, monkeypatch):
    prod = Prod(sku_status="missing_fields", product_code=None, finish=None)
    tile = run_extract(tmp_path, monkeypatch, engine=FakeEngine(products=[prod]), env=ENABLED)["tiles"][0]
    assert tile["sku"] is None and tile["finish"] is None and tile["metadataStatus"] == "verified"


def test_image_without_bbox_is_not_associated(tmp_path, monkeypatch):
    t = {"sourcePage": 1, "imageBbox": None, "imageLocalPath": None}
    eng = FakeEngine(products=[Prod(verification_status="needs_review", product_name=None)])
    U.enrich_tiles([t], "x.pdf", "Seron", str(tmp_path), env=ENABLED, engine_factory=lambda r: eng)
    assert eng.joined[0].bboxes == [] and t["metadataStatus"] == "needs_review" and t["size"] is None


# ---------------------------------------------------------------- images / node contract unchanged
def test_image_extraction_and_node_tile_shape_are_unchanged(tmp_path, monkeypatch):
    result = run_extract(tmp_path, monkeypatch, env={})
    tile = result["tiles"][0]
    for key in ("name", "size", "finish", "type", "colorTone", "bestRoom", "productCode", "sourcePage", "imageBbox",
                "imageStorage", "imageUrl", "imageLocalPath"):
        assert key in tile, key                                     # every key the Node service reads still exists
    assert tile["sourcePage"] == 1 and tile["type"] == "BASE" and tile["imageStorage"] == "local"
    assert os.path.isfile(tile["imageLocalPath"]) and tile["imageBbox"] is not None
    assert result["duplicateImagesSkipped"] == 0 and result["storageMode"] == "local"


def test_non_catalogue_keyword_classification_is_unchanged(tmp_path, monkeypatch):
    text = "Border Strip Bathroom\nWhatever"
    tile = run_extract(tmp_path, monkeypatch, env={}, text=text)["tiles"][0]
    assert tile["type"] == "BORDER" and tile["bestRoom"] == "Bathroom"


def test_aspect_ratio_crop_still_uses_the_detected_size_internally(tmp_path, monkeypatch):
    tile = run_extract(tmp_path, monkeypatch, env={})["tiles"][0]    # printed 600x1200 -> 1:2 crop of the 1:2 image
    with Image.open(tile["imageLocalPath"]) as im:
        assert abs(im.width / im.height - 0.5) < 0.05
    assert tile["size"] is None                                       # ...but the size is not exported


class RecordingUploader:
    enabled = True

    def __init__(self):
        self.rows = []

    def upload_image(self, path, filename):
        return "https://drive.example/" + filename

    def append_rows(self, rows):
        self.rows.extend(rows)


def test_sheet_rows_use_engine_text_only_and_the_real_image_url(tmp_path, monkeypatch):
    pdf = str(tmp_path / "Upload.pdf")
    make_pdf(pdf)
    monkeypatch.setattr(extract, "SemanticTileValidator", FakeValidator)
    monkeypatch.setenv("UNIFIED_METADATA_ENABLED", "true")
    real = U.enrich_tiles
    monkeypatch.setattr(U, "enrich_tiles", lambda *a, **k: real(*a, engine_factory=lambda r: FakeEngine(), **k))
    up = RecordingUploader()
    result = extract.extract(pdf, "Seron", str(tmp_path / "out"), up)
    assert len(up.rows) == 1
    row = up.rows[0]
    assert row[0] == "Real Engine Name" and "Venice" not in " ".join(map(str, row)) and "AB-12345" not in row
    assert row[-1] == result["tiles"][0]["imageUrl"] == "https://drive.example/seron-p1-1.png"


def test_sheet_rows_are_blank_of_guesses_when_engine_is_off(tmp_path, monkeypatch):
    pdf = str(tmp_path / "Upload.pdf")
    make_pdf(pdf)
    monkeypatch.setattr(extract, "SemanticTileValidator", FakeValidator)
    monkeypatch.delenv("UNIFIED_METADATA_ENABLED", raising=False)
    up = RecordingUploader()
    extract.extract(pdf, "Seron", str(tmp_path / "out"), up)
    assert up.rows[0][0] == "Seron -- Page 1 Tile 1"
    assert not any(g in " ".join(map(str, up.rows[0])) for g in ("Venice", "600x1200", "Matte", "AB-12345"))


def test_extract_module_no_longer_calls_the_guessing_helpers_for_output():
    import ast
    import inspect
    src = inspect.getsource(extract.extract)
    called = {n.func.id for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert not called & {"guess_name", "detect_one_of", "detect_product_code"}
    assert "detect_size" in called                                   # image crop input only


def test_real_engine_on_a_supported_file_name_never_leaks_pdf_guesses(tmp_path, monkeypatch):
    """Real Unified Metadata Engine (no fake) on a synthetic page whose FILE NAME matches the Seron Carving profile.
    The synthetic page carries none of the printed Carving labels, so nothing may be verified -- and in every outcome
    (engine ran, or could not run here) the PDF's own guessable text must stay out of the tile."""
    root = U.engine_root({})
    if not os.path.isdir(os.path.join(root, "config", "name_profiles")):
        pytest.skip("catalog_processor engine not present next to the backend")
    pdf = str(tmp_path / "Seron_80x160cm_Carving.pdf")
    make_pdf(pdf)
    monkeypatch.setattr(extract, "SemanticTileValidator", FakeValidator)
    monkeypatch.setenv("UNIFIED_METADATA_ENABLED", "true")
    monkeypatch.delenv("UNIFIED_ENGINE_ROOT", raising=False)
    result = extract.extract(pdf, "Seron", str(tmp_path / "out"), NoUpload())
    tile = result["tiles"][0]
    assert result["metadata"]["profile"] in (None, "seron_carving_80x160") or result["metadata"]["status"] != "unsupported"
    assert result["metadata"]["status"] in ("metadata_extracted", "unavailable")
    for guess in ("Venice", "600x1200", "Matte", "Cream", "AB-12345"):
        assert guess not in " ".join(str(v) for v in tile.values() if v)
    assert tile["metadataStatus"] in ("needs_review", "unavailable", "verified")
    assert tile["productCode"] is None


def test_placeholder_name_is_unique_per_catalogue(tmp_path, monkeypatch):
    """Node de-duplicates by brand + name + size; two catalogues of one brand must not share placeholder names."""
    a = U.blank_text({"sourcePage": 3}, "Seron", 1, "unsupported", "", "cat-A")["name"]
    b = U.blank_text({"sourcePage": 3}, "Seron", 1, "unsupported", "", "cat-B")["name"]
    again = U.blank_text({"sourcePage": 3}, "Seron", 1, "unsupported", "", "cat-A")["name"]
    assert a != b and a == again and "cat-A" in a


def test_extract_passes_the_catalog_id_into_the_placeholder(tmp_path, monkeypatch):
    pdf = str(tmp_path / "Upload.pdf")
    make_pdf(pdf)
    monkeypatch.setattr(extract, "SemanticTileValidator", FakeValidator)
    monkeypatch.delenv("UNIFIED_METADATA_ENABLED", raising=False)
    tile = extract.extract(pdf, "Seron", str(tmp_path / "out"), NoUpload(), catalog_id="cat123")["tiles"][0]
    assert tile["name"] == "Seron -- Page 1 Tile 1 [cat123]"
