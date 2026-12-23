import unittest

from app.unified_join import ExtractedImage, join, validate_association
from app.unified_record import UnifiedProduct, catalogue_from_pdf_name, set_collection


def img(page, idx, sha, bbox, file=None):
    return ExtractedImage(original_page=page, image_index=idx, file=file or f"f_{page}_{idx}.jpg", sha256=sha,
                          width=100, height=100, xref=idx, bboxes=[bbox])


def nr(rid, page, bbox, name="X", size="600x1200mm", status="verified", rtype="tile", **kw):
    d = dict(record_id=rid, page=page, bbox=bbox, product_name=name, size=size, status=status, record_type=rtype,
             flags=[], candidate_names=[], series_name=None, brand="Brand", thickness="9mm", finish=None,
             colour_variant=None, method="Text", confidence=0.98)
    d.update(kw)
    return d


def run(images, names, **kw):
    base = dict(catalog_id="cat", pdf_name="c.pdf", catalogue_name="Cat Name", catalogue_source="caller")
    base.update(kw)
    return join(images, names, **base)


class Association(unittest.TestCase):
    def test_overlap_assigns_name(self):
        out, rep = run([img(5, 1, "a", (0, 0, 100, 100))], [nr("r1", 5, (2, 2, 100, 100), name="ORACLE")])
        self.assertEqual(out[0].product_name, "ORACLE")
        self.assertEqual(out[0].verification_status, "verified")
        self.assertIn("bbox_iou", out[0].association_basis)

    def test_wrong_page_never_assigned(self):
        ok, _ = validate_association(img(5, 1, "a", (0, 0, 100, 100)), nr("r1", 6, (0, 0, 100, 100)))
        self.assertFalse(ok)
        out, rep = run([img(5, 1, "a", (0, 0, 100, 100))], [nr("r1", 6, (0, 0, 100, 100))])
        self.assertIsNone(out[0].product_name)
        self.assertEqual(out[0].record_type, "image_without_metadata")
        self.assertEqual(len(rep["name_records_without_image"]), 1)

    def test_low_overlap_is_not_a_match(self):
        out, _ = run([img(5, 1, "a", (0, 0, 100, 100))], [nr("r1", 5, (80, 80, 300, 300))])
        self.assertIsNone(out[0].product_name)
        self.assertEqual(out[0].verification_status, "needs_review")

    def test_conflicting_names_stay_unassigned(self):
        out, rep = run([img(5, 1, "a", (0, 0, 100, 100))],
                       [nr("r1", 5, (0, 0, 100, 100), name="A"), nr("r2", 5, (0, 0, 100, 100), name="B")])
        self.assertIsNone(out[0].product_name)
        self.assertEqual(out[0].candidate_names, ["A", "B"])
        self.assertEqual(out[0].verification_status, "needs_review")
        self.assertIn("association_conflict", out[0].flags)
        self.assertEqual(rep["conflicts"], 1)

    def test_same_name_two_placements_is_not_a_conflict(self):
        i = ExtractedImage(5, 1, "f.jpg", "a", 100, 100, 1, [(0, 0, 100, 100), (200, 0, 300, 100)])
        out, _ = run([i], [nr("r1", 5, (0, 0, 100, 100), name="A"), nr("r2", 5, (200, 0, 300, 100), name="A")])
        self.assertEqual(out[0].product_name, "A")

    def test_needs_review_name_record_keeps_candidate_only(self):
        out, _ = run([img(10, 1, "a", (0, 0, 100, 100))],
                     [nr("r1", 10, (0, 0, 100, 100), name=None, status="needs_review",
                         candidate_names=["Bali Stone Black"])])
        self.assertIsNone(out[0].product_name)
        self.assertEqual(out[0].candidate_names, ["Bali Stone Black"])
        self.assertEqual(out[0].verification_status, "needs_review")

    def test_a_name_read_but_not_confirmed_is_still_written_and_marked(self):
        """The owner's rule: Product Name must reach the sheet. The doubt is carried, not the blank."""
        out, _ = run([img(10, 1, "a", (0, 0, 100, 100))],
                     [nr("r1", 10, (0, 0, 100, 100), name="Grace Stone Brown", status="needs_review")])
        self.assertEqual(out[0].product_name, "Grace Stone Brown")
        self.assertEqual(out[0].verification_status, "needs_review")
        self.assertIn("name_needs_review", out[0].flags)
        self.assertIn("Grace Stone Brown", out[0].candidate_names)

    def test_two_readings_that_contradict_each_other_are_still_held_back(self):
        """One unconfirmed reading is what the page says; two that differ would mean choosing between them."""
        out, _ = run([img(10, 1, "a", (0, 0, 100, 100))],
                     [nr("r1", 10, (0, 0, 100, 100), name="Grace Stone Brown", status="needs_review",
                         flags=["gemini_reads_disagree:name"])])
        self.assertIsNone(out[0].product_name)
        self.assertIn("Grace Stone Brown", out[0].candidate_names)

    def test_nothing_read_leaves_the_cell_empty(self):
        out, _ = run([img(10, 1, "a", (0, 0, 100, 100))],
                     [nr("r1", 10, (0, 0, 100, 100), name=None, status="missing_name")])
        self.assertIsNone(out[0].product_name)

    def test_structural_status_is_preserved_not_upgraded(self):
        out, _ = run([img(15, 1, "a", (0, 0, 100, 100))],
                     [nr("r1", 15, (0, 0, 100, 100), name="Artic Ice", status="structural")])
        self.assertEqual(out[0].verification_status, "structural")


