"""Approved SKU rules (dictionary v2 + Carving prefix exception)."""
import copy
import json
import os
import re
import tempfile
import unittest

import openpyxl
from PIL import Image

from app.unified_sku import (ST_COLLISION, ST_GENERATED, ST_MISSING, ST_UNMAPPED, ST_AMBIGUOUS, assign_skus, build_sku,
                             load_dictionary, product_segment, resolve_colour, resolve_finish)
from tests.names.build_review_workbook import apply_skus, build_unified_workbook

D = load_dictionary()
SKU_RE = re.compile(r"^[A-Z]{2}-[A-Z]{3}-[A-Z]{2}-\d+X\d+-(MAT|GLO)(-(WHT|BLK|GRY|BRN|BGE|IVR|CRM|TPE))?$")

APPROVED_COLOURS = {"WHITE": "WHT", "BIANCO": "WHT", "BLACK": "BLK", "NERO": "BLK", "GREY": "GRY", "GRAY": "GRY",
                    "GRIS": "GRY", "BROWN": "BRN", "BEIGE": "BGE", "IVORY": "IVR", "CREAM": "CRM", "CREMA": "CRM",
                    "TAUPE": "TPE"}
CARVING = dict(brand="Seron", collection="Craft Collection", size="800x1600mm", finish="Matt Carving",
               colour_variant=None)


def row(**kw):
    base = dict(CARVING, product_name="Craft Dior")
    base.update(kw)
    return base


class ApprovedFinish(unittest.TestCase):
    def test_only_matt_and_glossy_are_finish_types(self):
        self.assertEqual(D["finish_types"], {"MATT": "MAT", "GLOSSY": "GLO"})

    def test_approved_mappings(self):
        self.assertEqual(resolve_finish("Matt", D), ("MAT", None))
        self.assertEqual(resolve_finish("GLOSSY", D), ("GLO", None))

    def test_unapproved_finish_words_withhold(self):
        for word in ("Matte", "Gloss", "Polished", "Lappato", "Satin"):
            r = build_sku(row(finish=word))
            self.assertIsNone(r.sku, word)

    def test_texture_words_are_never_finish_types(self):
        for w in ("PEARL", "CRAFT", "MARBLE", "STRUCTURE", "STRUCTURED", "CARVING", "R9", "R10", "R11", "R12", "R13"):
            self.assertIn(w, D["finish_attributes_ignored_for_sku"])
            self.assertNotIn(w, D["finish_types"])
            self.assertIsNone(build_sku(row(finish=w)).sku, w)          # alone: no finish type

    def test_attributes_stay_out_of_the_sku_but_in_the_finish_value(self):
        r = row(finish="Glossy, Pearl, Craft, R10")
        self.assertTrue(build_sku(r).sku.endswith("-GLO"))
        self.assertEqual(r["finish"], "Glossy, Pearl, Craft, R10")

    def test_ambiguous_and_attribute_only_finishes_withheld(self):
        self.assertEqual(build_sku(row(finish="MATT / GLOSSY")).status, ST_AMBIGUOUS)
        for v in ("Craft", "Pearl", "Pearl, Craft"):
            self.assertIsNone(build_sku(row(finish=v)).sku, v)


