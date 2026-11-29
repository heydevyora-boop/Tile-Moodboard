# Step 9/10/11 — CASA Backend Integration

Status: **implemented**, server-to-server only. Steps 9 and 10 are
the opposite direction from `docs/ERP_SYNC_CONTRACT.md` (which
describes a *future* ERP consuming CASA's feed): **CASA's own
backend calls into the ERP's `/api/v1`** to *read* ERP data (a
read-only reconciliation preview, §1-8, and the website's live
stock display, §9). **Step 11 (§10) is the first write**: CASA
pushing its own catalog INTO the ERP's Product Master. All three
share the same client (`erpClient.service.ts`) and the same shared
secret. Per step 9's explicit brief, still true for every step
after it unless a section below says otherwise:

- No website stock display. *(lifted in step 10 — §9.)*
- No live production migration.
- No write to either database, ever, from this integration.
  *(Step 11 — §10 — is the one write this phrase now excludes: it
  writes to the ERP's own Product Master, through the ERP's own
  existing Excel Import Engine, with the OWNER's own explicit
  trigger. It still never writes to CASA's database, and never
  posts stock on either side.)*
- No ERP credential reaches a browser.
- CASA's and the ERP's PostgreSQL databases stay completely
  separate — this integration is HTTP-only, both ways.

## 1. What this step built

| Side | New | Purpose |
|---|---|---|
| ERP | `GET /api/v1/integrations/casa/catalog-feed` | lets CASA's backend read company/collection/product-line/variant/inventory data |
| ERP | `server/middleware/casaAuth.mjs` (`requireCasaKey`) | gates that route with a shared secret |
| ERP | `server/services/casaExport.service.mjs` | shapes the feed; reuses `productLine.service.mjs` + `inventory.service.mjs#productLineStock()` unchanged |
| CASA | `src/services/erpClient.service.ts` | the only file that calls the ERP; bounded retry, timeout, never throws an uncaught exception |
| CASA | `src/services/erpCatalogMapping.service.ts` | maps ERP rows onto CASA's hierarchy and reconciles by SKU; **reads only**, from both databases |
| CASA | `GET /api/v1/integrations/erp/catalog-preview` (OWNER-gated) | the human-facing report |

See `erp/docs/API_REFERENCE.md` §6.14 for the ERP-side route's full
request/response reference. This document covers the CASA side and
the integration as a whole.

## 2. Authentication — a shared secret, mirrored from the existing pattern

CASA already has one precedent for a separate service reading its
data: `GET /integrations/erp/catalog-feed`, gated by `x-erp-key` /
`ERP_EXPORT_API_KEY` (`src/middlewares/erpAuth.ts`), for a *future*
ERP to read CASA. Step 9 mirrors that exact pattern in the
**opposite** direction:

```
CASA backend  --x-casa-key: <CASA_INTEGRATION_API_KEY>-->  ERP /api/v1/integrations/casa/catalog-feed
```

- `erp/server/middleware/casaAuth.mjs` checks
  `process.env.CASA_INTEGRATION_API_KEY` **fresh on every request**
  and **fails closed**: unset means every caller is refused, even
  one presenting a key. A wrong key gets the same `403`.
- This is a dedicated secret, distinct from `ERP_EXPORT_API_KEY`
  (the other direction) and from anything else — compromising one
  credential never grants the other direction.
- There is no `x-erp-user` fallback on this route and no permission
  string: the shared secret is the whole gate, by design (see
  `erp/docs/API_REFERENCE.md` §6.14).

On the CASA side, the key and the ERP's base URL live only in
server environment variables (`ERP_API_BASE_URL`,
`ERP_INTEGRATION_API_KEY`, `ERP_INTEGRATION_TIMEOUT_MS` — see
`backend/.env.example`), read once via `@config/index` at process
start. **No route in CASA's backend ever echoes the key, the ERP
base URL, or any raw ERP response back to a caller** —
`getErpCatalogPreviewHandler` returns only the mapped/aggregated
report shape in §4 below. No frontend code imports
`erpClient.service.ts`; it is a server-only module (`fetch()` to
the ERP happens inside this Node process, never in a browser).

## 3. Error handling — always 200, never a hang, never a leaked secret

`fetchErpCatalogFeedPage()` converts every failure mode into one
`ErpUnavailableError`:

