# Catalog Extractor — Technical Handover

Status: **inspection document only.** Nothing in this folder's code was
changed to produce it. Every claim below was checked against the source
on branch `claude/seed-feminine-404-fix-aq50lk` (HEAD `20b2580`) and
`origin/main` (`e873fcb`). Items marked **UNVERIFIED** need data that is
not in this repository (the catalog PDFs, the `output/` folder, the Google
Sheet, live Gemini/Drive access) and must be checked on the machine that
holds them.

---

## 1. Repository state

| Item | Finding |
|---|---|
| Working tree | Clean (`git status --short` empty) |
| Current branch | `claude/seed-feminine-404-fix-aq50lk` |
| Branch vs `origin/main` | **Behind.** `origin/main` has 11 commits touching `catalog_processor/`; this branch has 4. The branch is missing the most recent `main` history. |
| `CLAUDE.md` | Did not exist. Created at `catalog_processor/CLAUDE.md` alongside this file. |
| Local data | No `catalog_processor/data/`, no `catalog_processor/output/`. The source PDFs and extracted images are **not** in the repo or this sandbox. |
| Committed binaries | `catalog_processor/catalog_agent.db` (SQLite) is tracked, and commit `840da37` grew it from 151 KB to 970 KB. `onery_run.log` is also tracked. Neither belongs in Git. |

**Recommended development branch:** create `feature/product-name-extraction`
from `origin/main` (not from the current branch). Do not develop on
`claude/seed-feminine-404-fix-aq50lk`, which is behind `main`.

---

## 2. Two pipelines — know which one you are changing

This is the most important structural fact in the folder.

| Pipeline | Entry | Role |
|---|---|---|
| **Batch extractor** | `app/catalog_pipeline.py::process_catalog()` (6,054 lines) | PDF → images → Gemini → Drive upload → Google Sheet `MASTER` row → CASA `master-sync`. Driven by `app/run_catalog.py` (one PDF, interactive) and `app/run_all_catalogs.py` (batch over `data/`). |
| **HTTP service** | `main_step6_complete.py` (5,709 lines) | FastAPI app served by Uvicorn in `Dockerfile` (`main_step6_complete:app`, port 8000) and by Vercel via `api/index.py`. Hosts `/health` and `/internal/visualizations`. |

`main_step6_complete.py` also contains an **older, separate extraction
path** (`extract_images_from_pdf`, line 3742) with span-level text
helpers (`get_page_text_spans`, `text_near_image`, lines 1622–1660) that
the batch extractor does **not** use. `process_catalog` never imports
`main_step6_complete`. Which of the two produced the 300 catalogs is
**UNVERIFIED** — check the Sheet's `Processing ID` / `gemini_status` values
and the output folder layout before assuming either.

---

## 3. Batch extraction pipeline (what actually runs per catalog)

`process_catalog()` in `app/catalog_pipeline.py` (defined at line 5165), in
call order. The `l.N` figures below are offsets from line 5165, not absolute
file line numbers:

1. `ensure_drive_catalog_structure` (l.142) — Drive folders for the catalog.
2. `extract_page_texts(pdf)` (l.183) — `page.get_text("text", sort=True)`
   for every page. **Plain text only; no coordinates are kept.**
3. `extract_pdf_images(pdf, output_dir)` (l.195) — `app/image_extractor.py`.
   Writes one file per embedded image xref; applies `should_skip_page`
   (see §5).
4. Per page: `process_page_group(page_number, page_images, page_text, …)`
   (l.501 of the call loop; defined at `catalog_pipeline.py:4429`).
   - `analyze_product_page(image_records, page_text)` in
     `app/gemini_service.py:1561` sends **image bytes + the raw page text
     truncated to 12,000 characters** and asks for JSON with
     `product_name`, `brand`, `product_code`, `dimensions`, `is_product_image`,
     and duplicate groupings. Temperature 0.
   - `process_primary_product` (`catalog_pipeline.py:2916`) builds the
     product record, runs identity checks, crops, dedupes, uploads.
   - Registries: `product_master_registry.json`, `source_image_registry.json`,
     `tile_fingerprint_registry_v2.json`, under `OUTPUT_ROOT`.
5. `build_locked_scene` / `save_locked_scene` (l.560, l.567) — scene
   artefacts.
