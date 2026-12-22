"""Profile matching = file name AND the PDF's own text. A name that merely looks right is not enough; a renamed file whose text
is right still matches; ambiguity selects nothing. Real reference PDFs are used where they exist."""
import glob
import json
import os
import tempfile
import unittest

from app.unified_profile_match import fingerprint, match_profile, normalize_name

try:
    import pymupdf
except ImportError:                     # pragma: no cover
    pymupdf = None

REAL = {os.path.basename(p): p for p in glob.glob("/mnt/user-data/uploads/*/*.pdf")}


def make_pdf(path, texts):
    doc = pymupdf.open()
    for t in texts:
        doc.new_page().insert_text((50, 60), t)
    doc.save(path); doc.close()
    return path


@unittest.skipIf(pymupdf is None, "pymupdf not installed")
class Synthetic(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def test_looks_right_by_name_but_text_is_wrong_is_rejected_with_a_reason(self):
        p = make_pdf(os.path.join(self.d, "SERON_UNIVERSAL_COLLECTION.pdf"), ["Some other brand catalogue", "page two"])
        m = match_profile(p)
        self.assertIsNone(m["profile"])
        self.assertIn("lacks", m["reason"])
        self.assertIn("not assigned", m["reason"])

    def test_renamed_file_with_the_right_text_still_matches(self):
        p = make_pdf(os.path.join(self.d, "final v7 (copy).pdf"), ["T H E  U N I V E R S A L   C O L L E C T I O N", "SERON GRANITO PVT. LTD."])
        m = match_profile(p)
        self.assertEqual(m["profile"]["catalog_id"], "seron_universal")
        self.assertEqual(m["basis"], "text")
        self.assertTrue(any("matched on PDF text alone" in e for e in m["evidence"]))

    def test_name_and_text_together(self):
        p = make_pdf(os.path.join(self.d, "Seron-Universal Collection .pdf"), ["Universal Collection", "Seron"])
        m = match_profile(p)
        self.assertEqual((m["profile"]["catalog_id"], m["basis"]), ("seron_universal", "text+filename"))

    def test_other_brand_never_gets_a_seron_profile(self):
        p = make_pdf(os.path.join(self.d, "Morson Earthen Universal Collection.pdf"), ["Morson Earthen", "Universal Collection"])
        self.assertEqual(match_profile(p)["profile"]["catalog_id"], "morson_earthen")     # brand text decides, not the name's words

    def test_unknown_catalogue_has_a_reason_and_no_profile(self):
        p = make_pdf(os.path.join(self.d, "GALA Collection.pdf"), ["GALA", "Seron granito"])
        m = match_profile(p)
        self.assertIsNone(m["profile"])
        self.assertIn("no profile describes", m["reason"])

    def test_unreadable_or_missing_file_falls_back_to_the_name_and_says_so(self):
        m = match_profile("SERON_UNIVERSAL_COLLECTION.pdf")
        self.assertEqual(m["profile"]["catalog_id"], "seron_universal")
        self.assertEqual(m["basis"], "filename_only")

    def test_two_matching_profiles_select_nothing(self):
        pd = tempfile.mkdtemp()
        for i in (1, 2):
            json.dump({"catalog_id": f"p{i}", "pdf_name_patterns": ["ANYTHING"], "text_signatures": {"all": ["hello"]}},
                      open(os.path.join(pd, f"p{i}.json"), "w"))
        p = make_pdf(os.path.join(self.d, "anything.pdf"), ["hello"])
        m = match_profile(p, pd)
        self.assertIsNone(m["profile"])
        self.assertIn("ambiguous", m["reason"])

    def test_normalisation(self):
        self.assertIn("SERON_UNIVERSAL_COLLECTION_.pdf", normalize_name("D:/x/SERON UNIVERSAL COLLECTION .pdf"))


@unittest.skipIf(pymupdf is None or not REAL, "reference PDFs not available")
class RealReferencePdfs(unittest.TestCase):
    EXPECT = {"SERON_UNIVERSAL_COLLECTION_RED_MARK_TEST.pdf": "seron_universal",
              "Seron_80x160cm_Carving_RED_MARK_TEST.pdf": "seron_carving_80x160",
              "Morson_Earthen_RED_MARK_TEST.pdf": "morson_earthen",
              "EUROPEAN_CATALOGUE_2025_RED_MARK_TEST.pdf": "european_catalogue_2025"}

    def test_each_real_pdf_gets_its_own_profile_with_evidence(self):
        for name, want in self.EXPECT.items():
            if name not in REAL:
                continue
            with self.subTest(pdf=name):
                m = match_profile(REAL[name])
                self.assertEqual((m["profile"] or {}).get("catalog_id"), want, m)
                self.assertTrue(m["evidence"])
        if "EUROPEAN_CATALOGUE_2025_RED_MARK_TEST.pdf" in REAL:
            m = match_profile(REAL["EUROPEAN_CATALOGUE_2025_RED_MARK_TEST.pdf"])
            self.assertEqual(m["basis"], "filename_only")                       # image-only catalogue: said openly

    def test_a_real_pdf_renamed_still_matches_and_a_foreign_name_does_not_steal_it(self):
        src = REAL.get("Seron_80x160cm_Carving_RED_MARK_TEST.pdf")
        if not src:
            self.skipTest("carving reference PDF not available")
        d = tempfile.mkdtemp()
        import shutil
        for new, want in (("Seron 80x160 Carving Final.pdf", "seron_carving_80x160"), ("whatever.pdf", "seron_carving_80x160")):
            shutil.copy(src, os.path.join(d, new))
            self.assertEqual(match_profile(os.path.join(d, new))["profile"]["catalog_id"], want, new)

    def test_fingerprint_describes_structure_without_inventing_anything(self):
        src = REAL.get("SERON_UNIVERSAL_COLLECTION_RED_MARK_TEST.pdf")
        if not src:
            self.skipTest("universal reference PDF not available")
        fp = fingerprint(src)
        self.assertEqual(fp["pages"], 66)
        self.assertGreater(fp["preview_pages"], 10)
        self.assertIn("1200x1800", fp["sizes_printed"])


if __name__ == "__main__":
    unittest.main()