class Duplicates(unittest.TestCase):
    def test_identical_content_flagged_not_removed(self):
        out, rep = run([img(4, 1, "same", (0, 0, 100, 100)), img(4, 2, "same", (200, 0, 300, 100))], [])
        self.assertEqual(len(out), 2)
        self.assertIsNone(out[0].duplicate_of)
        self.assertEqual(out[1].duplicate_of, out[0].unified_id)
        self.assertIn("duplicate_content", out[1].flags)
        self.assertEqual(rep["duplicate_content"], 1)

    def test_same_name_size_page_flagged(self):
        out, _ = run([img(4, 1, "a", (0, 0, 100, 100)), img(4, 2, "b", (200, 0, 300, 100))],
                     [nr("r1", 4, (0, 0, 100, 100), name="N"), nr("r2", 4, (200, 0, 300, 100), name="N")])
        self.assertTrue(any(f.startswith("duplicate_name_size_of") for f in out[1].flags))

    def test_unified_id_uses_original_page(self):
        out, _ = run([img(37, 3, "a", (0, 0, 10, 10))], [])
        self.assertEqual(out[0].unified_id, "cat:p037:i03")


class CatalogueVsCollection(unittest.TestCase):
    NAMED = dict(catalog_id="c")

    def test_catalogue_and_collection_are_separate_fields(self):
        out, _ = run([img(9, 1, "a", (0, 0, 100, 100))], [nr("r1", 9, (0, 0, 100, 100), name="Oita")],
                     catalogue_name="Morson Earthen", collection_printed="Bali Stone",
                     collection_evidence="page 9 section heading")
        self.assertEqual(out[0].catalogue_name, "Morson Earthen")
        self.assertEqual(out[0].collection, "Bali Stone")
        self.assertEqual(out[0].collection_source, "page 9 section heading")
        self.assertNotEqual(out[0].catalogue_name, out[0].collection)

    def test_collection_genuinely_absent_stays_empty_and_is_reported(self):
        out, _ = run([img(9, 1, "a", (0, 0, 100, 100))], [nr("r1", 9, (0, 0, 100, 100), name="Oita")],
                     catalogue_name="Morson Earthen")
        self.assertIsNone(out[0].collection)
        self.assertIn("collection", out[0].missing_fields)
        self.assertEqual(out[0].catalogue_name, "Morson Earthen")     # catalogue still present

    def test_collection_is_never_copied_from_catalogue_name(self):
        out, _ = run([img(9, 1, "a", (0, 0, 100, 100))], [], catalogue_name="Seron Universal Collection")
        self.assertIsNone(out[0].collection)

    def test_profile_default_is_a_hint_not_a_collection(self):
        out, _ = run([img(9, 1, "a", (0, 0, 100, 100))], [nr("r1", 9, (0, 0, 100, 100))],
                     profile_collection_hint="Earthen")
        self.assertIsNone(out[0].collection)
        self.assertEqual(out[0].profile_collection_hint, "Earthen")

    def test_printed_collection_without_evidence_is_ignored(self):
        rec = UnifiedProduct("u", "Cat", "caller", "c.pdf", 1, 1, "f", "h")
        set_collection(rec, "Bali Stone", None)
        self.assertIsNone(rec.collection)
        self.assertIn("collection_without_evidence_ignored", rec.flags)

    def test_empty_printed_collection_is_absent(self):
        rec = UnifiedProduct("u", "Cat", "caller", "c.pdf", 1, 1, "f", "h")
        set_collection(rec, "  ", "page 2")
        self.assertIsNone(rec.collection)

    def test_catalogue_name_from_pdf_file_name(self):
        self.assertEqual(
            catalogue_from_pdf_name("4b318eff-Morson_Picket_Series_Luxotic__600X1200_Catalogue.pdf"),
            "Morson Picket Series Luxotic 600X1200 Catalogue")


class MissingFields(unittest.TestCase):
    def test_missing_fields_reported_not_guessed(self):
        out, _ = run([img(5, 1, "a", (0, 0, 100, 100))],
                     [nr("r1", 5, (0, 0, 100, 100), name="N", size=None, thickness=None)])
        self.assertIn("size", out[0].missing_fields)
        self.assertIn("thickness", out[0].missing_fields)
        self.assertIn("finish", out[0].missing_fields)
        self.assertNotIn("product_name", out[0].missing_fields)


if __name__ == "__main__":
    unittest.main()
