# LOCKED REFERENCE: "REF4" (4 red-marked catalogues)

Trigger: when the user says **REF4**, work from this file first. Do not ask for the catalogues
or the rules again. The user supplied these 4 PDFs as the reference for reading text and for
extracting product names and tile images. Red ovals in the PDFs mark the ground-truth name/size text.

## The 4 reference PDFs (originals, never modify)
| Key | File | Pages | sha256 (first 16) | Profile | Resolver |
|---|---|---|---|---|---|
| carving | Seron_80x160cm_Carving_RED_MARK_TEST.pdf | 50 | 928ee82e205b50de | config/name_profiles/seron_carving_80x160.json | single_tile |
| universal | SERON_UNIVERSAL_COLLECTION_RED_MARK_TEST.pdf | 66 | 5576461d6e38ff0a | config/name_profiles/seron_universal.json | universal_sizes |
| morson | Morson_Earthen_RED_MARK_TEST.pdf | 62 | 9cccefbfbc948344 | config/name_profiles/morson_earthen.json | morson_grid |
| european | EUROPEAN_CATALOGUE_2025_RED_MARK_TEST.pdf | 273 | f8d098a83410b07f | config/name_profiles/european_catalogue_2025.json | european_ocr |

Uploaded copies live under `/mnt/user-data/uploads/<uuid>/` (this container only; re-upload if gone).
Golden files: `tests/names/golden/*.golden.json` (hash-locked, `golden.lock.json`). Never edit to raise accuracy.
Initial test pages: `tests/names/catalogs.json`.

## Layout facts (audited)
- Carving: name under tile (14pt, e.g. "Craft Dior Grey"); product pages 7-48; page 3 contact sheet has short design labels (DIOR) that are NOT product names.
- Universal: name at top (20pt), up to 3 tiles = 3 sizes (1200x1800, 800x1600, 600x1200), size label under each; same name, one record per size; even pages are "Preview of X" scenes; finish from dot table.
- Morson: text layer; captions under tiles/columns/blocks; "Shown Tile" scene pages; one caption for many tiles is assigned only with evidence ("Faces" count == tiles), otherwise needs_review with candidate only; keep printed spellings (Artic/Arctic, Send), flag typos; fi/fl ligature glitches repaired in a separate field, raw text kept.
- European: NO text layer (vector outlines). OCR (tesseract) primary; Gemini only as fallback when OCR low confidence/ambiguous; spec table (series, size, thickness, finish) + thumbnail colour labels (FERN, PEACOCK); series / colour / size in separate fields; first test limited to 5 pages.

## Grafite Ceramics — the owner marked the two compulsory fields (23 Dec 2026)

The owner sent three of their own catalogues with the product name and the tile size circled in red, and asked that
these two fields be read on every catalogue, whichever method reads the page:

| Catalogue (PDF) | Pages | Text layer |
|---|---|---|
| `Nordic Series - Grafite Ceramics` | 13 | yes |
| `1200X1800MM PREMIUM SURFACES G 1` | 64 | no (scanned) |
| `1200X1800MM REGULAR SURFACES G 1` | 98 | no (scanned) |

All three share one layout. The right-hand panel of each product page carries, as fractions of the page:

| Field | Where it is printed | Measured on Nordic p6 |
|---|---|---|
| **Product name** (circled) | top-right corner, one or two lines | `Nordic` / `Beige` at x 0.954-0.981, y 0.071-0.104 |
| **Tile size** (circled) | bottom edge, left of the panel | `1200x1800mm` at x 0.746-0.814, y 0.891-0.907 |
| Finish | bottom edge, right of the panel | `Frost` at x 0.959-0.981, y 0.891-0.907 (`PGVT` on the Regular Surfaces pages) |
| Series | under the finish | `Nordic Series` at x 0.926-0.981, y 0.956-0.972 |
| (ignore) | `LIVE PHOTO` / `Tap Here` badge, brand logo | furniture, never a name |

This is `config/name_profiles/grafite_ceramics.json`, resolver `corner_label` (`app/product_name_corner_label.py`).
The regions live in the profile, not in code, so the same layout can be reused for other brands that print this way.

Read with the PDF's own text layer when there is one, otherwise OCR with the Gemini label fallback. Measured on
pages 6-9 of each file, OCR only (no Gemini key in the test environment), on the RED-MARKED copies the owner sent --
the red ovals sit on top of the printed name, which is why the Premium Surfaces readings below are weak; the real
catalogue files carry no such marks:

| Catalogue | Name read | Size read |
|---|---|---|
| Nordic Series | 4 of 4 (`Nordic Beige`, `Nordic Bianco`, `Nordic Brown`, `Nordic Grey`), verified from the text layer | 4 of 4 |
| Regular Surfaces | 3 of 4 (`Antique Marble`, `Borghini White`, `Calacatta`) | 4 of 4 |
| Premium Surfaces | 1 of 4 (`Platinum Brow`) | 4 of 4 |


## What the references taught the reader, for EVERY other catalogue

The owner's rule: "कोई भी XYZ कैटलॉग" -- whatever catalogue they run, the product name and the tile size must be
found. A profile per brand cannot keep that promise, so what the marked catalogues showed us is written into a
reader that needs no profile at all: `app/product_name_generic_page.py`, resolver `generic_page`, used for any
catalogue `unified_profile_match` cannot place (`app/unified_usb_hook.generic_profile`).

What it carries over from the references:

* a product name is a SHORT label (up to about five words), printed either in a corner of the panel that holds the
  tile or as a caption directly under or over the swatch, often on two lines (`Nordic` over `Beige`);
* a tile size is `WxH` with a unit, printed along the bottom edge; centimetres are the same tile in millimetres;
* the brand, the series line (`Nordic Series`, `Brillo Collection`), the finish, the thickness, a page number, a
  web address, a phone number and the `LIVE PHOTO` / `Tap Here` badges are NEVER the product name;
* the line that carries the size is the spec strip, so the finish printed beside it is not a name either;
* one page usually shows one tile in several cuts, so a page with exactly one label shares it with its swatches.

How it reads: the PDF's own text layer when there is one; otherwise the page image, through the Gemini page reader
(`PAGE_PROMPT` in `app/product_name_gemini_fallback.py`), which is told the list above and told to answer null for
anything it cannot read. Two renderings of the page are read, as label crops are.

Nothing it produces is ever `verified`: no profile confirms the catalogue's layout, so every record carries
`needs_review` and the flag `read_without_profile`, and a shared name also carries `name_shared_from_page`.
`UNIFIED_GENERIC_READER=false` switches it off and restores the old "unsupported catalogue" behaviour.

Measured with no profile at all on the owner's Nordic Series file: `Nordic Beige`, `Nordic Bianco`, `Nordic Brown`
read from the text layer, size `1200x1800mm` on every row. The two scanned files need the page reader, which this
environment has no key for.


## The same rules on the extractor's reading

The owner: "same goes for extractor method na jo sheet mai mention h". A row the sheet shows with Method
`extractor` is a name the IMAGE EXTRACTOR read off the picture it had just cropped, not one the engine read. It now
passes exactly the rules above, which live in one module, `app/product_name_rules.py`, imported by the generic
reader and by `unified_extractor_names.usable_name` alike -- not two copies that can drift apart.

Refused there, from the owner's own runs: `UNKNOWN`, `None`, `touch.Shape` and `seron_v5` (file-name tokens),
`Brillo Collection` / `Universal Collection` / `Nordic Series` (the collection and series lines), `Seron Granito
Pvt Ltd`, `LIVE PHOTO`, `Tap Here`, bare `Frost` / `Matt` / `PGVT`, `9mm`, `600x1200mm`, the brand's web address, a
phone number, `Page 12`, bare digits, and a sentence of marketing copy.

Kept: `Laurent Gold`, `Volakas Grigio`, `Fabric Oak`, `Nordic Beige`, `Calacatta Bianco`, `Rock Olive`, `PIANO
BLACK`, `St. Laurent`, `Shape touch Pro`, and a finish word inside a longer name (`Satin Beige`, `Frost Grey`).

A refused reading does NOT lose the row: it is published with the Product Name column empty and the flag
`product_name_not_printed`, which is the owner's standing rule.


## Standing rules (from the user)
- Work only on branch `data/moodboard-data`. Push nothing anywhere else. Do not commit or push without explicit permission.
- Never modify: app/image_extractor.py, catalog_pipeline.py, gemini_service.py, backend_sync.py, google_*.py, main_step6_complete.py.
- No Google Sheets / Drive / ERP / production DB. Test output only in git-excluded `staging_names/`.
- Never assign a name where image-to-name association is uncertain; do not silently guess or correct spellings.
- Report verified vs unresolved honestly; golden matches are in-sample, not proof of generalisation.
- Test scope: small page samples per catalogue; do not process full catalogues until approved.
- Excel review workbook with real tile images is the standard review deliverable.

## How to run
`python -m tests.names.run_names_regression` (round-capped at 3 corrections); modules `app/product_name_*.py`.
