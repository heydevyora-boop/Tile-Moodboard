"""Profiles built from the REAL page layouts (text positions/sizes + picture rectangles) of the Seron 120x180 slab catalogues and the
Shape Touch catalogues. The fixtures are real pages; the PDFs are rebuilt from them, then the real matcher and the real name engine run."""
import glob
import json
import os
import tempfile
import unittest

import pymupdf

from app.product_name_backfill import run_catalog
from app.unified_profile_match import match_profile

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "layouts")


def rebuild(stem: str) -> str:
    d = json.load(open(os.path.join(FIX, stem + ".json"), encoding="utf-8"))
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 320, 320), False)
    pix.set_rect(pix.irect, (180, 170, 150))
    doc = pymupdf.open()
    for p in d["pages"]:
        while len(doc) < p["page"] - 1:                                    # keep the REAL page numbers: fixtures hold selected pages only
            doc.new_page()
        pg = doc.new_page(width=p["w"], height=p["h"])
        for x0, y0, x1, y1 in p["images"]:
            if x1 - x0 > 1 and y1 - y0 > 1:
                pg.insert_image(pymupdf.Rect(x0, y0, x1, y1), pixmap=pix)
        for ln in p["lines"]:
            pg.insert_text((ln["b"][0], ln["b"][3] - 0.22 * ln["sz"]), ln["t"], fontsize=ln["sz"], fontname="helv")
    path = os.path.join(tempfile.mkdtemp(), d["pdf"])
    doc.save(path)
    doc.close()
    return path


def names(stem):
    pdf = rebuild(stem)
    prof = match_profile(pdf)["profile"]
    recs = run_catalog(pdf, prof, tempfile.mkdtemp(), allow_full=True)["records"]
    return prof, recs


class Slab(unittest.TestCase):
    def test_feb24_colorbody_page_gives_name_size_thickness_finish_body(self):
        prof, recs = names("Seron_120x180cm_15mm_E-Catalogue_Feb_24")
        self.assertEqual(prof["catalog_id"], "seron_slab_120x180_colorbody")
        main = [r for r in recs if r.status == "verified"]
        self.assertEqual([r.product_name for r in main], ["Lorex white", "Magnetic"])
        for r in main:
            self.assertEqual((r.size, r.thickness, r.finish, r.extra.get("body_type")), ("1200x1800mm", "15mm", "Glossy", "Colorbody"))
        self.assertEqual({r.page for r in recs}, {6, 8})                   # feature/cover pages (5, 7) produce nothing

    def test_one_title_covers_all_pictures_of_the_page_and_only_the_largest_is_verified(self):
        _p, recs = names("Seron_120x180cm_15mm_E-Catalogue_Feb_24")
        page6 = [r for r in recs if r.page == 6]
        self.assertEqual(len(page6), 4)                                    # big photo + 3 thumbnails; mask duplicates counted once
        self.assertEqual(sorted(r.status for r in page6), ["structural"] * 3 + ["verified"])
        self.assertTrue(all(r.product_name == "Lorex white" for r in page6))
        self.assertTrue(all("secondary_picture_of_page_title" in r.flags for r in page6 if r.status == "structural"))

    def test_july26_uses_finishes_label_and_9mm(self):
        prof, recs = names("seron_120x180cm_e-catalogue_july_26")
        self.assertEqual(prof["catalog_id"], "seron_slab_120x180_july26")
        main = [r for r in recs if r.status == "verified"]
        self.assertTrue(main)
        self.assertEqual({(r.thickness, r.size) for r in main}, {("9mm", "1200x1800mm")})
        self.assertTrue(all(r.finish for r in main))
        self.assertNotIn("body_type", main[0].extra)                       # label not printed in this edition -> not invented

    def test_may25_matches_the_colorbody_profile_too(self):
        prof, recs = names("seron_120x180cm_glossy_15mm_ecatalogue_may_25")
        self.assertEqual(prof["catalog_id"], "seron_slab_120x180_colorbody")
        self.assertEqual([r.product_name for r in recs if r.status == "verified"][0], "Italian crema")

    def test_value_is_read_from_under_its_own_label_even_when_line_boxes_overlap(self):
        _p, recs = names("Seron_120x180cm_15mm_E-Catalogue_Feb_24")
        r = [x for x in recs if x.status == "verified"][0]
        self.assertEqual(r.raw_text["thickness"], "15mm")                   # not the Random count ('2') printed at the far right


class ShapeTouch(unittest.TestCase):
    def test_detail_pages_only_caption_pages_make_no_records(self):
        prof, recs = names("Shape_touch_600x1200mm_Seron_v4")
        self.assertEqual(prof["catalog_id"], "seron_shapetouch_60x120")
        self.assertEqual({r.page for r in recs}, {7, 9})
        self.assertEqual([r.product_name for r in recs if r.status == "verified"], ["Amazon Grande", "Art Stone Natural"])
        self.assertTrue(all(r.size == "600x1200mm" for r in recs))
        self.assertTrue(all(r.thickness is None and r.finish is None for r in recs))     # not printed -> empty, never guessed

    def test_pro_edition_uses_the_same_profile(self):
        prof, recs = names("Shape_touch_Pro_600x1200mm_Seron_v5")
        self.assertEqual(prof["catalog_id"], "seron_shapetouch_60x120")
        self.assertIn("Decora Imaza", [r.product_name for r in recs])


class NoCrossTalk(unittest.TestCase):
    def test_each_fixture_pdf_gets_exactly_its_own_profile(self):
        want = {"Seron_120x180cm_15mm_E-Catalogue_Feb_24": "seron_slab_120x180_colorbody",
                "seron_120x180cm_glossy_15mm_ecatalogue_may_25": "seron_slab_120x180_colorbody",
                "seron_120x180cm_e-catalogue_july_26": "seron_slab_120x180_july26",
                "Shape_touch_600x1200mm_Seron_v4": "seron_shapetouch_60x120",
                "Shape_touch_Pro_600x1200mm_Seron_v5": "seron_shapetouch_60x120"}
        for stem, cid in want.items():
            with self.subTest(stem):
                self.assertEqual(match_profile(rebuild(stem))["profile"]["catalog_id"], cid)

    def test_a_look_alike_name_without_the_text_is_not_assigned(self):
        d = tempfile.mkdtemp()
        doc = pymupdf.open()
        doc.new_page().insert_text((50, 60), "Another brand 1200x1800mm")
        p = os.path.join(d, "seron_120x180cm_e-catalogue_july_26.pdf")
        doc.save(p)
        self.assertIsNone(match_profile(p)["profile"])

    def test_original_profiles_still_win_their_own_pdfs(self):
        for name, cid in (("SERON_UNIVERSAL_COLLECTION.pdf", "seron_universal"), ("Seron_80x160cm_Carving.pdf", "seron_carving_80x160")):
            self.assertEqual(match_profile(name)["profile"]["catalog_id"], cid)


if __name__ == "__main__":
    unittest.main()
