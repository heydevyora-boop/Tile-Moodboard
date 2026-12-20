"""Build the golden (expected) JSON files ONCE, independently of the extractor.

Provenance
  * seron_carving_80x160, seron_universal, morson_earthen (scene pages):
    expectations are read from the RED OVALS drawn in the *_RED_MARK_TEST.pdf
    files (the text inside each red vector shape = the human-marked truth).
    Tile association for Universal sizes follows the red-marked size label
    that sits directly under each tile (verified on rendered pages 5, 23, 57).
  * morson_earthen (series grid pages) and european_catalogue_2025: written by
    hand from rendered page views (captions / labels read by eye), BEFORE the
    first regression run. The grid pages carry no red marks.

This script does not import the extraction modules. After generation the
golden files are hash-locked (golden.lock.json); the regression runner
refuses to run if a golden file changes, so expectations cannot be edited
to make accuracy look better.

Usage: python tests/names/tools/make_golden.py <pdf_root>
"""
import glob, hashlib, json, os, re, sys
import pymupdf

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(os.path.dirname(HERE), "golden")


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def find(root, pat):
    for dp, _, fs in os.walk(root):
        for fn in sorted(fs):
            if fn.lower().endswith(".pdf") and pat.lower() in fn.lower():
                return os.path.join(dp, fn)
    raise SystemExit(f"PDF not found: {pat}")


def size_norm(t):
    t = (t or "").replace("|", " ")          # spans of '800x' / '1600mm' are joined with '|'
    m = re.search(r"(\d{2,4})\s*[xX]\s*(\d{2,4})", t)
    return f"{int(m.group(1))}x{int(m.group(2))}mm" if m else None


def is_red(dr):
    c = dr.get("color")
    return bool(c) and c[0] > .6 and c[1] < .3 and c[2] < .3


def reds(page):
    out = []
    for dr in page.get_drawings():
        if is_red(dr):
            r = dr["rect"]
            txt = page.get_text("text", clip=r + (-3, -3, 3, 3)).strip().replace("\n", "|")
            out.append((r, txt))
    return out