class ApprovedColour(unittest.TestCase):
    def test_dictionary_is_exactly_the_approved_set(self):
        self.assertEqual(D["colours"], APPROVED_COLOURS)

    def test_each_approved_mapping_in_a_sku(self):
        for word, abbr in APPROVED_COLOURS.items():
            for src in (word, word.title(), word.lower()):
                r = build_sku(row(colour_variant=src))
                self.assertTrue(r.sku.endswith(f"-{abbr}"), (src, r.sku))

    def test_unapproved_colours_withhold_not_omit(self):
        for v in ("ICE", "SEND", "COTTO", "MOCA", "STEEL", "OLIVE", "FERN", "PEACOCK", "NAVY", "ALMOND", "BERRY",
                  "CALACATTA VIOLA", "Desert", "Cramel", "Yellow", "Green", "Blue", "Red", "Pink", "Orange"):
            r = build_sku(row(colour_variant=v))
            self.assertIsNone(r.sku, v)
            self.assertEqual(r.status, ST_UNMAPPED, v)
            self.assertIn("not in dictionary", " ".join(r.issues))

    def test_compound_labels_are_not_split(self):
        for v in ("TACL MATT", "EARTH MATT", "NATURAL GLOSSY", "NATURAL MATT", "ELEGANT WHITE", "ROYAL GREEN"):
            r = build_sku(row(colour_variant=v))
            self.assertIsNone(r.sku, v)
            self.assertEqual(r.status, ST_UNMAPPED, v)
            self.assertEqual(resolve_colour(v, D)[0], None)

    def test_colour_absent_omits_segment_only_when_genuinely_absent(self):
        self.assertEqual(build_sku(row()).sku, "SE-DIO-CR-800X1600-MAT")
        self.assertEqual(build_sku(row(colour_variant="")).sku, "SE-DIO-CR-800X1600-MAT")
        self.assertEqual(build_sku(row(colour_variant="Grey")).sku, "SE-DIO-CR-800X1600-MAT-GRY")


class CarvingPrefix(unittest.TestCase):
    EXPECT = {"Craft Dior Grey": "DIO", "Craft Pearl Gray": "PEA", "Craft Rociado": "ROC", "Craft Bottochino": "BOT",
              "Craft Culcutta Picasso": "CUL"}
    COLOUR = {"Craft Dior Grey": "-GRY", "Craft Pearl Gray": "-GRY"}      # Option B: colour word printed in the name

    def test_five_carving_products(self):
        for name, seg in self.EXPECT.items():
            self.assertEqual(build_sku(row(product_name=name)).sku, f"SE-{seg}-CR-800X1600-MAT{self.COLOUR.get(name, '')}", name)

    def test_applies_always_not_only_on_collision(self):
        self.assertEqual(build_sku(row(product_name="Craft Dior Grey")).segments["product"], "DIO")
        self.assertEqual(build_sku(row(product_name="Craft Dior Grey")).segments["product_word_skipped"], "Craft")

    def test_case_and_accent_insensitive_whole_word_only(self):
        self.assertEqual(product_segment("CRAFT Dior", "Craft Collection")[0], "DIO")
        self.assertEqual(product_segment("Crafty Dior", "Craft Collection")[0], "CRA")     # not the same word
        self.assertEqual(product_segment("Dior Craft", "Craft Collection")[0], "DIO")      # only the FIRST word
        self.assertEqual(product_segment("Oracle Crema", "Universal Collection")[0], "ORA")

    def test_other_catalogues_are_unaffected(self):
        u = dict(brand="Seron", product_name="ORACLE CREMA", collection="Universal Collection", size="1200x1800mm",
                 finish="Glossy", colour_variant=None)
        self.assertEqual(build_sku(u).sku, "SE-ORA-UN-1200X1800-GLO-CRM")     # CREMA printed in the name
        m = dict(brand="Morson", product_name="Kronos Gray", collection="Earthen", size="600x1200mm",
                 finish="Structure Matt", colour_variant="Gray")
        self.assertEqual(build_sku(m).sku, "MO-KRO-EA-600X1200-MAT-GRY")

    def test_nothing_left_after_skipping_is_withheld_not_guessed(self):
        r = build_sku(row(product_name="Craft"))
        self.assertIsNone(r.sku)
        self.assertEqual(r.status, ST_MISSING)
        self.assertIn("after skipping", " ".join(r.issues))
        self.assertIsNone(build_sku(row(product_name="Craft Ab")).sku)

    def test_original_product_name_is_never_changed(self):
        rows = [row(product_name=n) for n in self.EXPECT]
        before = copy.deepcopy(rows)
        apply = assign_skus(rows)
        self.assertEqual(rows, before)
        self.assertEqual([r["product_name"] for r in rows], list(self.EXPECT))

    def test_the_five_carving_products_no_longer_collide(self):
        results, rep = assign_skus([row(product_name=n) for n in self.EXPECT])
        self.assertEqual([r.status for r in results], [ST_GENERATED] * 5)
        self.assertEqual(rep["collision_groups"], [])
        self.assertEqual(len({r.sku for r in results}), 5)

    def test_dataset_wide_collision_still_withholds_after_the_exception(self):
        a, b = row(product_name="Craft Dior Grey"), row(product_name="Craft Dior Gray")      # both -> DIO + GRY
        results, rep = assign_skus([a, b])
        self.assertEqual([r.status for r in results], [ST_COLLISION] * 2)
        self.assertEqual([r.sku for r in results], [None, None])
        self.assertEqual(results[0].candidate_sku, "SE-DIO-CR-800X1600-MAT-GRY")      # no suffix / alt format
        self.assertEqual(len(rep["collision_groups"]), 1)


