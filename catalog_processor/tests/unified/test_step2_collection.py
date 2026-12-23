"""Step 2 regression tests: catalogue name and printed collection are separate fields.

Collection-present, collection-absent, never-from-catalogue-name, raw-text and
source-page evidence, and unchanged behaviour of the pre-existing fields.
"""
import glob
import json
import os
import tempfile
import unittest

import pymupdf

from app.product_name_resolver import (RESOLVERS, ResolveContext, _with_collection,
                                       find_printed_collection)
from app.product_name_schema import NameRecord

PROFILES = os.path.join(os.path.dirname(__file__), "..", "..", "config", "name_profiles")
UPLOADS = glob.glob("/mnt/user-data/uploads/*/*RED_MARK_TEST.pdf")


def profile(cid):
    with open(os.path.join(PROFILES, cid + ".json"), encoding="utf-8") as f:
        return json.load(f)


def ctx_for(prof):
    return ResolveContext(catalog_id=prof["catalog_id"], pdf_name="x.pdf", profile=prof, tiles_dir="/tmp/x",
                          tiles_rel="tiles")


def pdf_with_pages(path, texts):
    doc = pymupdf.open()
    for t in texts:
        page = doc.new_page(width=595, height=842)
        page.insert_textbox(pymupdf.Rect(40, 40, 555, 400), t, fontsize=11)
    doc.save(path)
    doc.close()
    return path


def real_pdf(token):
    for p in UPLOADS:
        if token.lower() in os.path.basename(p).lower():
            return p
    return None


class SchemaAdditive(unittest.TestCase):
    def test_new_fields_default_empty_and_old_fields_remain(self):
        d = NameRecord("id", "cat", "f.pdf", 3).to_dict()
        for k in ("catalogue_name", "collection", "collection_raw", "collection_source_page", "product_code"):
            self.assertIn(k, d)
            self.assertIsNone(d[k])
        for k in ("product_name", "series_name", "colour_variant", "brand", "size", "thickness", "finish",
                  "raw_text", "method", "confidence", "status", "flags", "candidate_names", "evidence"):
            self.assertIn(k, d)


class PrintedCollectionRule(unittest.TestCase):
    RULE = {"mode": "printed_text", "evidence_pages": [2], "regex": "our (Universal Collection)", "group": 1}

    def _find(self, texts, rule=None, **extra):
        with tempfile.TemporaryDirectory() as t:
            doc = pymupdf.open(pdf_with_pages(os.path.join(t, "a.pdf"), texts))
            prof = {"catalog_id": "c", "collection_rule": rule or self.RULE, **extra}
            try:
                return find_printed_collection(ctx_for(prof), doc)
            finally:
                doc.close()

    def test_collection_present_keeps_raw_text_and_source_page(self):
        r = self._find(["cover", "welcome\nwith our Universal Collection, a name that embodies"])
        self.assertEqual(r["value"], "Universal Collection")
        self.assertEqual(r["page"], 2)
        self.assertIn("our Universal Collection", r["raw"])

    def test_collection_absent_when_text_not_printed(self):
        self.assertIsNone(self._find(["cover", "nothing about any range here"]))

    def test_mode_none_never_returns_a_collection(self):
        self.assertIsNone(self._find(["our Universal Collection"], rule={"mode": "none", "evidence_pages": []}))

    def test_no_rule_means_no_collection_even_with_static_profile_value(self):
        # the old behaviour copied profile["collection"] onto every record
        with tempfile.TemporaryDirectory() as t:
            doc = pymupdf.open(pdf_with_pages(os.path.join(t, "a.pdf"), ["x"]))
            prof = {"catalog_id": "c", "collection": "Earthen", "catalogue_name": "Morson Earthen"}
            self.assertIsNone(find_printed_collection(ctx_for(prof), doc))
            doc.close()

    def test_only_declared_evidence_pages_are_read(self):
        # printed on page 1 but the rule points at page 2 -> not found
        self.assertIsNone(self._find(["with our Universal Collection", "blank"]))

    def test_evidence_page_outside_pdf_is_ignored(self):
        self.assertIsNone(self._find(["x"], rule={**self.RULE, "evidence_pages": [9]}))

    def test_ligature_damage_repaired_but_raw_kept(self):
        class Page:                                   # stub: the damaged glyph is only in the real PDF's encoding
            def get_text(self, _mode):
                return "the unre\u01dfned Earthen range"

        class Doc:
            def __len__(self):
                return 1

            def __getitem__(self, _i):
                return Page()

        rule = {"mode": "printed_text", "evidence_pages": [1], "regex": "(unre\u01dfned Earthen)", "group": 1}
        r = find_printed_collection(ctx_for({"catalog_id": "c", "collection_rule": rule}), Doc())
        self.assertTrue(r["ligature_repaired"])
        self.assertIn("\u01df", r["raw_value"])           # raw printed text preserved
        self.assertNotIn("\u01df", r["value"])