6. `_upload_catalog_source_manifest` (l.670) — source manifest to Drive.
7. `save_report` (l.708) — local report.
8. Sheet rows: `_append_sheet_record` (`catalog_pipeline.py:1962`) writes
   the `MASTER` tab (headers in `app/google_services.py`). A `None`
   `product_name` is written as an empty cell.
9. CASA sync: `app/backend_sync.py` posts each tile to
   `BACKEND_SYNC_URL` (`…/api/v1/catalog-extractor/master-sync`) with
   `INTERNAL_SYNC_API_KEY`. It is **best-effort**: a failure prints a
   warning and is never retried (documented in the file's own docstring).

---

## 4. File responsibilities (Python, `catalog_processor/`)

| File | Responsibility |
|---|---|
| `app/catalog_pipeline.py` | The batch orchestrator. Identity keys, registries, Drive/Sheet writers, `process_page_group`, `process_primary_product`, `is_specific_product_name`. |
| `app/image_extractor.py` | `extract_pdf_images` (embedded-image extraction by xref, dedup by xref) and `should_skip_page` (page-skip rules). |
| `app/gemini_service.py` | Gemini client, `analyze_product_page` (page-level prompt), `analyze_product_image`, `RESPONSE_SCHEMA` (`product_name` nullable). |
| `app/gemini_schema.py` | Pydantic model; `product_name: Optional[str]`. |
| `app/gemini_validation.py`, `app/gemini_classifier.py` | Gemini output validation / classification (role inferred from file name; **not read in this inspection**). |
| `app/tile_region_extractor.py` (2,088 l.) | OpenCV-based tile-region and quad detection, bbox crops (`_bbox_crop`). Spatial logic **exists here**; whether it links text to images is UNVERIFIED. |
| `app/product_deduplicator.py`, `app/product_filter.py`, `app/product_master.py`, `app/product_attributes.py` | Dedup and product-master logic (role inferred from file names; **not read in this inspection**). |
| `app/image_processor.py`, `app/image_filter.py`, `app/image_validator.py`, `app/image_classifier.py` | Image quality and classification helpers (role inferred from file names; **not read in this inspection**). |
| `app/backend_sync.py` | Best-effort push of each tile to CASA's `master-sync`. |
| `app/google_services.py` | Google client construction and the `MASTER` / other sheet headers. |
| `app/drive_sheets.py`, `app/drive_folders.py`, `app/google_retry.py` | Drive/Sheets helpers and retry. |
| `app/google_master_loader.py`, `app/google_master_persistence.py` | Read/write the `MASTER` tab. |
| `app/catalog_registry.py`, `app/database.py`, `app/output_paths.py` | Registry and output-path helpers. `database.py` documents that `main_step6_complete.py` runs at import time. |
| `app/run_catalog.py` | Interactive single-PDF entry. |
| `app/run_all_catalogs.py` (850 l.) | Batch entry over `DEFAULT_SOURCE_ROOT = PROJECT_ROOT/"data"`. |
| `app/pdf_scanner.py` | `find_all_pdfs` (recursive `rglob`, sorted). |
| `extract_page.py` | Debug tool: renders one PDF page to PNG at 2× into `output/<pdf>/page_N.png`. Read-only w.r.t. catalog data. |
| `main_step6_complete.py` | FastAPI service + legacy extraction path (§2). |
| `api/index.py` | Vercel ASGI wrapper around `main_step6_complete.app`. |
| `diagnostics/make_proof_sheets.py`, `diagnostics/stage_harness.py` | Diagnostic harnesses. |
| `diagnose_sheet_write.py` | Sheet-write diagnostic. |

---

## 5. Page and image rules that affect product names

- `should_skip_page` (`app/image_extractor.py:52`) skips a page **entirely**
  (no images extracted) when:
  1. it is page 1 (always);
  2. its text contains any keyword in `SKIP_PAGE_KEYWORDS`;
  3. it has no image at least `LARGE_IMAGE_MIN_SIDE` (= 250 px) on both
     sides **and** its word count is ≥ `TEXT_HEAVY_WORD_THRESHOLD` (= 80).
  `SKIP_PAGE_KEYWORDS` is the tuple defined at `image_extractor.py:24`.
  If a product's name lives only on a skipped page, that name can never
  reach Gemini. **UNVERIFIED** how often this happens.
- Images are deduplicated by **xref** only. Same-tile photographs on two
  pages are separate records (`occurrences` lists them).
- `is_specific_product_name` (`catalog_pipeline.py:499`) rejects names in
  `GENERIC_PRODUCT_NAMES` and names ending in `collection`, `series`,
  `range`, `surface`, `sample`. Generic names do not cause rejection; they
  are just not used as the sole identity key.

---

## 6. Data flow for one image record

```
PDF page ──get_text(sort=True)──► page_text (plain, truncated to 12,000 chars)
   │
   └─get_images()/extract_image(xref)──► image record
          {path, page, pages[], xref, image_index, width, height,
           extension, occurrences[{page, image_index}]}
          (NO bounding box, NO rect, NO text association)
                 │
                 ▼
   analyze_product_page(images, page_text)   ← Gemini sees images + page text
                 │  returns product_name (nullable) per image group
                 ▼
   process_primary_product → identity (code / brand+name+dims) → crop → upload
                 ▼
   MASTER sheet row (Product Name column) + CASA master-sync
```

**The gap:** the image record has no position on the page, and the page
text has no position either. Gemini is asked to match names to images
from pixels plus unordered text, so the name for image N is a guess. This
is the most likely mechanism behind "wrong or generic names" and "names
missing" (see §8).

---

## 7. Git history (catalog_processor, most recent first, `origin/main`)

Recent commits that touched this folder: `840da37 changes` (committed
`catalog_agent.db` and `erp/.env.example`, not extractor logic),
`61fd2fc` / `2a76bc5` (Drive retry), `d13298e` / `7f283a1` (carried-along
picture routing), `d50f37d` / `6779c60` (reference room sent directly),
`e29086e` (physical samples, duplication, approval removal), `ad87218`
(library, #113), `a1e188e` (British scheme), `c8876bf` (Roman Touch),
`5fdb7c9` (highlight is the client's choice). Most of these concern the
**visualization/library** side, not the batch extractor. Run
`git log --oneline origin/main -- catalog_processor` for the current list.

---

## 8. Known limitations and suspected bugs

**Confirmed from source**

1. **No coordinates for text or images in the batch path.** `extract_page_texts`
   keeps plain text; `extract_pdf_images` keeps no rect. Name-to-image
   association is therefore impossible to do deterministically.
2. **Page text is truncated to 12,000 characters** before it goes to
   Gemini (`gemini_service.py:1619`). Long catalogs lose later names.
3. **Reading-order text mixes tiles.** `sort=True` orders by position, not
   by tile, so adjacent captions interleave.
4. **No OCR anywhere.** A grep for `pytesseract`, `tesseract`, `easyocr`,
   `paddle` in the folder finds nothing. Names printed as raster images
   produce no text at all.
5. **Name is nullable by design** (`product_name: Optional[str]`, "Do not
   invent names"), so a null is the expected output when the text is absent.
6. **Whole pages can be dropped** by `should_skip_page` before any image is
   extracted (§5).
7. **CASA sync is fire-and-forget** (`backend_sync.py`): a failed push is
   logged and not retried.
8. **Two pipelines** (§2) with overlapping responsibilities; the legacy
   span helpers are not used by the batch path.
9. **Committed artefacts:** `catalog_agent.db` and `onery_run.log` are in Git.
10. **Environment variable naming is inconsistent**: `.env.example` lists
    both `GOOGLE_SHEET_ID` and `GOOGLE_SPREADSHEET_ID`. Which the code reads
    is **UNVERIFIED**.

**UNVERIFIED (needs the local data)**

- The true share of catalogs whose names are rasterised (no text layer).
- How many pages `should_skip_page` drops in practice.
- The 1,700–2,000 image / ~300 catalog counts. These are from the user and
  must be recounted from the Sheet and the `output/` folder.
- Whether `main_step6_complete.extract_images_from_pdf` is still invoked by
  any route in production.

---

## 9. Test commands

There is **no unified test runner and no pytest configuration** in the folder
(no `pytest.ini`, `setup.cfg`, `pyproject.toml` or `tox.ini`). `pytest` is
not listed in `api/requirements.txt`. Tests are individual scripts:

- 54 `app/test_*.py` files plus root-level `test_*.py`.
- 21 use `unittest`/`assert`; 9 reference a live Gemini or Drive client and
  need credentials.
- Run one with: `python -m app.test_<name>` from `catalog_processor/`
  (module form, so `app` resolves). Each must be run and checked
  individually; a suite-wide pass is **not** established.
- Image-level Gemini check: `python -m app.product_identification_test "path/to/image.jpg"`
  (needs `GEMINI_API_KEY`).

Dependencies: `api/requirements.txt` pins `google-genai==2.18.0` and
`pymupdf==1.28.2`, plus `opencv-python-headless` and `numpy`.

---

## 10. Proposed product-name extraction architecture

Goal: produce `product_name` per extracted image, with a confidence score
and a review flag, without changing image extraction or existing rows.

```
Stage A  audit (read-only, no Gemini)          app/product_name_audit.py   [new]
   per PDF page: chars of text, images with rects (page.get_image_info),
   pages skipped by should_skip_page, text spans with bboxes
   -> JSON report under scratchpad / output/_audit/ (never Sheet/Drive)

Stage B  layout association                    app/product_name_layout.py  [new]
   for each image rect, collect text spans (get_text("dict")) within a
   distance window; rank above/below/beside; drop generic names via
   is_specific_product_name; score = proximity x specificity
   (reuse the span approach of main_step6 by IMPORT or COPY, do not edit
   the legacy file)

Stage C  fallback for rasterised labels        decision needed (see §11)
   (a) crop the label region and ask Gemini for the label text only, or
   (b) add an OCR library (tesseract needs a system install)

Stage D  backfill, sidecar not overwrite       app/product_name_backfill.py [new]
   writes output/_product_names/<catalog>.json keyed by
   processing_id + image_index (+ product_id), with name, source
   (layout|gemini|ocr), confidence, needs_review.
   Idempotent: re-running with the same inputs writes the same file.

Stage E  Sheet update (gated)                  requires explicit approval
   fills ONLY empty "Product Name" cells, adds/uses a confidence column;
   never overwrites a non-empty value.

Stage F  regression                            tests/names/*
   golden files per brand/catalog: manually verified
   {page, image_index, expected_name}; runner compares expected vs
   extracted and reports missing / incorrect / duplicate names and
   image-to-name mismatches as markdown.
```

Design rules for implementation:

- Do not change `extract_pdf_images` output fields or file names. Read
  rects separately.
- Do not re-extract images. Stage A/B/D only need the PDF re-opened
  read-only, which is cheap.
- No new Gemini calls for backfill until the audit shows how many images
  actually need them.

---

## 11. Safe implementation plan (for approval, in order)

1. **Create the branch** `feature/product-name-extraction` from `origin/main`.
2. **Stage A audit** on 3–5 representative catalogs from different brands
   (local run, output to a scratchpad folder). Produces the numbers that
   decide Stages B and C. *Approval: none needed, read-only.*
3. **Decide Stage C**: Gemini label-crop (no new dependency, costs API
   calls) vs OCR (new system dependency). *Approval required.*
4. **Build Stage B and D** against the audited catalogs, with golden files
   written by a human, not by the model.
5. **Run the regression runner** after every change; keep failures visible.
6. **Backfill the sidecar** for the existing ~300 catalogs, in batches,
   with a per-batch summary. *Approval required: Gemini spend and disk.*
7. **Sheet update (Stage E)** only after the sidecar has been reviewed.
   *Approval required.*
8. **Never**: delete extracted images, delete Sheet rows, change
   `processing_id` or `product_id`, overwrite a non-empty name, or merge /
   deploy without explicit approval.

---

## 12. Information needed from the user to continue

1. The local path(s) of the catalog PDFs and the `output/` folder.
2. The Google Sheet ID / tab used for `MASTER` (the value of
   `GOOGLE_SHEET_ID` or `GOOGLE_SPREADSHEET_ID`, **not** the key).
3. Which pipeline produced the existing rows: `process_catalog` (batch) or
   the legacy `extract_images_from_pdf` path.
4. Whether rasterised product-name labels are common in these catalogs
   (decides Stage C).
5. Explicit approval before any Gemini backfill spend, Sheet write, or
   merge.

---

## 13. Security note

The repository's `erp/.env.example` on `origin/main` contains what looks
like a live database connection string with a password, committed in
`840da37`. It is outside `catalog_processor/`, but it is in the same
public repository. Rotate that credential and remove it from the file.
Do not reproduce any credential value in logs, reports, or this document.
