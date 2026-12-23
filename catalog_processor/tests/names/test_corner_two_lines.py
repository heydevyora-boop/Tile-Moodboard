"""The corner prints the name on two lines, and the two readings of it overlap.

The owner's sheet filled with 'Rock Rock Olive', 'Swiss Swiss Grey', 'Platinum Platinum Brown': the first word of
every two-word name was repeated. The corner is read in two strips that overlap by a hair so no printed line is
cut in half; a reader looking at the lower strip can see the line above it and answers with the WHOLE label, and
the two answers were being joined as they came.
"""
import types
import unittest

import app.product_name_corner_label as C


def ctx(brand="Grafite Ceramics", pdf="1200X1800MM PREMIUM SURFACES_G (1).pdf", catalogue=None):
    return types.SimpleNamespace(profile={"brand": brand, "catalogue_name": catalogue}, pdf_name=pdf)


class MergeLines(unittest.TestCase):
    def test_a_reading_already_held_by_another_is_not_repeated(self):
        for parts, want in (
                (["Rock", "Rock Olive"], "Rock Olive"),            # the owner's 'Rock Rock Olive'
                (["Swiss", "Swiss Grey"], "Swiss Grey"),
                (["Platinum", "Platinum Brown"], "Platinum Brown"),
                (["Celina Cream", "Celina"], "Celina Cream"),      # whichever strip holds the whole label
                (["Classic", "Classic Carrara"], "Classic Carrara")):
            self.assertEqual(C._merge_lines(parts), want, parts)

    def test_two_genuinely_different_lines_are_still_joined(self):
        self.assertEqual(C._merge_lines(["Essenziale", "Grey"]), "Essenziale Grey")
        self.assertEqual(C._merge_lines(["Endmatch", "Grey"]), "Endmatch Grey")

    def test_one_line_alone_is_left_as_it_is(self):
        self.assertEqual(C._merge_lines(["Lexus"]), "Lexus")
        self.assertIsNone(C._merge_lines([]))

    def test_a_repeated_word_inside_a_real_name_survives(self):
        """'Grey Grey Stone' is not two readings of one label; containment is checked between readings only."""
        self.assertEqual(C._merge_lines(["Grey Grey Stone"]), "Grey Grey Stone")

    def test_covers_matches_only_whole_words_in_order(self):
        self.assertTrue(C._covers("Rock Olive", "Rock"))
        self.assertTrue(C._covers("Rock Olive", "rock olive"))
        self.assertFalse(C._covers("Rock Olive", "Olive Rock"))    # order matters
        self.assertFalse(C._covers("Rockland", "Rock"))            # not a word
        self.assertFalse(C._covers("Rock", "Rock Olive"))


class NeverTheMaker(unittest.TestCase):
    def test_the_logo_in_the_corner_is_not_a_product_name(self):
        for bad in ("Grafite Ceramics", "Grafite", "grafite ceramics", "Premium Surfaces"):
            self.assertIsNone(C._not_the_maker(bad, ctx()), bad)

    def test_a_real_label_passes(self):
        for good in ("Rock Olive", "Essenziale Grey", "Platinum Brown", "Astoria"):
            self.assertEqual(C._not_the_maker(good, ctx()), good)

    def test_a_name_that_merely_starts_with_the_brand_word_passes(self):
        self.assertEqual(C._not_the_maker("Grafite Stone Olive", ctx()), "Grafite Stone Olive")

    def test_the_catalogue_title_from_the_profile_is_refused_too(self):
        self.assertIsNone(C._not_the_maker("Nordic Series", ctx(catalogue="Nordic Series")))


if __name__ == "__main__":
    unittest.main()
