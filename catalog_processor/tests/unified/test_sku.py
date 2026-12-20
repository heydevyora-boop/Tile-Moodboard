"""SKU: BRAND2-PRODUCT3-COLLECTION2-SIZE-FINISH[-COLOUR]  (colour optional).

Formatting, missing fields, optional colour, dictionary strictness, duplicate detection,
collisions, determinism and order independence."""
import copy
import json
import os
import random
import re
import tempfile
import unittest

from app.unified_sku import (DictionaryError, ST_AMBIGUOUS, ST_COLLISION, ST_GENERATED, ST_MISSING,
                             ST_UNMAPPED, assign_skus, build_sku, format_size, letters, load_dictionary,
                             resolve_colour, resolve_finish)

D = load_dictionary()


def f(**kw):
    base = dict(brand="Seron", product_name="ORACLE", collection="Universal Collection",
                size="1200x1800mm", finish="Matt", colour_variant=None)
    base.update(kw)
    return base


class Formatting(unittest.TestCase):
    def test_approved_examples_exact(self):
        self.assertEqual(build_sku(f(colour_variant="Crema")).sku, "SE-ORA-UN-1200X1800-MAT-CRM")
        self.assertEqual(build_sku(f()).sku, "SE-ORA-UN-1200X1800-MAT")

    def test_uppercase_and_hyphen_separated_only(self):
        sku = build_sku(f(brand="seron", product_name="oracle", collection="universal collection")).sku
        self.assertEqual(sku, "SE-ORA-UN-1200X1800-MAT")
        self.assertRegex(sku, r"^[A-Z]{2}-[A-Z]{3}-[A-Z]{2}-\d+X\d+-[A-Z]{3}(-[A-Z]{3})?$")

    def test_spaces_symbols_and_accents_removed(self):
        self.assertEqual(letters(" o'rA-cle  "), "ORACLE")
        self.assertEqual(letters("Crème"), "CREME")
        sku = build_sku(f(brand=" Se-ron ", product_name="  O'racle ", collection="  Un!iversal Collection")).sku
        self.assertEqual(sku, "SE-ORA-UN-1200X1800-MAT")

    def test_size_formatting_is_consistent(self):
        for raw in ("1200x1800mm", "1200 X 1800", "1200\u00d71800 mm", "1200X1800MM"):
            self.assertEqual(format_size(raw), "1200X1800", raw)
        self.assertEqual(format_size("800x1600mm"), "800X1600")
        self.assertEqual(format_size("150x259mm"), "150X259")        # printed value kept, never "corrected"
        self.assertIsNone(format_size("1200"))
        self.assertIsNone(format_size(None))
        self.assertIsNone(format_size("big"))

    def test_segment_letters_come_from_the_start_of_each_value(self):
        sku = build_sku(f(brand="Morson", product_name="Kronos Gray", collection="Earthen", size="600x1200mm",
                          finish="Structure Matt", colour_variant="Gray")).sku
        self.assertEqual(sku, "MO-KRO-EA-600X1200-MAT-GRY")


class MissingFields(unittest.TestCase):
    def test_each_mandatory_field_blocks_the_sku(self):
        for key in ("brand", "product_name", "collection", "size", "finish"):
            for empty in (None, "", "   "):
                r = build_sku(f(**{key: empty}))
                self.assertIsNone(r.sku, key)
                self.assertEqual(r.status, ST_MISSING)
                self.assertTrue(any(key in i for i in r.issues), (key, r.issues))

    def test_nothing_is_invented_for_a_missing_field(self):
        r = build_sku(f(collection=None))
        self.assertIsNone(r.sku)
        self.assertIsNone(r.candidate_sku)

    def test_too_short_values_are_not_padded(self):
        self.assertIsNone(build_sku(f(product_name="AB")).sku)
        self.assertIsNone(build_sku(f(brand="S")).sku)
        self.assertIsNone(build_sku(f(collection="U")).sku)
        self.assertIsNone(build_sku(f(product_name="123")).sku)       # no letters

    def test_unusable_size_blocks_the_sku(self):
        r = build_sku(f(size="n/a"))
        self.assertIsNone(r.sku)
        self.assertIn("size", " ".join(r.issues))


