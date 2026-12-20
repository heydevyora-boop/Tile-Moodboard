"""Option B: colour printed in the product name (approved dictionary only)."""
import copy
import random
import unittest

from app.unified_sku import (ST_COLLISION, ST_CONFLICT, ST_GENERATED, ST_UNMAPPED, assign_skus, build_sku,
                             load_dictionary, name_colour_tokens)

D = load_dictionary()


def r(name, colour=None, **kw):
    base = dict(brand="Seron", product_name=name, collection="Craft Collection", size="800x1600mm",
                finish="Matt Carving", colour_variant=colour)
    base.update(kw)
    return base


def one(name, colour=None, **kw):
    return build_sku(r(name, colour, **kw), D)


class MappedVariants(unittest.TestCase):
    def test_spec_example(self):
        self.assertEqual(one("Craft Dior Grey").sku, "SE-DIO-CR-800X1600-MAT-GRY")

    def test_every_approved_colour_word_in_a_name(self):
        for word, abbr in {"White": "WHT", "Bianco": "WHT", "Black": "BLK", "Nero": "BLK", "Grey": "GRY", "Gray": "GRY",
                           "Gris": "GRY", "Brown": "BRN", "Beige": "BGE", "Ivory": "IVR", "Cream": "CRM",
                           "Crema": "CRM", "Taupe": "TPE"}.items():
            res = one(f"Craft Dior {word.upper()}")
            self.assertEqual(res.sku, f"SE-DIO-CR-800X1600-MAT-{abbr}", word)
            self.assertEqual(res.segments["colour_source"], "name")

    def test_colour_word_can_be_anywhere_whole_word_only(self):
        self.assertEqual(one("Craft Grey Stone").sku, "SE-GRE-CR-800X1600-MAT-GRY")
        self.assertEqual(one("Craft Creamy").sku, "SE-CRE-CR-800X1600-MAT")        # 'Creamy' is not CREAM
        self.assertEqual(one("Craft Whitehall").sku, "SE-WHI-CR-800X1600-MAT")
        self.assertEqual([a for _, a in name_colour_tokens("Magic-Grey / Stone", D)], ["GRY"])

    def test_no_colour_word_means_no_segment_and_no_placeholder(self):
        sku = one("Craft Rociado").sku
        self.assertEqual(sku, "SE-ROC-CR-800X1600-MAT")
        self.assertNotRegex(sku, r"-(NA|N/A|XX|00)\b|--|-$")

    def test_accent_and_case_insensitive(self):
        self.assertEqual(one("Craft Dior GRÍS").sku, "SE-DIO-CR-800X1600-MAT-GRY")      # same accent folding as the colour field lookup
        self.assertEqual(one("Craft Dior gris").sku, "SE-DIO-CR-800X1600-MAT-GRY")


class DuplicatePrevention(unittest.TestCase):
    def test_name_and_field_with_same_code_add_it_once(self):
        res = one("Grace Stone Bianco", "Bianco", brand="Morson", collection="Earthen", size="600x1200mm",
                  finish="Structure Matt")
        self.assertEqual(res.sku, "MO-GRA-EA-600X1200-MAT-WHT")
        self.assertEqual(res.segments["colour_source"], "name+field")
        self.assertEqual(res.sku.count("WHT"), 1)

    def test_synonyms_in_name_and_field_are_the_same_colour(self):
        self.assertEqual(one("Craft Dior Gray", "Grey").sku, "SE-DIO-CR-800X1600-MAT-GRY")
        self.assertEqual(one("Craft Dior Crema", "Cream").sku, "SE-DIO-CR-800X1600-MAT-CRM")

    def test_same_colour_word_twice_in_a_name_is_one_suffix(self):
        self.assertEqual(one("Craft Grey Grey").sku, "SE-GRE-CR-800X1600-MAT-GRY")

    def test_field_only_still_works(self):
        res = one("Craft Dior", "Ivory")
        self.assertEqual((res.sku, res.segments["colour_source"]), ("SE-DIO-CR-800X1600-MAT-IVR", "field"))


class ConflictingEvidence(unittest.TestCase):
    def test_name_and_field_disagree(self):
        res = one("Craft Dior Grey", "Ivory")
        self.assertIsNone(res.sku)
        self.assertEqual(res.status, ST_CONFLICT)
        self.assertIn("colour conflict", " ".join(res.issues))

    def test_several_colour_words_in_one_name(self):
        res = one("Craft Black White")
        self.assertIsNone(res.sku)
        self.assertEqual(res.status, ST_CONFLICT)
        self.assertIn("several colour words", " ".join(res.issues))

    def test_conflict_is_counted_in_the_report(self):
        _, rep = assign_skus([r("Craft Dior Grey", "Ivory"), r("Craft Rociado")])
        self.assertEqual(rep["colour_conflict_rows"], 1)
        self.assertEqual(rep["status_counts"][ST_CONFLICT], 1)

    def test_field_unmapped_still_withholds_even_if_name_has_an_approved_word(self):
        res = one("Craft Dior Grey", "Steel")
        self.assertIsNone(res.sku)
        self.assertEqual(res.status, ST_UNMAPPED)


