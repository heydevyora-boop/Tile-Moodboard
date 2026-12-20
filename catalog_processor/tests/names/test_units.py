"""Unit tests for the product-name modules and for the regression comparator
itself (a regression harness that cannot fail would be useless)."""
import unittest

from app.product_name_gemini_fallback import GeminiStats, read_label
from app.product_name_normalizer import (normalize_size, repair_ligatures, size_flags,
                                         spelling_variant_flags, strip_series_prefix)
from app.product_name_ocr import plausible_finish, plausible_name, plausible_size, plausible_thickness
from tests.names.run_names_regression import compare


class NormalizerTests(unittest.TestCase):
    def test_ligature_repair_only_fixes_encoding(self):
        self.assertEqual(repair_ligatures("Vitriǟed")[0], "Vitrified")
        self.assertEqual(repair_ligatures("Eǝortlessly")[0], "Effortlessly")
        self.assertEqual(repair_ligatures("Artic Gris"), ("Artic Gris", False))     # spelling untouched

    def test_size_normalisation_and_flags(self):
        self.assertEqual(normalize_size("800x 1600mm"), "800x1600mm")
        self.assertEqual(normalize_size("150 X 259"), "150x259mm")
        self.assertIsNone(normalize_size("no size here"))
        self.assertTrue(any("259" in f for f in size_flags("150x259mm")))
        self.assertEqual(size_flags("150x250mm"), [])

    def test_strip_prefix(self):
        self.assertEqual(strip_series_prefix("Grace Stone Bianco", "Grace Stone"), "Bianco")
        self.assertIsNone(strip_series_prefix("FERN", "SPIKE BARS"))

    def test_typo_flags_never_change_names(self):
        names = [("a", "Artic Bianco")] * 1 + [("b", "Artic Ice"), ("c", "Artic Crema"), ("d", "Arctic Ice")]
        out = spelling_variant_flags(names, {"send": "sand"})
        self.assertIn("possible_spelling_variant:arctic~artic", out["d"])
        out2 = spelling_variant_flags([("x", "Kronos Send")], {"send": "sand"})
        self.assertEqual(out2["x"], ["suspected_typo:send->?sand"])

    def test_two_common_spellings_are_not_flagged(self):
        names = [(f"g{i}", f"Colour{i} Grey") for i in range(4)] + [(f"y{i}", f"Other{i} Gray") for i in range(4)]
        self.assertEqual(spelling_variant_flags(names), {})


class OcrPlausibilityTests(unittest.TestCase):
    def test_predicates(self):
        self.assertTrue(plausible_name("OITA HASHI PLUM"))
        self.assertFalse(plausible_name("A B"))               # swatch tags are not names
        self.assertFalse(plausible_name("|"))
        self.assertTrue(plausible_size("150 X 259"))
        self.assertFalse(plausible_size("| s0x500"))
        self.assertTrue(plausible_thickness("8.5 MM"))
        self.assertTrue(plausible_finish("MATT / GLOSSY"))


class _FakeResp:
    def __init__(self, text): self.text = text


class _FakeModels:
    def __init__(self, text): self.text, self.calls = text, 0
    def generate_content(self, **kw):
        self.calls += 1
        return _FakeResp(self.text)


class _FakeClient:
    def __init__(self, text): self.models = _FakeModels(text)


class GeminiFallbackTests(unittest.TestCase):
    def setUp(self):
        from PIL import Image
        self.img = Image.new("RGB", (20, 10), "white")

    def test_disabled_makes_no_request(self):
        st = GeminiStats()
        res = read_label(self.img, "name", stats=st, enabled=False)
        self.assertFalse(res.available)
        self.assertEqual((st.requested, st.called, st.unavailable), (1, 0, 1))

    def test_fake_client_answer_is_never_high_confidence(self):
        try:
            import google.genai  # noqa: F401
        except Exception:
            self.skipTest("google-genai not installed in this environment")
        st = GeminiStats()
        client = _FakeClient('{"text": "FERN", "legible": true}')
        res = read_label(self.img, "variant", stats=st, client_factory=lambda: client)
        self.assertEqual(res.text, "FERN")
        self.assertLess(res.confidence, 0.9)                   # cannot auto-verify
        self.assertEqual(client.models.calls, 1)

    def test_illegible_gives_no_name(self):
        try:
            import google.genai  # noqa: F401
        except Exception:
            self.skipTest("google-genai not installed in this environment")
        client = _FakeClient('{"text": null, "legible": false}')
        res = read_label(self.img, "variant", client_factory=lambda: client)
        self.assertIsNone(res.text)


def _rec(page, idx, name, status="verified", rtype="tile", **kw):
    d = {"record_id": f"x:{page}:{idx}", "page": page, "record_type": rtype, "tile_index": idx,
         "product_name": name, "status": status, "flags": [], "series_name": None, "colour_variant": None,
         "size": None, "thickness": None, "finish": None}
    d.update(kw)
    return d


class ComparatorTests(unittest.TestCase):
    GOLD = {"pages_covered": [1], "expected": [
        {"page": 1, "record_type": "tile", "tile_index": 0, "product_name": "A", "status": "verified"},
        {"page": 1, "record_type": "tile", "tile_index": 1, "product_name": "B", "status": "verified"},
        {"page": 1, "record_type": "tile", "tile_index": 2, "product_name": None, "status_in": ["needs_review"]},
        {"page": 1, "record_type": "tile", "tile_index": 3, "product_name": "D", "flags_contain": ["suspected_typo"]},
    ]}

    def test_perfect_run(self):
        recs = [_rec(1, 0, "A"), _rec(1, 1, "B"), _rec(1, 2, None, "needs_review"),
                _rec(1, 3, "D", flags=["suspected_typo:x"])]
        r = compare(self.GOLD, recs)
        self.assertEqual(r["counts"]["correct"], 4)

    def test_detects_every_failure_kind(self):
        recs = [_rec(1, 0, "B"),                       # association mismatch (B belongs to tile 1)
                _rec(1, 1, None),                      # missing
                _rec(1, 2, "C", "verified"),           # false assignment + status
                _rec(1, 3, "Zed"),                     # incorrect (+ missing required flag)
                _rec(1, 9, "Extra")]                   # unexpected
        r = compare(self.GOLD, recs)
        c = r["counts"]
        self.assertEqual((c["association_mismatch"], c["missing"], c["false_assignment"], c["incorrect"]), (1, 1, 1, 1))
        self.assertEqual(len(r["unexpected_records"]), 1)

    def test_duplicate_output_detected(self):
        recs = [_rec(1, 0, "A"), _rec(1, 0, "A", record_id="x:dup"), _rec(1, 1, "B"),
                _rec(1, 2, None, "needs_review"), _rec(1, 3, "D", flags=["suspected_typo"])]
        r = compare(self.GOLD, recs)
        self.assertEqual(len(r["duplicate_record_ids"]), 1)


if __name__ == "__main__":
    unittest.main()
