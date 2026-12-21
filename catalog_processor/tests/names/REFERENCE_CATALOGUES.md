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