class OptionalColour(unittest.TestCase):
    def test_colour_absent_segment_is_omitted_completely(self):
        for empty in (None, "", "  "):
            sku = build_sku(f(colour_variant=empty)).sku
            self.assertEqual(sku, "SE-ORA-UN-1200X1800-MAT")
            self.assertEqual(len(sku.split("-")), 5)
            self.assertNotRegex(sku, r"-(NA|N/A|XX|00)\b|--|-$")

    def test_colour_present_is_appended(self):
        self.assertEqual(build_sku(f(colour_variant="Crema")).sku.split("-")[-1], "CRM")
        self.assertEqual(len(build_sku(f(colour_variant="Crema")).sku.split("-")), 6)

    def test_printed_colour_without_dictionary_entry_withholds_instead_of_dropping(self):
        r = build_sku(f(colour_variant="Peacock"))
        self.assertIsNone(r.sku)
        self.assertEqual(r.status, ST_UNMAPPED)
        self.assertIn("Peacock", " ".join(r.issues))

    def test_suspected_typos_are_not_corrected_into_a_colour(self):
        self.assertIsNone(build_sku(f(colour_variant="Send")).sku)       # not silently "Sand"

    def test_colour_spelling_variants_share_one_abbreviation(self):
        self.assertEqual(resolve_colour("Grey", D)[0], resolve_colour("GRAY", D)[0])

    def test_colour_value_is_not_modified_and_never_guessed_from_other_fields(self):
        # Option B: a colour word PRINTED in the product name is a colour source; nothing is taken from the image
        r = build_sku(f(product_name="Kronos Black"))
        self.assertEqual(r.sku, "SE-KRO-UN-1200X1800-MAT-BLK")
        self.assertEqual(r.segments["colour_source"], "name")
        self.assertEqual(build_sku(f(product_name="Kronos Moon")).sku, "SE-KRO-UN-1200X1800-MAT")   # no colour word: none


class Finish(unittest.TestCase):
    def test_single_finish_type_with_attribute_words(self):
        self.assertEqual(resolve_finish("Glossy, Pearl, Craft, R10", D), ("GLO", None))
        self.assertEqual(resolve_finish("Matt Carving", D), ("MAT", None))
        self.assertEqual(resolve_finish("Structure Matt", D), ("MAT", None))

    def test_two_finish_types_are_ambiguous(self):
        r = build_sku(f(finish="MATT / GLOSSY"))
        self.assertIsNone(r.sku)
        self.assertEqual(r.status, ST_AMBIGUOUS)

    def test_only_attribute_words_has_no_finish_type(self):
        r = build_sku(f(finish="Pearl, Craft"))
        self.assertIsNone(r.sku)
        self.assertEqual(r.status, ST_AMBIGUOUS)

    def test_unknown_finish_word_withholds(self):
        r = build_sku(f(finish="Sugar"))
        self.assertIsNone(r.sku)
        self.assertEqual(r.status, ST_UNMAPPED)


class Uniqueness(unittest.TestCase):
    def test_different_size_finish_or_colour_give_different_skus(self):
        base = build_sku(f(colour_variant="Crema")).sku
        self.assertNotEqual(base, build_sku(f(colour_variant="Crema", size="800x1600mm")).sku)
        self.assertNotEqual(base, build_sku(f(colour_variant="Crema", finish="Glossy")).sku)
        self.assertNotEqual(base, build_sku(f(colour_variant="Ivory")).sku)
        self.assertNotEqual(base, build_sku(f()).sku)                  # colour vs no colour

    def test_collision_between_different_products_withholds_both(self):
        a = f(brand="Seron", product_name="Orange", collection="Craft Collection", size="800x1600mm",
              finish="Matt Carving")
        b = f(brand="Seron", product_name="Orangery", collection="Craft Collection", size="800x1600mm",
              finish="Matt Carving")
        results, rep = assign_skus([a, b])
        self.assertEqual([r.sku for r in results], [None, None])
        self.assertEqual([r.status for r in results], [ST_COLLISION, ST_COLLISION])
        self.assertEqual(results[0].candidate_sku, "SE-ORA-CR-800X1600-MAT")
        self.assertEqual(len(rep["collision_groups"]), 1)
        self.assertEqual(rep["collision_groups"][0]["sku"], "SE-ORA-CR-800X1600-MAT")
        self.assertEqual(results[0].collides_with, [1])
        self.assertEqual(rep["skus_accepted"], 0)

    def test_no_suffix_or_alternative_format_is_ever_added(self):
        a, b = f(product_name="Oracle"), f(product_name="Oraclex")
        results, _ = assign_skus([a, b])
        self.assertTrue(all(r.sku is None for r in results))
        self.assertTrue(all(r.candidate_sku == "SE-ORA-UN-1200X1800-MAT" for r in results))

    def test_same_product_listed_twice_is_not_a_collision_and_not_merged(self):
        results, rep = assign_skus([f(), f(), f(size="800x1600mm")])
        self.assertEqual(results[0].sku, results[1].sku)
        self.assertEqual(results[1].repeated_product_of, 0)
        self.assertEqual(rep["repeated_product_rows"], 1)
        self.assertEqual(rep["collision_groups"], [])
        self.assertEqual(rep["unique_skus_accepted"], 2)
        self.assertEqual(len(results), 3)                              # nothing removed or merged

    def test_collision_with_an_earlier_dataset_is_detected(self):
        first, _ = assign_skus([f()])
        existing = {first[0].sku: first[0].identity}
        results, rep = assign_skus([f(product_name="Oracleo")], existing=existing)
        self.assertEqual(results[0].status, ST_COLLISION)
        self.assertTrue(rep["collision_groups"][0]["also_in_existing_dataset"])
        results2, _ = assign_skus([f()], existing=existing)            # same product again: fine
        self.assertEqual(results2[0].status, ST_GENERATED)

    def test_uniqueness_across_catalogues_in_one_dataset(self):
        other = f(brand="Seron", product_name="Oraclez", collection="Universal Collection")
        results, _ = assign_skus([f(), other])
        self.assertTrue(all(r.status == ST_COLLISION for r in results))

    def test_accepted_skus_are_unique_per_distinct_product(self):
        rows = [f(size=s, finish=fi, colour_variant=c) for s in ("600x1200mm", "800x1600mm", "1200x1800mm")
                for fi in ("Matt", "Glossy") for c in (None, "Crema", "Ivory")]
        results, rep = assign_skus(rows)
        skus = [r.sku for r in results]
        self.assertEqual(len(skus), len(set(skus)))
        self.assertEqual(rep["skus_accepted"], 18)