class UnmappedVariants(unittest.TestCase):
    def test_unapproved_trailing_variant_is_withheld_next_to_a_sibling(self):
        results, rep = assign_skus([r("Craft Dior Grey"), r("Craft Dior Thunder")])
        self.assertEqual(results[0].sku, "SE-DIO-CR-800X1600-MAT-GRY")
        self.assertIsNone(results[1].sku)
        self.assertEqual(results[1].status, ST_UNMAPPED)
        self.assertIn("'Thunder'", results[1].issues[0])
        self.assertEqual(results[1].segments["would_be_sku"], "SE-DIO-CR-800X1600-MAT")
        self.assertEqual(rep["variants_awaiting_dictionary_entry"], ["Thunder"])

    def test_variant_alone_is_not_withheld_and_nothing_is_invented(self):
        results, _ = assign_skus([r("Craft Dior Thunder")])
        self.assertEqual(results[0].sku, "SE-DIO-CR-800X1600-MAT")

    def test_two_unapproved_variants_are_both_withheld(self):
        results, _ = assign_skus([r("Craft Dior Thunder"), r("Craft Dior Onyx")])
        self.assertEqual([x.sku for x in results], [None, None])

    def test_other_size_or_finish_is_another_range(self):
        results, _ = assign_skus([r("Craft Dior Grey"), r("Craft Dior Thunder", size="600x1200mm")])
        self.assertEqual(results[1].sku, "SE-DIO-CR-600X1200-MAT")

    def test_unapproved_colour_field_values_stay_withheld(self):
        for v in ("Ice", "Send", "Cotto", "Thunder"):
            self.assertIsNone(one("Craft Dior", v).sku, v)

    def test_collection_prefix_word_is_not_a_variant(self):
        results, _ = assign_skus([r("Craft Rociado"), r("Craft Bottochino")])
        self.assertTrue(all(x.status == ST_GENERATED for x in results))


class RemainingCollisions(unittest.TestCase):
    def test_same_product_segment_and_colour_still_collides_and_is_withheld(self):
        results, rep = assign_skus([r("Craft Dior Grey"), r("Craft Dior Gray")])
        self.assertEqual([x.status for x in results], [ST_COLLISION] * 2)
        self.assertEqual([x.sku for x in results], [None, None])
        self.assertEqual(rep["collision_groups"][0]["sku"], "SE-DIO-CR-800X1600-MAT-GRY")

    def test_different_colours_no_longer_collide(self):
        results, rep = assign_skus([r("Craft Pearl Gray"), r("Craft Pearl Beige")])
        self.assertEqual([x.sku for x in results], ["SE-PEA-CR-800X1600-MAT-GRY", "SE-PEA-CR-800X1600-MAT-BGE"])
        self.assertEqual(rep["collision_groups"], [])

    def test_stoneland_grey_gris_style_collision(self):
        kw = dict(brand="Morson", collection="Earthen", size="600x1200mm", finish="Structure Matt")
        results, _ = assign_skus([r("Stoneland Grey", "Grey", **kw), r("Stoneland Gris", "Gris", **kw)])
        self.assertEqual([x.status for x in results], [ST_COLLISION] * 2)

    def test_same_product_listed_with_and_without_the_colour_field_is_not_a_collision(self):
        results, rep = assign_skus([r("Craft Dior Grey", "Grey"), r("Craft Dior Grey")])
        self.assertEqual({x.sku for x in results}, {"SE-DIO-CR-800X1600-MAT-GRY"})
        self.assertEqual(rep["collision_groups"], [])
        self.assertEqual(results[1].repeated_product_of, 0)

    def test_repeated_records_are_kept_and_share_the_sku(self):
        results, rep = assign_skus([r("Craft Dior Grey")] * 3)
        self.assertEqual(len(results), 3)
        self.assertEqual(len({x.sku for x in results}), 1)
        self.assertEqual(rep["repeated_product_rows"], 2)


class OriginalNameAndDeterminism(unittest.TestCase):
    def test_printed_name_and_fields_are_never_changed(self):
        rows = [r("Craft Dior Grey"), r("Craft Dior Thunder"), r("Craft Dior Gray", "Ivory"), r("Craft Pearl Gray")]
        before = copy.deepcopy(rows)
        assign_skus(rows)
        self.assertEqual(rows, before)
        self.assertEqual(rows[2]["product_name"], "Craft Dior Gray")        # spelling kept, not 'Grey'

    def test_order_independent_including_the_variant_rule(self):
        rows = [r("Craft Dior Grey"), r("Craft Dior Thunder"), r("Craft Pearl Gray"), r("Craft Pearl Beige"),
                r("Craft Rociado"), r("Craft Dior Gray"), r("Craft Stellar Light"), r("Craft Stellar Ivory")]
        base, _ = assign_skus(rows)
        want = {i: (base[i].sku, base[i].status) for i in range(len(rows))}
        for seed in range(10):
            order = list(range(len(rows)))
            random.Random(seed).shuffle(order)
            res, _ = assign_skus([rows[i] for i in order])
            for pos, i in enumerate(order):
                self.assertEqual((res[pos].sku, res[pos].status), want[i])

    def test_deterministic(self):
        self.assertEqual({one("Craft Dior Grey").sku for _ in range(10)}, {"SE-DIO-CR-800X1600-MAT-GRY"})

    def test_dictionary_is_still_the_approved_set(self):
        self.assertEqual(D["colours"], {"WHITE": "WHT", "BIANCO": "WHT", "BLACK": "BLK", "NERO": "BLK", "GREY": "GRY",
                                        "GRAY": "GRY", "GRIS": "GRY", "BROWN": "BRN", "BEIGE": "BGE", "IVORY": "IVR",
                                        "CREAM": "CRM", "CREMA": "CRM", "TAUPE": "TPE"})


if __name__ == "__main__":
    unittest.main()