class WrapperAssignment(unittest.TestCase):
    def _run(self, prof, texts):
        def fake(ctx, doc, page, model, pc):
            return [NameRecord("r1", prof["catalog_id"], "x.pdf", 7, catalogue_name=prof.get("catalogue_name"),
                               product_name="P", status="verified")], {}
        with tempfile.TemporaryDirectory() as t:
            doc = pymupdf.open(pdf_with_pages(os.path.join(t, "a.pdf"), texts))
            try:
                recs, _ = _with_collection(fake)(ctx_for(prof), doc, None, None, None)
            finally:
                doc.close()
        return recs[0]

    def test_present_collection_is_separate_from_catalogue(self):
        prof = {"catalog_id": "c", "catalogue_name": "Seron Carving 80x160",
                "collection_rule": {"mode": "printed_text", "evidence_pages": [1],
                                    "regex": "the (Craft Collection) by Seron", "group": 1}}
        rec = self._run(prof, ["Inspired by nature, the Craft Collection by Seron infuses"])
        self.assertEqual(rec.catalogue_name, "Seron Carving 80x160")
        self.assertEqual(rec.collection, "Craft Collection")
        self.assertEqual(rec.collection_source_page, 1)
        self.assertIn("Craft Collection by Seron", rec.collection_raw)
        self.assertNotEqual(rec.collection, rec.catalogue_name)
        self.assertEqual(rec.product_name, "P")            # untouched

    def test_absent_collection_stays_none_and_catalogue_stays(self):
        prof = {"catalog_id": "c", "catalogue_name": "European Catalogue 2025", "collection": "European Catalogue 2025",
                "collection_rule": {"mode": "none", "evidence_pages": []}}
        rec = self._run(prof, ["spec table"])
        self.assertIsNone(rec.collection)
        self.assertIsNone(rec.collection_raw)
        self.assertIsNone(rec.collection_source_page)
        self.assertEqual(rec.catalogue_name, "European Catalogue 2025")

    def test_overlap_with_catalogue_name_is_noted_not_hidden(self):
        prof = {"catalog_id": "c", "catalogue_name": "Seron Universal Collection",
                "collection_rule": {"mode": "printed_text", "evidence_pages": [1],
                                    "regex": "our (Universal Collection)", "group": 1}}
        rec = self._run(prof, ["with our Universal Collection, a name"])
        self.assertEqual(rec.collection, "Universal Collection")
        self.assertIn("collection_note", rec.extra)


class ProfilesStep2(unittest.TestCase):
    def test_all_profiles_have_separate_catalogue_name_and_rule(self):
        for cid in ("seron_carving_80x160", "seron_universal", "morson_earthen", "european_catalogue_2025"):
            p = profile(cid)
            self.assertTrue(p["catalogue_name"], cid)
            self.assertIn("collection_rule", p, cid)
            self.assertIn(p["collection_rule"]["mode"], ("printed_text", "none"))
            self.assertIn("collection", p)                 # legacy key preserved, never renamed or removed
            self.assertIn("DEPRECATED", p["collection_note"])

    def test_resolvers_are_all_wrapped(self):
        self.assertEqual(set(RESOLVERS), {"single_tile", "universal_sizes", "morson_grid", "european_ocr", "layout_title",
                                          "caption_panels", "corner_label", "generic_page"})


@unittest.skipUnless(UPLOADS, "reference PDFs not available")
class RealCataloguesCollection(unittest.TestCase):
    def _real(self, token, cid):
        pdf = real_pdf(token)
        if not pdf:
            self.skipTest(token)
        doc = pymupdf.open(pdf)
        try:
            return find_printed_collection(ctx_for(profile(cid)), doc)
        finally:
            doc.close()

    def test_carving_collection_present(self):
        r = self._real("Carving", "seron_carving_80x160")
        self.assertEqual((r["value"], r["page"]), ("Craft Collection", 3))

    def test_universal_collection_present(self):
        r = self._real("UNIVERSAL", "seron_universal")
        self.assertEqual((r["value"], r["page"]), ("Universal Collection", 2))

    def test_morson_collection_present_with_ligature_damaged_source(self):
        r = self._real("Morson", "morson_earthen")
        self.assertEqual((r["value"], r["page"]), ("Earthen", 3))

    def test_european_collection_absent(self):
        self.assertIsNone(self._real("EUROPEAN", "european_catalogue_2025"))


AFTER = os.path.join(os.path.dirname(__file__), "..", "..", "staging_names", "step2")


@unittest.skipUnless(os.path.isdir(os.path.join(AFTER, "before")) and os.path.isdir(os.path.join(AFTER, "after")),
                     "step2 before/after snapshots not present")
class PreviousBehaviourIntact(unittest.TestCase):
    def test_every_pre_existing_field_identical_before_and_after(self):
        from tests.unified.tools.step2_compare import compare_dirs
        res = compare_dirs(os.path.join(AFTER, "before"), os.path.join(AFTER, "after"))
        self.assertEqual(set(res), {"seron_carving_80x160", "seron_universal", "morson_earthen",
                                    "european_catalogue_2025"})
        for cid, r in res.items():
            self.assertEqual(r["diffs"], [], cid)
            self.assertEqual(r["only_before"] + r["only_after"], [], cid)
            self.assertTrue(r["unchanged_fields_identical"], cid)


if __name__ == "__main__":
    unittest.main()