- not configured (`ERP_INTEGRATION_API_KEY` unset) — reported
  immediately, no network call attempted;
- a genuine network-level failure (connection refused, DNS, timeout)
  — retried **exactly once**, never retried for an HTTP error
  response, which is a deterministic answer retrying cannot change;
- every request is bounded by `AbortSignal.timeout(config.erpIntegration.timeoutMs)`
  (`ERP_INTEGRATION_TIMEOUT_MS`, default 8000ms) — this call can
  never hang the request that triggered it;
- a non-JSON response, a non-2xx response, or a JSON body that
  doesn't match the expected `{success, data: Array, meta: object}`
  envelope shape are each reported as their own `ErpUnavailableError`
  message, not a generic failure.

`getErpCatalogPreview()` catches `ErpUnavailableError` and returns
`{ erpReachable: false, erpUnavailableReason: <one sentence, no stack trace> }`
instead of throwing. Any *other* exception (a bug in this code, or a
genuine failure reading CASA's own database) is left to propagate —
masking a real bug in CASA's own code as "the ERP is down" would be
the wrong kind of safety.

The controller always answers **HTTP 200** — the same convention
already used for `testGeminiConnection` / `testDriveConnection` /
`testPythonAiConnection` in `integrations.controller.ts`: an
unreachable external service is a real, expected result the
frontend reads from `data.erpReachable`, not an HTTP error status
that generic error handling would swallow.

## 4. The CASA-side preview endpoint

```
GET /api/v1/integrations/erp/catalog-preview?brandId=&collectionId=
Authorization: Bearer <OWNER token>
```

Same guard as every other integration status/report route in this
file (`authenticate` + `authorize('OWNER')`). Read-only: queries the
ERP over HTTP and CASA's own database with Prisma, writes to
neither.

ERP reachable:

```json
{
  "success": true,
  "data": {
    "erpReachable": true,
    "erp": { "pagesRead": 2, "truncated": false, "companies": 1, "collections": 2, "productLines": 3, "variants": 5 },
    "casa": { "tilesWithProductCode": 4 },
    "matches": { "count": 3, "sample": [ { "erpSku": "DV-1003", "erpVariantId": "…", "casaTileId": "…", "casaTileName": "…" } ] },
    "unmatchedErpVariants": { "count": 2, "sample": [ { "sku": "DV-9999", "erpVariantId": "…", "company": "Devyora", "productLine": "Carrara White", "finish": "Polished", "size": "600x600" } ] },
    "orphanCasaTiles": { "count": 1, "sample": [ { "tileId": "…", "tileName": "…", "productCode": "CASA-ONLY-01" } ] }
  }
}
```

ERP unreachable or unconfigured (still `200 OK`):

```json
{
  "success": true,
  "data": {
    "erpReachable": false,
    "erpUnavailableReason": "The ERP integration is not configured on this server (ERP_INTEGRATION_API_KEY is unset)."
  }
}
```

Note `erp`/`casa`/`matches`/`unmatchedErpVariants`/`orphanCasaTiles`
are present **only** when `erpReachable` is `true` — nothing is
invented for an unreachable ERP.

Matching is by SKU, case-insensitively — `Tile.productCode` on
CASA's side, `variant.sku` on the ERP's — the exact convention
`docs/ERP_SYNC_CONTRACT.md` §3 already documents for the opposite
direction, reused here. A CASA tile with no `productCode` is not a
candidate for matching at all (nothing to compare), and is excluded
from `casa.tilesWithProductCode` and `orphanCasaTiles`.

Pagination from the ERP feed is followed internally, bounded at 50
pages (5,000 product lines at the default page size) by
`fetchEntireErpCatalogFeed()` — `erp.truncated: true` would mean
that cap was hit; `erp.pagesRead` reports how many pages were
actually read either way. This is a one-shot report for a human to
read, not a live or incremental display.

## 5. Environment variables

**CASA side** (`backend/.env.example`, `src/config/env.ts` /
`src/config/index.ts`, `config.erpIntegration`):

| Variable | Default | Purpose |
|---|---|---|
| `ERP_API_BASE_URL` | `http://127.0.0.1:4310/api/v1` | where the ERP's `/api/v1` is reachable from this server |
| `ERP_INTEGRATION_API_KEY` | unset | the `x-casa-key` value; leaving it unset disables the integration safely (`erpReachable: false`, never a crash) |
| `ERP_INTEGRATION_TIMEOUT_MS` | `8000` | per-request timeout to the ERP |

**ERP side** (`erp/.env.example`):

| Variable | Default | Purpose |
|---|---|---|
| `CASA_INTEGRATION_API_KEY` | unset | the value `requireCasaKey` checks against `x-casa-key`; unset means the route refuses every caller |

The two sides must be configured with the **same** value for
`ERP_INTEGRATION_API_KEY` (CASA) and `CASA_INTEGRATION_API_KEY`
(ERP) for the integration to work — they are the same secret under
two env var names, one per side, matching how `ERP_EXPORT_API_KEY`
(CASA) / the ERP's own future client would pair up for the other
direction.

## 6. Database separation

- CASA's Prisma client (`@db/connection`) never points at the ERP's
  database, and the ERP's Prisma client never points at CASA's —
  nothing in this step changes either `DATABASE_URL`/
  `ERP_DATABASE_URL`.
- The only channel between the two services is the HTTP call in
  §2-3. No shared table, no shared schema, no cross-database query.
- `erpCatalogMapping.service.ts` reads CASA's `Tile` table with
  Prisma and the ERP's data only through `erpClient.service.ts`'s
  HTTP calls — it never opens a second database connection.

## 7. What this step deliberately does not do

- **No website stock display — in step 9.** `catalog-preview` is an
  OWNER-gated report, not a public or customer-facing route, and
  nothing in `catalog.html` or any other storefront page calls it.
  Step 10 (§9) adds the stock display itself, through a different,
  dedicated route — `catalog-preview` is still never called from the
  catalog pages.
- **No write-through.** Neither side's database is ever mutated by
  this integration — not a new column populated, not a record
  created or updated. The schema is unchanged on both sides.
- **No live/production migration.** This is a preview/reconciliation
  report a person reads before any future, separately-approved step
  decides what (if anything) to import or link.
- **No new linking columns.** CASA's `Tile` carries no new "external
  ERP id" field in this step — matching is computed on the fly, by
  SKU, on every call; nothing is persisted from one preview to the
  next.

## 8. Tests

- `erp/test/api_v1_test.mjs` §17 — `requireCasaKey` fails closed
  unconfigured and with any key, is correctly gated once configured,
  and the configured response matches the documented shape.
- `backend/test-scripts/erp_client_unavailable_test.js` — the
  unconfigured path never attempts a network call and never throws.
- `backend/test-scripts/erp_catalog_preview_test.js` — full
  end-to-end run against a mock ERP server: auth (no token, STAFF
  refused), the happy path (matches/unmatched/orphans, zero DB
  writes, key never leaked), `brandId` filter passthrough, and the
  ERP-unavailable-mid-run case (still `200`, real reason, answers
  promptly, zero DB writes).

## 9. Step 10 — the website stock display

Status: **implemented**. Reuses every piece of §1-8 above
(`erpClient.service.ts`'s timeout/retry/`ErpUnavailableError`
handling, the same shared secret, the same "always 200, state
instead of an HTTP error" convention) for a different, catalog-facing
purpose: showing shoppers' browsing staff live ERP stock next to the
tiles they are already looking at, never writing anything, never
sending the ERP key anywhere near a browser.

### 9.1 What it added

| Side | New | Purpose |
|---|---|---|
| ERP | `GET /api/v1/integrations/casa/stock` | batch stock lookup by SKU alone, gated by the same `requireCasaKey` as `catalog-feed` (see `erp/docs/API_REFERENCE.md` §6.14) |
| CASA | `fetchErpStockBySkus()` in `erpClient.service.ts` | the one new call out to the ERP, sharing the existing retry/timeout helper |
| CASA | `src/services/erpStock.service.ts` | maps a batch of SKUs to one of four states — never CASA's own database, never thrown for an ERP problem |
| CASA | `GET /api/v1/tiles/stock` (authenticated, `tiles:read`) | the route the catalog pages actually call |
| Frontend | `CasaApi.tiles.stock()` in `assets/api-client.js`, wired into `catalog.html` | batch-fetches stock for the Surface Archive grid and the resolved-variant panel, after the existing render, never blocking it |

### 9.2 The four states, and why there are four

A bare true/false would conflate three different facts into one bit.
This step reports exactly one of:

- **`available`** (with `quantity`) — the ERP has this SKU and it
  currently has stock.
- **`zero`** (with `quantity: 0`) — the ERP has this SKU and it
  currently has none.
- **`unknown`** — either the CASA tile has no `productCode` at all
  (nothing to ask about), or the ERP has never heard of this SKU. No
  fetch is even attempted for a tile with no `productCode`.
- **`unavailable`** — a fact about *this request*, not the product:
  the ERP integration is unconfigured, or this particular call
  failed (down, slow, malformed response). Every SKU in a batch gets
  this state together when the ERP itself is unreachable.

`erpStock.service.ts#getErpStockForSkus()` never throws for any ERP
problem — only a genuine bug (e.g. a failure reading its own inputs)
would propagate, the same split `erpCatalogMapping.service.ts`
already draws in §3 above.

### 9.3 Where it shows, and what it does not replace

Both the Surface Archive grid and the product detail panel's
resolved-variant summary already showed a `inStock` badge — CASA's
own, locally-stored, un-managed boolean (`Tile.inStock`, defaulting
`true`). This step adds a **second**, clearly-labeled "(ERP)" line
**next to** that badge; it does not remove, rename, or recompute the
existing one. Preserving that line, in its original place and
meaning, was an explicit requirement of this step's brief
("Preserve existing catalog, product detail and browsing
behavior"). A future step may decide `inStock` should be retired in
favor of the ERP figure — that decision is explicitly not made here.

The batch fetch always runs **after** the existing synchronous
render from CASA's own already-fetched data, and is guarded by a
per-render generation counter (`surfaceStockGen` / `productStockGen`
in `catalog.html`) so a stale response — from a page the shopper has
since navigated away from, or a variant they're no longer looking
at — can never overwrite a newer render.

### 9.4 Tests

- `erp/test/api_v1_test.mjs` §18 — the same gating as `catalog-feed`
  on the new `/stock` route; case-insensitive matching with the
  original casing echoed back; an unseeded SKU answers `found:false`
  with no fabricated totals; totals agree with the ERP's own
  authenticated inventory view.
- `backend/test-scripts/erp_client_unavailable_test.js` §3 — an
  unconfigured integration reports every SKU `unavailable`, fast, no
  network call attempted.
- `backend/test-scripts/erp_stock_test.js` — full end-to-end run
  against a mock ERP: auth (no token, no `tiles:read` both refused),
  validation (missing/over-100 `skus`), the happy path (available /
  zero / unknown / a duplicate SKU, in one batch), zero CASA DB
  writes, key never leaked, and the ERP-unavailable-mid-run case
  (every SKU `unavailable`, still `200`, answers promptly).
- `backend/test-scripts/catalog_hierarchy_test.js` and
  `catalog_data_format_test.js` — re-run end to end in a real
  Chromium page against the real `catalog.html`, confirming the new
  ERP-stock line coexists with every pre-existing assertion (product
  image order, the Surface Archive card's field order, the resolved
  variant's SKU/price/stock sequence) with no uncaught JS error.

## 10. Step 11 — the CASA -> ERP Product Master import

Status: **implemented**. The first write this integration makes
anywhere — INTO the ERP's own Product Master, through the ERP's
**existing** Excel Import Engine, reused unchanged. Never a write to
CASA's database. Never a stock write on either side.

### 10.1 What it added

| Side | New | Purpose |
|---|---|---|
| ERP | `CASA_PUSH` member of the `ImportSourceType` enum (additive migration) | a third way rows reach `engine.prepare()`, beside `EXCEL_UPLOAD` and `GOOGLE_SHEETS` |
| ERP | `readCasaPush()` / `fingerprintCasaRows()` in `server/import/sources.mjs` | shapes CASA's JSON rows into the same `{headers, rows, sourceRowsExpected, fingerprint}` contract the file/sheet adapters already produce |
| ERP | `collectionName` in `mapMasterRow()` (`mapping.mjs`), and the matching resolve-or-create block in `engine.mjs#importOneRow()` | the one field an Excel/Sheets row never carries (no series signal in the raw pipeline) but a CASA-sourced row can, because CASA already has a real, curated Collection |
| ERP | `GET /api/v1/integrations/casa/stock`'s sibling, `POST /api/v1/integrations/casa/import` | the inbound route itself — same `requireCasaKey` gate, documented in full in `erp/docs/API_REFERENCE.md` §6.14 |
| CASA | `pushErpImportRows()` in `erpClient.service.ts` | the one new outbound call; shares the existing GET helper's retry/timeout logic, extended to also support a POST body |
| CASA | `src/services/erpImportRows.service.ts` | reads CASA's own Brand → Collection → Product → Tile hierarchy and shapes each Tile into a MASTER_COLUMNS-style row — reads only, nothing written |
| CASA | `POST /api/v1/integrations/erp/product-import` (OWNER-gated) | the explicit, on-demand trigger a person calls |

### 10.2 Why CASA's own database, not a live Google Sheets re-fetch

The architecture line this step was given reads "CASA Google
Sheets/Excel → CASA Backend → Our ERP API → Our ERP PostgreSQL."
Inspected before writing anything: there is **no on-demand API
anywhere** that re-fetches the live Google Sheet as a file — the
Python `catalog_processor` pipeline (`google_services.py`,
`google_master_loader.py`) only *writes* to Sheets/Drive during
extraction, and is explicitly preserved, not touched, by this step.

What the pipeline already does, and still does unchanged, is push
every extracted tile into CASA's own `Tile` table via its own
existing, separate sync (`POST /api/v1/catalog-extractor/master-sync`,
gated by its own `INTERNAL_SYNC_API_KEY` — see
`backend/src/routes/catalogExtractor.routes.ts`). So "CASA's data"
for this step is CASA's **own already-synced** Brand → Collection →
Product → Tile hierarchy — the Sheets/Excel data, having already
arrived through the preserved pipeline, sitting in CASA's own
Postgres — not a second, parallel read of the spreadsheet.

### 10.3 Column mapping

`erpImportRows.service.ts#buildErpImportRows()` maps one CASA `Tile`
to one row, using the exact column names `mapMasterRow()` (ERP)
already reads from an Excel row — nothing new on the ERP side had to
learn a second vocabulary:

| CASA source | MASTER-style column sent |
|---|---|
| `tile.brand.name` | `Brand` |
| `tile.product.collection.name` ?? `tile.collection` (free text) | `Collection` *(only set when non-empty — see §10.4)* |
| `tile.product.name` ?? `tile.name` | `Product Name` |
| `tile.productCode` | `SKU / Product Code` *(omitted, not null, when absent)* |
| `tile.size` | `Dimensions` |
| `tile.thickness` | `Thickness` |
| `tile.finish` | `Resolved Finish` |
| `tile.colorTone` | `AI Color` *(the one color-ish fact CASA has; marked the same AI-derived column the raw pipeline already uses for this exact reason)* |
| `tile.imageUrl`, resolved to an absolute URL | `Drive URL` |

**The one deliberate gap: no Floor/Wall column.** CASA's `Tile`
model has no such fact (`type`/`bestRoom` describe something else
entirely), and this step does not invent one. A row with no
`Floor / Wall` / `Suitable for Wall` / `Suitable for Floor` lands
`REVIEW_REQUIRED` on the ERP side — the same, unchanged, honest
handling an ambiguous row from the raw catalogue pipeline already
gets. In practice, most or all CASA-pushed rows will need a person
to pick Floor/Wall in the existing ERP import UI before they
actually import; this is correct, not a bug, and is exactly the
discipline `mapping.mjs`'s own `FIELDS_ABSENT_FROM_SOURCE` comment
already states for every other column CASA's catalog cannot
honestly supply.

### 10.4 Collection — the one new mapping, and why it's safe here

Every other source type that reaches this import engine
(`EXCEL_UPLOAD`, `GOOGLE_SHEETS`) has no real Collection/series
signal (`mapping.mjs`'s own comment: "Catalog" in the raw sheet is a
PDF name, not a series), so the engine has always deliberately left
a product's Collection for a person to assign after import. CASA's
own hierarchy is different: it already has a real, human-curated
Collection above its Products. `CASA_PUSH` rows are therefore the
one source allowed to state a Collection, and `importOneRow()` only
uses it when creating a **brand-new** ProductLine — an existing
one's Collection is never silently overwritten. Nothing about the
Excel/Sheets path changed: `mapped.collectionName` is simply always
null for those two source types, exactly as before this step.

### 10.5 Idempotency and duplicate detection

Two layers, doing two different jobs:

- **Batch-level, exact-payload idempotency (new in this step).** The
  row array is hashed; a repeated push of the identical rows returns
  the batch the first push already created, never a second one. This
  is what makes a CASA-side retry (a timeout, say) safe to just
  retry — see `erpClient.service.ts#pushErpImportRows()`'s own
  comment on why retrying this particular POST is safe.
- **Row-level, cross-payload duplicate detection (pre-existing,
  unchanged).** `duplicates.mjs` matches by the source's own SKU
  first, then by a content fingerprint (brand + name + size + colour
  + finish + thickness) against every row ever imported in ANY
  batch. This is what catches the same product arriving in two
  *different* pushes — today's catalog vs. last week's — and is
  exactly what already makes a re-uploaded Excel file idempotent;
  CASA-sourced rows get it for free, unchanged.

### 10.6 No stock, ever

`engine.mjs#importOneRow()`'s own comment: *"NO STOCK IS MOVED.
Importing a product says the studio sells it; it says nothing about
how many are on the shelf."* Nothing in this step's code path calls
anything in `db/stock.mjs`. Verified directly, both by reading the
function and by asserting it in both suites below (an inventory
balance/stock ledger row count taken before and after an import,
compared).

### 10.7 The trigger

`POST /api/v1/integrations/erp/product-import` (CASA, OWNER-gated).
Optional JSON body `{brandId?, collectionId?}` to push a scoped
slice rather than the whole catalog. Always `200` for "nothing to
push" (`pushed: false`, the ERP is never called) — but a genuine
`502` if the ERP cannot be reached, **unlike** the read-only preview
and stock routes, which always answer `200` even when the ERP is
down. The difference is deliberate: this is an explicit action a
person triggered expecting a real outcome, not a passive display
that must never break; folding a failed write into a quiet `200`
would hide that the push did not happen.

```json
// POST /api/v1/integrations/erp/product-import
// Authorization: Bearer <OWNER token>
{ "brandId": "…" }
```

```json
{
  "success": true,
  "data": {
    "tileCount": 12, "truncated": false, "pushed": true, "idempotent": false,
    "batch": { "id": "…", "batchNo": "IMP-2026-0001", "status": "COMPLETED", "counts": { "imported": 11, "incomplete": 1 } },
    "rows": [ { "sourceRowNumber": 1, "status": "IMPORTED", "sku": "DV-1001", "errors": [] } ]
  }
}
```

### 10.8 Environment variables

**None new.** Step 11 reuses exactly what Steps 9/10 already added:
`ERP_API_BASE_URL` / `ERP_INTEGRATION_API_KEY` (CASA) paired with
`CASA_INTEGRATION_API_KEY` (ERP) — the same shared secret, the same
two names, now also covering this one additional route.

### 10.9 Tests

- `erp/test/api_v1_test.mjs` §19 (10 checks) — gating identical to
  the sibling routes; an empty `rows` array refused; a mixed batch
  (one valid row, one incomplete) imports the valid one and reports
  the other without forcing or dropping it; Brand → Collection →
  ProductLine → Product/SKU confirmed all the way through via the
  ERP's own authenticated `GET /products/:id`; zero stock posted;
  the exact same payload sent twice is idempotent (same batch
  returned); a *different* payload containing an already-imported
  SKU is still caught at the row level.
- `backend/test-scripts/erp_client_unavailable_test.js` §3 — an
  unconfigured integration never attempts the push.
- `backend/test-scripts/erp_import_push_test.js` (24 checks) — full
  end-to-end run against a mock ERP: auth (OWNER only), the happy
  path with a fully-described tile (every mapped column checked
  individually, including the absolute image URL and the deliberate
  absence of any Floor/Wall column), a sparse tile with no product/
  SKU/collection still builds a safe, incomplete row, a filter
  matching nothing never calls the ERP at all, zero CASA DB writes
  in every case, the key never leaked, and the ERP-unreachable case
  answers a real `5xx` instead of hanging or silently succeeding.
- Full ERP regression re-run after this step's engine changes:
  `test:api` (105/105), `test:import` (85/85), `test:product-master`
  (92/92), `test:hierarchy` (29/29) — confirming the additive
  Collection-mapping change left the Excel/Sheets path's own,
  pre-existing behavior (no product head assigned from a PDF name)
  exactly as it was.
