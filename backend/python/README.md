# Python scripts

Scripts in this folder are invoked by the Node backend via
`src/utils/pythonRunner.ts` (spawned as child processes — the backend
never re-implements this logic in JS).

- `extract.py` — Part 1, Catalog Extractor. Reads a tile catalog PDF,
  extracts candidate tile images with PyMuPDF, and heuristically tags each
  one (size, finish, type, room, color, product code) from the
  surrounding page text. Saves images locally by default; uploads to
  Google Drive + appends rows to a Google Sheet instead if
  `GOOGLE_SERVICE_ACCOUNT_KEY_PATH` is configured. Run it standalone for
  testing:
  ```bash
  python3 extract.py --pdf /path/to/catalog.pdf --brand "Somany" --output-dir ./extracted
  ```
  Prints `PROGRESS: ...` lines as it works and exactly one
  `RESULT_JSON: {...}` line at the end — that's the line the Node backend
  parses; everything else on stdout is for human reading.

Setup on the machine running the backend:

```bash
cd python
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Catalogue product text (Unified Metadata Engine only)

`extract.py` no longer guesses catalogue text from the PDF. Tile `name`, `size`, `finish`, `colorTone` and `productCode`
come only from the Unified Metadata Engine (`unified_text.py`, engine in `../../catalog_processor`), and only when
`UNIFIED_METADATA_ENABLED=true` and the PDF file name matches a catalogue profile
(`catalog_processor/config/name_profiles`). Otherwise those fields are blank, `name` is a positional placeholder
(`<brand> -- Page N Tile M`, because `Tile.name` is required) and each tile carries `metadataStatus`
(`verified`, `structural`, `needs_review`, `unsupported` or `unavailable`), `metadataReason`, `sku`, `collection`, `thickness`.
`UNIFIED_ENGINE_ROOT` overrides the engine location; `UNIFIED_METADATA_ALLOW_FULL=true` lifts the profile page cap.
The Docker image copies only `python/`, so the engine must be added to the image (and its requirements installed) before
supported catalogues get engine text there; until then every upload fails closed to blank text. Image extraction,
`type`/`bestRoom` classification and the aspect-ratio crop are unchanged.