class FormatAndRepeats(unittest.TestCase):
    def test_every_generated_sku_matches_the_format(self):
        rows = [row(product_name=n, colour_variant=c) for n in ("Craft Dior", "Craft Rociado")
                for c in (None, "Grey", "Beige")]
        results, _ = assign_skus(rows)
        for r in results:
            self.assertRegex(r.sku, SKU_RE)

    def test_repeated_image_records_stay_separate_rows_with_the_same_sku(self):
        rows = [dict(row(product_name="Kronos Gray", brand="Morson", collection="Earthen", size="600x1200mm",
                         finish="Structure Matt", colour_variant="Gray"), page=40, image_index=i, product_code=None)
                for i in range(6)]
        rep = apply_skus(rows)
        self.assertEqual(len(rows), 6)
        self.assertEqual({r["product_code"] for r in rows}, {"MO-KRO-EA-600X1200-MAT-GRY"})
        self.assertEqual(rep["repeated_product_rows"], 5)
        self.assertEqual(rep["collision_groups"], [])

    def test_workbook_keeps_repeated_rows_blank_withheld_cells_and_one_page_column(self):
        with tempfile.TemporaryDirectory() as t:
            img = os.path.join(t, "a.jpg")
            Image.new("RGB", (40, 30), (9, 9, 9)).save(img, "JPEG")
            good = dict(brand="Morson", product_name="Kronos Gray", catalogue_name="Morson Earthen", collection="Earthen",
                        series=None, size="600x1200mm", thickness="9mm", finish="Structure Matt", colour_variant="Gray",
                        product_code=None, page=40, image_index=0, _image=img)
            bad = dict(good, colour_variant="Send", image_index=1)
            rows = [dict(good), dict(good, image_index=2), bad]
            apply_skus(rows)
            out = os.path.join(t, "w.xlsx")
            build_unified_workbook(rows, out)
            ws = openpyxl.load_workbook(out).active
            hdr = [c.value for c in ws[1]]
            self.assertEqual(hdr.count("Original PDF Page Number"), 1)
            self.assertEqual(ws.max_row, 4)                                   # nothing merged
            sku_col = hdr.index("Product Code / SKU") + 1
            self.assertEqual([ws.cell(r, sku_col).value for r in (2, 3, 4)],
                             ["MO-KRO-EA-600X1200-MAT-GRY", "MO-KRO-EA-600X1200-MAT-GRY", None])   # withheld = blank
            self.assertEqual(ws.cell(4, hdr.index("Colour / Variant") + 1).value, "Send")          # spelling preserved
            self.assertEqual(ws.cell(4, hdr.index("Product Name") + 1).value, "Kronos Gray")
            self.assertEqual(len(ws._images), 3)


if __name__ == "__main__":
    unittest.main()