def write(cid, pdf, pages, expected, prov):
    doc = {"catalog_id": cid, "pdf_name": os.path.basename(pdf), "pdf_sha256": sha(pdf),
           "provenance": prov, "pages_covered": sorted(set(pages)), "expected": expected}
    path = os.path.join(OUT, f"{cid}.golden.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)
    print(cid, len(expected), "expectations ->", path)


def carving(root):
    pdf = find(root, "Seron_80x160cm_Carving"); d = pymupdf.open(pdf); exp = []
    for pg in range(7, 49):
        rs = reds(d[pg - 1])
        name = next(t.split("|")[-1].strip() for r, t in rs if "Matt Carving" in t)
        size = next(size_norm(t) for r, t in rs if re.search(r"\dx", t) and "Carving" not in t)
        exp.append({"page": pg, "record_type": "tile", "tile_index": 0, "product_name": name,
                    "size": size, "finish": "Matt Carving", "status": "verified"})
    write("seron_carving_80x160", pdf, [e["page"] for e in exp], exp,
          "red ovals on product pages 7-48 (name+finish box, size box)")


def universal(root):
    pdf = find(root, "SERON_UNIVERSAL_COLLECTION"); d = pymupdf.open(pdf); exp = []
    pages = []
    for pg in range(5, 66, 2):
        rs = reds(d[pg - 1])
        title = next(t.strip() for r, t in rs if re.fullmatch(r"[A-Z .]+", t.strip()))
        labels = sorted([(r.x0, size_norm(t)) for r, t in rs if r.y0 < 520 and r.y0 > 480 and size_norm(t)])
        for i, (_, sz) in enumerate(labels):
            exp.append({"page": pg, "record_type": "tile", "tile_index": i, "product_name": title,
                        "size": sz, "status": "verified"})
        pages.append(pg)
        prev = reds(d[pg - 2])
        pv = next((re.sub(r"^of ", "", t).strip() for r, t in prev if t.lower().startswith("of ")), None)
        exp.append({"page": pg - 1, "record_type": "scene_reference", "tile_index": 0,
                    "product_name": pv, "status": "verified"})
        pages.append(pg - 1)
    write("seron_universal", pdf, pages, exp,
          "red ovals: product title, size label under each tile (left->right = tile_index), 'Preview of' caption")


GRID = {  # page -> (series, [ (band tiles, expectation) ... ]) written by hand from page views
    10: ("Bali Stone", [("block", 12, None)]),
    15: ("Artic", [("cols", 3, ["Artic Bianco", "Artic Ice", "Artic Crema", "Artic Gris"])]),
    20: ("Calcite", [("block", 6, None), ("single", 2, ["Calcite Grey", "Calcite Nero"])]),
    25: ("Duo Back", [("cols", 3, ["Duo Back Desert", "Duo Back Cramel", "Duo Back Cotto", "Duo Back Nero"])]),
    30: ("Elios", [("block", 6, "Elios Moca"), ("single", 3, ["Elios White", "Elios Brown", "Elios Nero"])]),
    35: ("Grace Stone", [("block", 6, None), ("single", 3, ["Grace Stone Bianco", "Grace Stone Ivory", "Grace Stone Grey"])]),
    40: ("Kronos", [("block", 6, "Kronos Gray"), ("single", 4, ["Kronos Ivory", "Kronos Send", "Kronos Taupe", "Kronos Nero"])]),
    45: ("Maison", [("cols", 4, ["Maison Beige", "Maison Send", "Maison White", "Maison Grey"])]),
    50: ("Nordica Stone", [("block", 6, "Nordica Stone Moca"), ("single", 3, ["Nordica Stone Cream", "Nordica Stone Steel", "Nordica Stone Nero"])]),
    55: ("Portland Stone", [("block", 6, "Portland Stone Taupe"), ("single", 3, ["Portland Stone Crema", "Portland Stone Moca", "Portland Stone Nero"])]),
    60: ("Stoneland", [("block", 6, "Stoneland Grey"), ("single", 3, ["Stoneland Crema", "Stoneland Moca", "Stoneland Gris"])]),
}
# Pages whose block caption is NOT backed by a matching 'Faces' count -> must stay unassigned.
AMBIGUOUS_NOTE = {10: "12 tiles, one caption, 'Comes with 15 Faces'", 20: "6-tile block, '3 Faces'", 35: "6-tile block, '3 Faces'"}


def morson(root):
    pdf = find(root, "Morson_Earthen"); d = pymupdf.open(pdf); exp = []; pages = []
    scene_flags = {9: ["shown_tile_other_series"], 13: ["possible_spelling_variant"], 14: ["possible_spelling_variant"],
                   39: ["suspected_typo"], 43: ["suspected_typo"], 33: ["shown_tile_other_series"]}
    for pg in range(1, len(d) + 1):
        rs = reds(d[pg - 1])
        if not rs:
            continue
        name = None
        for r, t in rs:
            m = re.search(r"-\s*(.+?)\s*\|", t + "|")
            if "-" in t and m and "Face" not in m.group(1):
                name = m.group(1).strip()
        e = {"page": pg, "record_type": "scene_reference", "tile_index": 0, "product_name": name,
             "size": "600x1200mm"}
        if pg in scene_flags:
            e["flags_contain"] = scene_flags[pg]
        exp.append(e); pages.append(pg)
    for pg, (series, bands) in GRID.items():
        idx = 0
        for kind, n, names in bands:
            if kind == "cols":                     # n rows per column, len(names) columns, row-major order
                for r in range(n):
                    for c, nm in enumerate(names):
                        exp.append({"page": pg, "record_type": "tile", "tile_index": idx, "series_name": series,
                                    "product_name": nm, "status_in": ["structural"], "size": "600x1200mm"}); idx += 1
            elif kind == "block":
                for i in range(n):
                    e = {"page": pg, "record_type": "tile", "tile_index": idx, "series_name": series,
                         "size": "600x1200mm"}
                    if names is None:
                        e.update(product_name=None, status_in=["needs_review"],
                                 note="no reliable evidence: " + AMBIGUOUS_NOTE[pg])
                    else:
                        e.update(product_name=names, status_in=["structural"])
                    exp.append(e); idx += 1
            else:
                for nm in names:
                    exp.append({"page": pg, "record_type": "tile", "tile_index": idx, "series_name": series,
                                "product_name": nm, "status_in": ["verified"], "size": "600x1200mm"}); idx += 1
        pages.append(pg)
    write("morson_earthen", pdf, pages, exp,
          "scene pages: red ovals; series grid pages: written by hand from rendered views (pages 10,15,20,35,40,45 eyeballed; 25,30,50,55,60 same template, layout-checked)")


EURO = {  # page -> (series, size, thickness, finish, [labels in reading order])
    8: ("OITA HASHI", "125x250mm", "10mm", "MATT", ["OITA HASHI PLUM", "OITA HASHI OLIVE", "OITA HASHI SKY"]),
    13: ("NERVIA", "50x500mm", "8mm", "MATT", ["NERVIA ALMOND", "NERVIA NAVY", "NERVIA BERRY", "NERVIA OLIVE"]),
    30: ("MAXIMALISTA", "50x400mm", "8.5mm", "MATT", ["ELEGANT WHITE", "CALACATTA VIOLA", "RIVER JADE", "SODALITE BLUE", "GREEN DENIS"]),
    44: ("SPIKE BARS", "150x259mm", "8.5mm", "MATT", [None, "FERN", "PEACOCK", "TACL MATT", "EARTH MATT", "ROYAL GREEN"]),
    80: ("BALI", "150x150mm", "8.5mm", "MATT / GLOSSY", ["BALI NATURAL GLOSSY", "BALI NATURAL MATT"]),
}


def european(root):
    pdf = find(root, "EUROPEAN_CATALOGUE_2025"); exp = []
    for pg, (series, size, th, fin, labels) in EURO.items():
        for i, lab in enumerate(labels):
            e = {"page": pg, "record_type": "tile", "tile_index": i, "series_name": series, "size": size,
                 "thickness": th, "finish": fin, "product_name": lab}
            if lab is None:
                e["status_in"] = ["missing_name", "needs_review"]
                e["note"] = "swatch carries only the letter tags 'A' and 'B' (no product name printed)"
            else:
                e["colour_variant"] = lab[len(series) + 1:] if lab.upper().startswith(series + " ") else lab
            exp.append(e)
    write("european_catalogue_2025", pdf, list(EURO), exp,
          "labels/spec cells read by eye from rendered pages 8, 13, 30, 44, 80. Page 44 size is printed '150 X 259' (golden keeps what is printed).")


if __name__ == "__main__":
    root = sys.argv[1]
    os.makedirs(OUT, exist_ok=True)
    carving(root); universal(root); morson(root); european(root)
    lock = {os.path.basename(p): sha(p) for p in sorted(glob.glob(os.path.join(OUT, "*.golden.json")))}
    with open(os.path.join(OUT, "golden.lock.json"), "w") as f:
        json.dump(lock, f, indent=1)
    print("locked", lock)
