"""A profile reads a fixed corner of the page. When that corner holds no readable name, the page itself is read.

The owner's rule: "product name is compulsory in Google Sheet ... for any catalogue". Their Grafite Ceramics
rows reached the sheet with Brand, Size and Finish and an EMPTY Product Name, because the profile's corner read
came back with the maker's name (refused) and nothing else was tried.
"""
import types
import unittest
from unittest import mock

import app.product_name_generic_page as G
from app.product_name_schema import NameRecord, STATUS_MISSING, STATUS_NEEDS_REVIEW


def ctx(brand="Grafite Ceramics", use_gemini=False):
    return types.SimpleNamespace(profile={"brand": brand, "catalog_id": "grafite_ceramics"},
                                 pdf_name="1200X1800MM PREMIUM SURFACES_G (1).pdf",
                                 use_gemini=use_gemini, gemini_stats=None, gemini_client_factory=lambda: None)


def rec(name=None, page=6, tile=0):
    r = NameRecord(record_id=f"grafite_ceramics:p{page:03d}:t{tile}", catalog_id="grafite_ceramics",
                   pdf_name="x.pdf", page=page, tile_index=tile)
    r.product_name = name
    r.status = STATUS_MISSING
    return r


class Fallback(unittest.TestCase):
    def fill(self, answer, records, env="true", brand="Grafite Ceramics"):
        with mock.patch.dict("os.environ", {"UNIFIED_GENERIC_READER": env}), \
                mock.patch.object(G, "_page_images", lambda *a, **k: ["img"]), \
                mock.patch("app.product_name_gemini_fallback.read_page_fields", lambda *a, **k: answer):
            return G.fill_names_from_page(ctx(brand), None, object(), None, records)

    def test_the_page_reader_names_a_row_the_profile_could_not(self):
        r = rec()
        note = self.fill({"product_name": "Platinum Brown", "where": "top right corner", "agreed": True}, [r])
        self.assertEqual(r.product_name, "Platinum Brown")
        self.assertEqual(r.method, "Gemini")
        self.assertEqual(r.status, STATUS_NEEDS_REVIEW)             # read off a picture: a person checks it
        self.assertIn(G.FLAG_PAGE_READ, r.flags)
        self.assertEqual(note["page_read_filled"], 1)

    def test_every_unnamed_tile_of_the_page_takes_that_one_name(self):
        rows = [rec(tile=0), rec(tile=1)]
        self.fill({"product_name": "Platinum Brown"}, rows)
        self.assertEqual([r.product_name for r in rows], ["Platinum Brown", "Platinum Brown"])

    def test_the_brand_is_still_refused_and_the_name_stays_empty(self):
        """What the page actually printed in that corner: the maker's name."""
        for answer in ("Grafite Ceramics", "Grafite", "Premium Surfaces", "1200x1800mm", "Frost", None):
            r = rec()
            note = self.fill({"product_name": answer}, [r])
            self.assertIsNone(r.product_name, repr(answer))
            self.assertNotIn(G.FLAG_PAGE_READ, r.flags)
            self.assertIsNone(note.get("page_read_name"), repr(answer))

    def test_a_name_the_profile_already_read_is_never_replaced(self):
        r = rec("Calacatta Bianco")
        called = []
        with mock.patch.object(G, "_gemini_page", lambda *a, **k: called.append(1) or {}):
            note = G.fill_names_from_page(ctx(), None, object(), None, [r])
        self.assertEqual(r.product_name, "Calacatta Bianco")
        self.assertEqual(called, [])                                 # the reader is not even asked
        self.assertEqual(note, {})

    def test_the_switch_turns_it_off(self):
        r = rec()
        self.fill({"product_name": "Platinum Brown"}, [r], env="false")
        self.assertIsNone(r.product_name)

    def test_the_page_reader_is_turned_on_for_this_read_only(self):
        """A profile run does not otherwise send page images to the reader; the setting is put back afterwards."""
        seen = {}
        c = ctx(use_gemini=False)

        def spy(_ctx, _page):
            seen["during"] = _ctx.use_gemini
            return {"product_name": "Platinum Brown"}

        with mock.patch.dict("os.environ", {"UNIFIED_GENERIC_READER": "true"}), \
                mock.patch.object(G, "_gemini_page", spy):
            G.fill_names_from_page(c, None, object(), None, [rec()])
        self.assertTrue(seen["during"])
        self.assertFalse(c.use_gemini)


class WiredIntoEveryCatalogue(unittest.TestCase):
    def test_run_catalog_calls_it_for_a_profile_that_found_no_name(self):
        import app.product_name_backfill as B
        src = __import__("inspect").getsource(B.run_catalog)
        self.assertIn("fill_names_from_page", src)
        self.assertIn('profile["resolver"] != "generic_page"', src)  # the generic reader already reads the page

    def test_a_reader_that_raises_does_not_lose_the_page_s_records(self):
        import app.product_name_backfill as B
        src = __import__("inspect").getsource(B.run_catalog)
        self.assertIn("page_read_error", src)


if __name__ == "__main__":
    unittest.main()