class Determinism(unittest.TestCase):
    def test_same_input_same_sku(self):
        outs = {build_sku(f(colour_variant="Crema")).sku for _ in range(25)}
        self.assertEqual(outs, {"SE-ORA-UN-1200X1800-MAT-CRM"})

    def test_result_does_not_depend_on_row_order(self):
        rows = [f(size="600x1200mm"), f(product_name="Basalt A", collection="Craft Collection"),
                f(product_name="Basalt B", collection="Craft Collection"), f(finish="Glossy"),
                f(colour_variant="Ivory"), f(brand=None)]
        base, _ = assign_skus(rows)
        want = {json.dumps(rows[i], sort_keys=True): (base[i].sku, base[i].status) for i in range(len(rows))}
        for seed in range(8):
            order = list(range(len(rows)))
            random.Random(seed).shuffle(order)
            res, _ = assign_skus([rows[i] for i in order])
            for pos, i in enumerate(order):
                self.assertEqual((res[pos].sku, res[pos].status), want[json.dumps(rows[i], sort_keys=True)])

    def test_original_values_are_never_modified(self):
        rows = [f(colour_variant="Crema"), f(product_name="Basalt A", collection="Craft Collection")]
        before = copy.deepcopy(rows)
        assign_skus(rows)
        self.assertEqual(rows, before)


class Dictionary(unittest.TestCase):
    def _write(self, d):
        t = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(d, t)
        t.close()
        self.addCleanup(os.unlink, t.name)
        return t.name

    def test_shipped_dictionary_is_valid(self):
        self.assertTrue(D["finish_types"])
        self.assertTrue(D["colours"])
        for ab in list(D["finish_types"].values()) + list(D["colours"].values()):
            self.assertRegex(ab, r"^[A-Z0-9]{2,4}$")

    def test_bad_abbreviation_rejected(self):
        with self.assertRaises(DictionaryError):
            load_dictionary(self._write({"finish_types": {"MATT": "m a"}, "colours": {}}))

    def test_lowercase_key_rejected(self):
        with self.assertRaises(DictionaryError):
            load_dictionary(self._write({"finish_types": {"matt": "MAT"}, "colours": {}}))

    def test_word_cannot_be_type_and_ignored_attribute(self):
        with self.assertRaises(DictionaryError):
            load_dictionary(self._write({"finish_types": {"MATT": "MAT"}, "colours": {},
                                         "finish_attributes_ignored_for_sku": ["MATT"]}))


class Isolation(unittest.TestCase):
    def test_module_imports_no_google_erp_or_production_code(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "..", "app", "unified_sku.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIsNone(re.search(r"^\s*(from|import)\s+(app\.)?(google_|drive_|backend_sync|catalog_pipeline|"
                                    r"main_step6_complete|gemini_service|googleapiclient|requests)", src, re.M))


if __name__ == "__main__":
    unittest.main()
