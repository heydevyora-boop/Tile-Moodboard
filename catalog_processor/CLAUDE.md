# CLAUDE.md — Catalog Extractor (permanent instructions)

These rules apply to every Claude Code session that works in `catalog_processor/`.
Read `EXTRACTOR_HANDOVER.md` in this folder before changing anything.

## Scope and architecture

- The batch extractor is `app/catalog_pipeline.py::process_catalog()`. It is
  the pipeline that writes Google Sheet rows and calls CASA `master-sync`.
- `main_step6_complete.py` is the FastAPI service (Docker/Vercel). It contains
  a separate, legacy extraction path. Do **not** change it unless the task
  names it. New extraction logic goes in new modules under `app/`.
- Extend the existing extractor. Do not rebuild it, and do not create a second
  spreadsheet or Drive pipeline.

## Preservation rules (non-negotiable)

- Do not break image extraction. `extract_pdf_images` output fields, file names
  and `xref` dedup behaviour stay as they are.
- Do not delete extracted images, Google Sheet rows, Drive files, or registry
  entries (`product_master_registry.json`, `source_image_registry.json`,
  `tile_fingerprint_registry_v2.json`, `catalog_agent.db`).
- Preserve existing IDs: `processing_id`, `product_id`, `image_index`, Drive file
  IDs and image URLs.
- Do not overwrite a non-empty metadata value. Metadata updates must be
  idempotent: the same inputs produce the same output.
- Do not change ERP data structures without explicit approval.

## Cost, side effects and approvals

- Do not re-run image extraction unless the task explicitly requires it.
- Ask before: any Gemini batch/backfill run, any Google Sheet write, any Drive
  upload or delete, any change to CASA or ERP data, any merge, any deploy.
- Read-only work (audits, reports, reading PDFs) does not need approval.

## Secrets

- Never print, log, commit or paste the value of any key or credential
  (`GEMINI_API_KEY`, `INTERNAL_SYNC_API_KEY`, service-account JSON, DB URLs with
  passwords). Refer to variables by name only.
- Do not commit `.env`, `catalog_agent.db`, `output/`, `data/`, or log files.

## Git

- Work on a dedicated branch created from `origin/main`
  (e.g. `feature/product-name-extraction`). Do not develop on
  `claude/seed-feminine-404-fix-aq50lk`, which is behind `main`.
- Do not force-push. Do not merge to `main` or deploy without explicit approval.
- Keep commits focused. Do not include unrelated formatting or refactors.

## Testing

- There is no unified runner. Run specific tests with
  `python -m app.test_<name>` from `catalog_processor/`.
- Report which tests ran, which passed, and which were skipped because they
  need live Gemini or Drive credentials. Do not report a suite as passing unless
  every file in it was run.
- For product-name work, the regression runner compares golden files (human-verified
  expected names) against extracted names and reports missing, incorrect and
  duplicate names, plus image-to-name mismatches.

## Working method

- Inspect and verify against the source before acting. Do not assume column
  names, IDs or relationships.
- When a value cannot be verified from the repository (PDF content, Sheet state,
  counts), say so explicitly and name the check the user must run.
