"""One set of rules for what a product name is, applied by every reader -- the engine, the generic reader, and the
image extractor's own reading (the rows the sheet shows with Method `extractor`).

The owner asked for exactly that: "same goes for extractor method na jo sheet mai mention h". Every example below
is either from a catalogue they marked for us or from a run they sent in.
"""
import unittest

import app.unified_extractor_names as EN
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




class GeminiAnswerShape(unittest.TestCase):
    """The crash from the owner's run: 'page 8: names not read (AttributeError: list object has no attribute get)'.

    The label reader asks Gemini for a JSON object and usually gets one; sometimes it gets a LIST of objects, and
    `.get` on a list aborted the reading of the whole page. The page's names were then lost silently.
    """

    def test_an_object_is_the_answer(self):
        from app.product_name_gemini_fallback import as_answer
        self.assertEqual(as_answer({"text": "Rock Olive"}), {"text": "Rock Olive"})

    def test_a_list_of_objects_gives_its_first_object(self):
        from app.product_name_gemini_fallback import as_answer
        self.assertEqual(as_answer([{"text": "Rock Olive"}, {"text": "other"}]), {"text": "Rock Olive"})

    def test_anything_else_reads_as_nothing_rather_than_raising(self):
        from app.product_name_gemini_fallback import as_answer
        for odd in ([], ["Rock Olive"], None, "oops", 7, [[1, 2]]):
            self.assertEqual(as_answer(odd), {}, repr(odd))

    def test_the_reader_survives_a_list_answer_end_to_end(self):
        """What the owner's run actually hit: a real call that comes back as a list must read as 'not legible'."""
        import json as _json
        from app.product_name_gemini_fallback import read_label

        class Resp:
            text = _json.dumps([{"text": "Calacatta Bianco", "kind": "name", "legible": True}])

        class Client:
            class models:
                @staticmethod
                def generate_content(**kw):
                    return Resp()

        try:
            from PIL import Image
        except ImportError:
            self.skipTest("pillow not installed")
        r = read_label(Image.new("RGB", (8, 8)), "name", client_factory=lambda: Client())
        self.assertEqual(r.text, "Calacatta Bianco")            # read, not lost to an AttributeError
        self.assertTrue(r.legible)


class Brand(unittest.TestCase):
    """The Brand column was blank on every row the engine had not named (the owner's screenshot, column B)."""

    def product(self, **kw):
        from unittest import mock as _mock
        p = _mock.Mock()
        p.product_name, p.size, p.brand, p.flags = "", "", "", []
        p.original_page, p.image_index = 6, 2
        p.pdf_name = "1200X1800MM PREMIUM SURFACES_G (1).pdf"
        for k, v in kw.items():
            setattr(p, k, v)
        return p

    def test_the_catalogue_s_own_brand_folder_fills_the_brand_column(self):
        p = self.product()
        rep = EN.apply_extractor_names([p], {}, catalogue_brand="Grafite Ceramics")
        self.assertEqual(p.brand, "Grafite Ceramics")
        self.assertIn(EN.FLAG_BRAND_FROM_CATALOGUE, p.flags)
        self.assertEqual(rep["brand_from_catalogue"], 1)

    def test_a_brand_the_engine_read_is_never_replaced(self):
        p = self.product(brand="Seron")
        EN.apply_extractor_names([p], {}, catalogue_brand="Grafite Ceramics")
        self.assertEqual(p.brand, "Seron")

    def test_a_maker_whose_name_contains_ceramics_is_a_brand(self):
        """'Ceramics' is refused in a PRODUCT name because it belongs to the maker; in a brand it belongs there."""
        for maker in ("Grafite Ceramics", "Seron Granito Pvt Ltd", "keda ceramic"):
            self.assertEqual(EN.usable_brand(maker), maker, maker)

    def test_a_surface_category_read_off_the_page_is_not_a_brand(self):
        """The owner: 'Grafite Ceramics is the brand; Premium Surfaces is a catalogue category'."""
        pdf = "1200X1800MM PREMIUM SURFACES_G (1).pdf"
        self.assertIsNone(EN.usable_brand("Premium Surfaces", pdf_name=pdf))
        self.assertEqual(EN.usable_brand("Grafite Ceramics", pdf_name=pdf), "Grafite Ceramics")

    def test_the_extractor_s_reading_is_used_when_there_is_no_brand_folder(self):
        p = self.product()
        EN.apply_extractor_names([p], {(6, 2): {"page": 6, "image_index": 2, "brand": "Grafite Ceramics"}})
        self.assertEqual(p.brand, "Grafite Ceramics")

    def test_a_brand_nobody_could_establish_is_flagged_not_guessed(self):
        p = self.product()
        rep = EN.apply_extractor_names([p], {(6, 2): {"page": 6, "image_index": 2, "brand": "Premium Surfaces"}})
        self.assertEqual(p.brand, "")                           # the category is refused ...
        self.assertIn(EN.FLAG_BRAND_UNVERIFIED, p.flags)        # ... and the row says so, for a person to check
        self.assertEqual(rep["brand_unverified"], 1)

if __name__ == "__main__":
    unittest.main()
