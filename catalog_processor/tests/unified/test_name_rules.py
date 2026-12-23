"""One set of rules for what a product name is, applied by every reader -- the engine, the generic reader, and the
image extractor's own reading (the rows the sheet shows with Method `extractor`).

The owner asked for exactly that: "same goes for extractor method na jo sheet mai mention h". Every example below
is either from a catalogue they marked for us or from a run they sent in.
"""
import unittest

from app.product_name_rules import plausible_label, size_in
from app.unified_extractor_names import usable_name

#: real printed names, from the owner's own catalogues and runs
NAMES = ["Laurent Gold", "Volakas Grigio", "Fabric Oak", "Nordic Beige", "Calacatta Bianco", "Rock Olive",
         "PIANO BLACK", "Statuario Gold", "Picket Cora", "Satin Beige", "St. Laurent", "Shape touch Pro"]

#: what came back from real runs and is NOT a product name
NOT_NAMES = [
    ("UNKNOWN", "the extractor's own 'I could not read it'"),
    ("None", "the same, spelled another way"),
    ("touch.Shape", "a file-name token from 'Shape touch Pro 600x1200mm Seron_v5.pdf'"),
    ("seron_v5", "the same"),
    ("Brillo Collection", "the catalogue's collection line"),
    ("Universal Collection", "the same"),
    ("Nordic Series", "the series line"),
    ("Seron Granito Pvt Ltd", "the company"),
    ("LIVE PHOTO", "a badge printed on every page"),
    ("Tap Here", "the same"),
    ("Frost", "a bare surface word, printed beside the size"),
    ("Matt", "the same"),
    ("PGVT", "the same"),
    ("9mm", "a thickness"),
    ("600x1200mm", "a size"),
    ("www.grafiteceramics.com", "the brand's web address"),
    ("+91-94919 71000", "a phone number"),
    ("Page 12", "a page number"),
    ("1200", "digits alone"),
    ("Dead Matt Non-Reflective Smooth Frost Finish In Five Classy Shades", "a sentence of marketing copy"),
]


class TheSameRulesEverywhere(unittest.TestCase):
    def test_a_printed_name_passes_both_readers(self):
        for n in NAMES:
            self.assertEqual(plausible_label(n), n, n)
            self.assertEqual(usable_name(n), n, f"{n}: refused on the extractor path but kept on the engine path")

    def test_what_is_not_a_name_is_refused_by_both_readers(self):
        for bad, why in NOT_NAMES:
            self.assertIsNone(plausible_label(bad), f"{bad} ({why})")
            self.assertIsNone(usable_name(bad), f"{bad} ({why}): the sheet would show it as a product name")

    def test_the_brand_alone_is_refused_on_both_paths(self):
        self.assertIsNone(plausible_label("Grafite Ceramics", brand="Grafite Ceramics"))
        self.assertIsNone(usable_name("Adicon", brand="Adicon"))

    def test_a_finish_word_inside_a_longer_name_is_kept(self):
        """'Frost' alone is the finish; 'Frost Grey' is what the tile is called. Only the bare word is refused."""
        for n in ("Satin Beige", "Frost Grey", "Matt Carrara"):
            self.assertEqual(usable_name(n), n, n)

    def test_the_size_rules_are_shared_too(self):
        self.assertEqual(size_in("120x180cm")["size"], "1200x1800mm")
        self.assertEqual(size_in("600 X 1200")["size"], "600x1200mm")
        self.assertIsNone(size_in("9mm"))

    def test_the_generic_reader_and_the_extractor_read_from_one_module(self):
        """Not two copies that can drift apart: both import the same rules."""
        import app.product_name_generic_page as G
        import app.product_name_rules as R
        self.assertIs(G.plausible_label, R.plausible_label)
        self.assertIs(G.size_in, R.size_in)


if __name__ == "__main__":
    unittest.main()
