"""The generic reader: ANY catalogue, with no profile written for it, still gives up its product name and tile size.

The owner's rule, in their words: "कोई भी XYZ कैटलॉग" -- whatever catalogue they run, these two fields must be
found. What the generic reader knows is what the owner taught us by marking their own catalogues: the name is a
short label in the panel's corner or a caption by the swatch, the size is printed along the bottom edge. These
tests hold it to that, and hold it to reading rather than guessing.
"""
import json
import os
import tempfile
import unittest

from app.product_name_generic_page import (FLAG, _blocks, plausible_label, size_in)

try:
    import pymupdf
except ImportError:                                           # pragma: no cover - environment without pymupdf
    pymupdf = None


class Label(unittest.TestCase):
    def test_a_short_printed_label_can_be_a_product_name(self):
        self.assertEqual(plausible_label("Nordic Beige"), "Nordic Beige")
        self.assertEqual(plausible_label("  Rock Olive  "), "Rock Olive")

    def test_the_brand_the_series_and_the_catalogue_line_are_not_names(self):
        self.assertIsNone(plausible_label("Grafite ceramics", brand="Grafite ceramics"))
        self.assertIsNone(plausible_label("Nordic Series"))
        self.assertIsNone(plausible_label("Brillo Collection"))
        self.assertIsNone(plausible_label("Seron Granito Pvt Ltd"))

    def test_the_badges_and_the_contact_lines_are_not_names(self):
        for t in ("LIVE", "PHOTO", "Tap Here", "www.grafiteceramics.com", "+91-94919 71000", "Page 12"):
            self.assertIsNone(plausible_label(t), t)

    def test_a_size_or_a_thickness_is_not_a_name(self):
        self.assertIsNone(plausible_label("1200x1800mm"))
        self.assertIsNone(plausible_label("9mm"))

    def test_a_sentence_is_not_a_label(self):
        self.assertIsNone(plausible_label("Dead Matt Non-Reflective Smooth Frost Finish In Five Classy Shades"))


class Size(unittest.TestCase):
    def test_the_printed_size_is_read_as_printed(self):
        self.assertEqual(size_in("1200x1800mm")["size"], "1200x1800mm")
        self.assertEqual(size_in("600 X 1200")["size"], "600x1200mm")

    def test_centimetres_become_the_same_tile_in_millimetres(self):
        self.assertEqual(size_in("120x180cm")["size"], "1200x1800mm")

    def test_a_thickness_or_a_year_is_not_a_tile_size(self):
        self.assertIsNone(size_in("9mm"))
        self.assertIsNone(size_in("Catalogue 2025"))


class Blocks(unittest.TestCase):
    class M:                                                   # the two fields _blocks uses
        height = 800.0

        def __init__(self, spans):
            self.spans = spans

    class S:
        def __init__(self, text, x0, y0, x1, y1, size):
            self.text, self.x0, self.y0, self.x1, self.y1, self.size = text, x0, y0, x1, y1, size

    def test_a_name_printed_on_two_lines_is_one_label(self):
        m = self.M([self.S("Nordic", 900, 60, 980, 76, 13.4), self.S("Beige", 905, 78, 980, 94, 13.4)])
        self.assertEqual([b["text"] for b in _blocks(m)], ["Nordic Beige"])

    def test_lines_in_different_columns_stay_apart(self):
        m = self.M([self.S("Nordic", 900, 60, 980, 76, 13.4), self.S("Frost", 100, 78, 180, 94, 13.4)])
        self.assertEqual(sorted(b["text"] for b in _blocks(m)), ["Frost", "Nordic"])

    def test_lines_in_different_type_sizes_stay_apart(self):
        m = self.M([self.S("Nordic", 900, 60, 980, 76, 20.0), self.S("Series", 905, 78, 980, 94, 9.0)])
        self.assertEqual(sorted(b["text"] for b in _blocks(m)), ["Nordic", "Series"])


@unittest.skipUnless(pymupdf, "pymupdf not installed")
class WholeCatalogue(unittest.TestCase):
    """A catalogue page built the way the owner's marked catalogues are printed, with NO profile for it."""

    def page(self, doc, *, text=True):
        pg = doc.new_page(width=1191, height=842)
        swatch = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 420, 900))     # a real picture, as a tile is
        swatch.set_rect(swatch.irect, (210, 200, 185))
        pg.insert_image(pymupdf.Rect(880, 120, 1130, 700), pixmap=swatch)
        if text:
            pg.insert_text((950, 76), "Nordic", fontsize=13.4)       # the name, in the panel's corner
            pg.insert_text((950, 94), "Beige", fontsize=13.4)
            pg.insert_text((890, 760), "1200x1800mm", fontsize=13.4)  # the size, along the bottom edge
            pg.insert_text((1080, 760), "Frost", fontsize=13.4)
            pg.insert_text((1050, 800), "Nordic Series", fontsize=13.4)
        return pg

    def run_on(self, *, text=True, client_factory=None):
        from app.product_name_backfill import run_catalog
        from app.unified_usb_hook import generic_profile
        tmp = tempfile.mkdtemp()
        pdf = os.path.join(tmp, "Some Brand XYZ Catalogue.pdf")
        doc = pymupdf.open()
        self.page(doc, text=text)                                  # text=False: a scanned page, no text layer at all
        doc.save(pdf)
        doc.close()
        res = run_catalog(pdf, generic_profile(pdf), os.path.join(tmp, "out"), pages=[1],
                          use_gemini=bool(client_factory), gemini_client_factory=client_factory, allow_full=True)
        return [r.to_dict() for r in res["records"]]

    def test_an_unknown_catalogue_with_a_text_layer_gives_up_its_name_and_size(self):
        rows = self.run_on()
        self.assertTrue(rows, "no record at all for a page that prints a name")
        r = rows[0]
        self.assertEqual(r["product_name"], "Nordic Beige")
        self.assertEqual(r["size"], "1200x1800mm")
        self.assertEqual(r["method"], "Text")
        self.assertEqual(r["status"], "needs_review")             # no profile confirms this layout
        self.assertIn(FLAG, r["flags"])
        self.assertNotIn("Nordic Series", str(r["product_name"]))  # the series line is not the name
        self.assertNotIn("Frost", str(r["product_name"]))          # nor the finish beside the size

    def test_a_scanned_catalogue_is_read_from_the_page_image(self):
        """No text layer: the page reader is asked, and told where these catalogues print the two fields."""
        seen = {}

        class Resp:
            text = json.dumps({"product_name": "Rock Olive", "size": "1200x1800mm", "finish": "Frost",
                               "where": "top right corner of the right panel"})

        class Models:
            def generate_content(self, **kw):
                seen["called"] = seen.get("called", 0) + 1
                return Resp()

        class Client:
            models = Models()

        rows = self.run_on(text=False, client_factory=lambda: Client())
        self.assertGreaterEqual(seen.get("called", 0), 2, "the page is read more than once, as the crops are")
        self.assertTrue(rows)
        r = rows[0]
        self.assertEqual(r["product_name"], "Rock Olive")
        self.assertEqual(r["size"], "1200x1800mm")
        self.assertEqual(r["method"], "Gemini")
        self.assertEqual(r["status"], "needs_review")              # a reading is never auto-verified
        self.assertIn(FLAG, r["flags"])

    def test_a_scanned_catalogue_without_gemini_invents_nothing(self):
        rows = self.run_on(text=False)
        for r in rows:
            self.assertIn(r["product_name"], (None, ""))
            self.assertEqual(r["status"], "missing_name")


if __name__ == "__main__":
    unittest.main()
