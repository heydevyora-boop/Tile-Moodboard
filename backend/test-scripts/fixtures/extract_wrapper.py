"""Stand-in for python/extract.py used ONLY by unified_metadata_persistence_test.ts.

It runs the REAL extract.py (imported from the repository's python/ directory) with two offline substitutions, the same
ones backend/python/test_extract_unified_text.py uses: the semantic validator approves the synthetic tile (the real one
needs a Gemini key) and, when FAKE_ENGINE=verified, the Unified Metadata Engine is replaced by a verified record.
"""
import os
import sys

REAL = os.environ["REAL_PYTHON_DIR"]
sys.path.insert(0, REAL)
import extract  # noqa: E402
import unified_text  # noqa: E402


class Validator:
    enabled = True

    def __init__(self, *a, **k):
        pass

    def verdict(self, image_bytes):
        return True, "approved", None


extract.SemanticTileValidator = Validator

if os.environ.get("FAKE_ENGINE") == "verified":
    class P:
        verification_status = "verified"
        product_name = "Engine Verified Name"
        size = "800X1600"
        finish = "MATT"
        colour_variant = "GREY"
        collection = "Craft"
        thickness = "9 mm"
        product_code = "SE-ENG-CR-800X1600-MAT-GRY"
        sku_status = "generated"
        flags = []
        association_basis = "page=1; bbox_iou=0.9"

    class Eng:
        def __init__(self):
            class Img:
                def __init__(s, **kw):
                    s.__dict__.update(kw)
            self.ExtractedImage = Img

        def select_profile(self, name):
            return {"catalog_id": "fake", "catalogue_name": "Fake"}

        def run_catalog(self, *a, **k):
            return {"records": []}

        def catalogue_from_pdf_name(self, p):
            return "Fake"

        def join(self, images, names, **k):
            return [P() for _ in images], {}

        def apply_skus(self, products):
            pass

    real = unified_text.enrich_tiles
    unified_text.enrich_tiles = lambda *a, **k: real(*a, engine_factory=lambda root: Eng(), **k)

extract.main()
