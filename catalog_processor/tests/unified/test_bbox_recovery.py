"""Step 23 approval: bbox recovery for region-recovered tiles + regression for the three Carving corrections.

Synthetic tests always run. The real-catalogue regression runs only when the Seron Carving
reference PDF is available (same convention as the other reference tests)."""
import csv
import glob
import io
import os
import shutil
import tempfile
import unittest

import numpy as np
import pymupdf
from PIL import Image, ImageFilter

from app.unified_bbox_recovery import MIN_PLACEMENT_IOU, recover_missing_bboxes
from app.unified_join import ExtractedImage, join
from app.unified_sku_wiring import apply_skus_to_products

HERE = os.path.dirname(__file__)
FIX = os.path.join(HERE, "fixtures", "carving_bbox_recovery")
CARVING_PDF = (glob.glob("/mnt/user-data/uploads/*/Seron_80x160cm_Carving_RED_MARK_TEST.pdf") or [None])[0]
SLAB = (85.1, 147.4, 311.8, 601.0)          # the page's product-slab placement / name-record box on every Carving product page


def _iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    i = ix * iy
    return i / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i)


def textured(seed, w=300, h=600):
    rng = np.random.default_rng(seed)
    base = Image.fromarray((rng.random((h // 20, w // 20)) * 255).astype(np.uint8)).resize((w, h), Image.BICUBIC)
    fine = rng.normal(0, 6, (h, w))
    arr = np.clip(np.asarray(base, dtype=float) + fine, 0, 255).astype(np.uint8)
    return Image.fromarray(arr).filter(ImageFilter.GaussianBlur(1.2)).convert("RGB")


class SyntheticRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.imgs = os.path.join(self.tmp, "images")
        os.makedirs(self.imgs)
        self.pdf = os.path.join(self.tmp, "c.pdf")
        doc = pymupdf.open()
        page = doc.new_page(width=600, height=800)
        self.src = textured(1)
        buf = io.BytesIO()
        self.src.save(buf, format="PNG")
        self.place = (50.0, 100.0, 250.0, 500.0)
        page.insert_image(pymupdf.Rect(*self.place), stream=buf.getvalue())
        other = io.BytesIO()
        textured(2, 400, 300).save(other, format="PNG")
        page.insert_image(pymupdf.Rect(300, 100, 560, 300), stream=other.getvalue())
        doc.save(self.pdf)
        doc.close()

    def _img(self, name, im, idx=1):
        im.save(os.path.join(self.imgs, name))
        return ExtractedImage(original_page=1, image_index=idx, file=name, sha256=name, width=im.width, height=im.height)

    def test_crop_missing_top_is_recovered_to_its_placement(self):
        crop = self.src.crop((0, int(self.src.height * 0.07), self.src.width, self.src.height))
        img = self._img("crop.webp", crop)
        rep = recover_missing_bboxes(self.pdf, [img], self.imgs)
        self.assertTrue(img.bbox_recovered, rep)
        self.assertGreaterEqual(_iou(img.bboxes[0], self.place), MIN_PLACEMENT_IOU)
        self.assertGreaterEqual(img.bbox_recovery_score, 0.8)

    def test_small_sub_crop_is_not_recovered(self):
        crop = self.src.crop((0, 0, 150, 200))
        img = self._img("small.webp", crop)
        recover_missing_bboxes(self.pdf, [img], self.imgs)
        self.assertFalse(img.bbox_recovered)
        self.assertEqual(img.bboxes, [])

    def test_flat_and_foreign_images_are_not_recovered(self):
        flat = self._img("flat.webp", Image.new("RGB", (200, 400), (120, 130, 90)), 2)
        foreign = self._img("foreign.webp", textured(99), 3)
        rep = recover_missing_bboxes(self.pdf, [flat, foreign], self.imgs)
        self.assertFalse(flat.bbox_recovered or foreign.bbox_recovered)
        self.assertIn("flat_image", dict(rep["not_recovered"]).values())

    def test_image_with_bbox_is_untouched_and_bad_pdf_does_not_raise(self):
        img = self._img("c.webp", self.src)
        img.bboxes = [(1.0, 2.0, 3.0, 4.0)]
        recover_missing_bboxes(self.pdf, [img], self.imgs)
        self.assertEqual(img.bboxes, [(1.0, 2.0, 3.0, 4.0)])
        nob = self._img("n.webp", self.src, 5)
        rep = recover_missing_bboxes(os.path.join(self.tmp, "missing.pdf"), [nob], self.imgs)
        self.assertTrue(rep["error"])
        self.assertEqual(nob.bboxes, [])

    def test_rotated_page_is_skipped(self):
        doc = pymupdf.open(self.pdf)
        doc[0].set_rotation(90)
        rot = os.path.join(self.tmp, "rot.pdf")
        doc.save(rot)
        doc.close()
        img = self._img("r.webp", self.src, 7)
        rep = recover_missing_bboxes(rot, [img], self.imgs)
        self.assertFalse(img.bbox_recovered)
        self.assertEqual(dict(rep["not_recovered"])["p001:i07"], "rotated_page")


class JoinUsesRecoveredBbox(unittest.TestCase):
    NAME = {"record_id": "x:p001:t0", "page": 1, "bbox": [50.0, 100.0, 250.0, 500.0], "product_name": "Craft Iris Grey",
            "record_type": "tile", "status": "verified", "brand": "Seron", "size": "800x1600mm", "thickness": "9mm",
            "finish": "Matt Carving", "method": "Text", "confidence": 0.98}

    def _join(self, img):
        return join([img], [self.NAME], catalog_id="x", pdf_name="x.pdf", catalogue_name="X", catalogue_source="t")[0][0]

    def test_recovered_image_matches_with_flag_basis_and_capped_confidence(self):
        img = ExtractedImage(1, 1, "a.webp", "h", 10, 20, bboxes=[(52.0, 130.0, 248.0, 500.0)], bbox_recovered=True, bbox_recovery_score=0.93)
        rec = self._join(img)
        self.assertEqual((rec.product_name, rec.verification_status), ("Craft Iris Grey", "verified"))
        self.assertIn("bbox_recovered_by_pixel_match", rec.flags)
        self.assertIn("bbox recovered by pixel match (score=0.93)", rec.association_basis)
        self.assertEqual(rec.confidence, 0.90)

    def test_extractor_supplied_bbox_is_unchanged(self):
        img = ExtractedImage(1, 1, "a.webp", "h", 10, 20, bboxes=[(50.0, 100.0, 250.0, 500.0)])
        rec = self._join(img)
        self.assertEqual(rec.confidence, 0.98)
        self.assertNotIn("bbox_recovered_by_pixel_match", rec.flags)

    def test_image_without_bbox_still_needs_review(self):
        rec = self._join(ExtractedImage(1, 1, "a.webp", "h", 10, 20))
        self.assertEqual((rec.record_type, rec.verification_status, rec.product_name), ("image_without_metadata", "needs_review", None))


@unittest.skipUnless(CARVING_PDF and os.path.isdir(FIX), "Seron Carving reference PDF / fixtures not available")
class CarvingThreeApprovedCorrections(unittest.TestCase):
    """p8 Craft Dior Thunder, p9 Craft Iris Grey, p11 Craft Amazon Crema (approved Step 23 corrections)."""
    CASES = {  # fixture -> (page, image_index, printed name, SKU)
        "p08_i59.webp": (8, 59, "Craft Dior Thunder", "SE-DIO-CR-800X1600-MAT"),
        "p09_i62.webp": (9, 62, "Craft Iris Grey", "SE-IRI-CR-800X1600-MAT-GRY"),
        "p11_i66.webp": (11, 66, "Craft Amazon Crema", "SE-AMA-CR-800X1600-MAT-CRM"),
    }
    NEGATIVES = {"p08_i57.webp": (8, 57), "p30_i97.webp": (30, 97), "p31_i99.webp": (31, 99)}

    @classmethod
    def setUpClass(cls):
        from app.unified_usb_hook import build_pdf_records
        cls.tmp = tempfile.mkdtemp()
        cat = os.path.join(cls.tmp, "cat")
        os.makedirs(os.path.join(cat, "images"))
        with open(os.path.join(cat, "images.csv"), "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["page", "image_index", "filename", "width", "height", "bbox_x0", "bbox_y0", "bbox_x1", "bbox_y1"])
            for name, (pg, ix, *_r) in list(cls.CASES.items()) + [(n, (p, i)) for n, (p, i) in cls.NEGATIVES.items()]:
                shutil.copy(os.path.join(FIX, name), os.path.join(cat, "images", name))
                im = Image.open(os.path.join(FIX, name))
                w.writerow([pg, ix, name, im.width, im.height, "", "", "", ""])      # exactly what the live CSV holds for region-recovered tiles
        res = build_pdf_records(CARVING_PDF, cat, 0.0, run_dir=os.path.join(cls.tmp, "run"), allow_full=True)
        cls.res = res
        cls.by = {(p.original_page, p.image_index): p for p in res["products"]}
        apply_skus_to_products(res["products"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def test_three_corrections_match_with_printed_names_and_page_evidence(self):
        for _fx, (pg, ix, name, _sku) in self.CASES.items():
            p = self.by[(pg, ix)]
            self.assertEqual((p.product_name, p.verification_status, p.record_type), (name, "verified", "tile"), (pg, ix))
            self.assertEqual((p.brand, p.collection, p.size, p.thickness, p.finish),
                             ("Seron", "Craft Collection", "800x1600mm", "9mm", "Matt Carving"))
            self.assertIn("bbox_recovered_by_pixel_match", p.flags)
            self.assertIn(f"page={pg};", p.association_basis)
            self.assertLessEqual(p.confidence, 0.90)
            self.assertIsNone(p.colour_variant)          # no colour inferred

    def test_three_skus_are_the_reported_ones(self):
        for _fx, (pg, ix, _name, sku) in self.CASES.items():
            p = self.by[(pg, ix)]
            self.assertEqual((p.product_code, p.sku_status), (sku, "generated"), (pg, ix))

    def test_lifestyle_and_flat_crops_stay_unmatched(self):
        for _fx, (pg, ix) in self.NEGATIVES.items():
            p = self.by[(pg, ix)]
            self.assertEqual((p.verification_status, p.product_name, p.product_code), ("needs_review", None, None), (pg, ix))
        rec = self.res["bbox_recovery"]
        self.assertEqual(sorted(t for t, *_ in rec["recovered"]), ["p008:i59", "p009:i62", "p011:i66"])


if __name__ == "__main__":
    unittest.main()
