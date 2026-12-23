"""The `corner_label` resolver: the owner's Grafite Ceramics layout (name in the page corner, size along the edge).

The owner marked both compulsory fields on three of these catalogues. These tests keep that layout honest: the two
fields are read where the owner marked them, the brand's own furniture never becomes a name, and nothing is invented
when a region prints nothing.
"""
import json
import os
import unittest

from app.product_name_corner_label import (_name_from_corner, _norm_size, _not_furniture, _reconcile_size)

PROFILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       "config", "name_profiles", "grafite_ceramics.json")


class Size(unittest.TestCase):
    def test_the_printed_size_is_read_as_printed(self):
        self.assertEqual(_norm_size("1200x1800mm")["size"], "1200x1800mm")
        self.assertEqual(_norm_size("600 X 1200")["size"], "600x1200mm")

    def test_centimetres_become_the_same_tile_in_millimetres(self):
        self.assertEqual(_norm_size("120x180cm")["size"], "1200x1800mm")

    def test_text_with_no_size_in_it_stays_empty(self):
        self.assertIsNone(_norm_size("Frost"))
        self.assertIsNone(_norm_size(None))

    def test_ocr_that_dropped_the_first_digit_is_repaired_by_the_catalogue_name(self):
        """'200x1800mm' off a crop of '1200X1800MM REGULAR SURFACES' is that size with its first digit lost."""
        out = _reconcile_size(_norm_size("200x1800mm"), _norm_size("1200X1800MM REGULAR SURFACES"))
        self.assertEqual(out["size"], "1200x1800mm")
        self.assertIn("first digit restored", out["raw"])

    def test_two_genuinely_different_sizes_leave_the_page_in_charge(self):
        out = _reconcile_size(_norm_size("600x1200mm"), _norm_size("1200X1800MM PREMIUM SURFACES"))
        self.assertEqual(out["size"], "600x1200mm")

    def test_the_catalogue_name_is_used_only_when_the_page_printed_nothing(self):
        self.assertEqual(_reconcile_size(None, _norm_size("1200X1800MM"))["size"], "1200x1800mm")
        self.assertIsNone(_reconcile_size(None, None))


class CornerText(unittest.TestCase):
    def test_the_brand_in_the_name_corner_is_not_part_of_the_name(self):
        self.assertEqual(_name_from_corner("Grafite ceramics Rock Olive"), "Rock Olive")
        self.assertEqual(_name_from_corner("Nordic Beige"), "Nordic Beige")

    def test_a_corner_holding_only_the_brand_names_nothing(self):
        self.assertIsNone(_name_from_corner("Grafite ceramics"))
        self.assertIsNone(_name_from_corner("   "))

    def test_the_live_photo_badge_is_never_read_as_a_series_or_finish(self):
        self.assertIsNone(_not_furniture("LIVE PHOTO"))
        self.assertIsNone(_not_furniture("Tap Here"))
        self.assertEqual(_not_furniture("Nordic Series"), "Nordic Series")
        self.assertEqual(_not_furniture("PGVT"), "PGVT")


class Profile(unittest.TestCase):
    def test_the_grafite_profile_marks_the_regions_the_owner_marked(self):
        p = json.load(open(PROFILE, encoding="utf-8"))
        self.assertEqual(p["resolver"], "corner_label")
        self.assertEqual(p["brand"], "Grafite Ceramics")
        for field in ("name", "size", "finish"):
            x0, y0, x1, y1 = p["regions"][field]
            self.assertTrue(0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1, field)
        self.assertGreater(p["regions"]["name"][3], 0.0)                     # name near the TOP of the page
        self.assertLess(p["regions"]["name"][3], 0.3)
        self.assertGreater(p["regions"]["size"][1], 0.7)                     # size near the BOTTOM edge
        self.assertIn("region_evidence", p)                                  # where each region came from

    def test_the_resolver_is_registered_for_product_pages(self):
        from app.product_name_backfill import HANDLED_TYPES
        from app.product_name_resolver import RESOLVERS
        self.assertIn("corner_label", RESOLVERS)
        self.assertEqual(HANDLED_TYPES["corner_label"], {"product"})


if __name__ == "__main__":
    unittest.main()
