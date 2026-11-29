import { prisma } from '@db/connection';
import { config } from '@config/index';
import { pushErpImportRows, ErpImportResult } from '@services/erpClient.service';

/* ============================================================
   CASA -> ERP PRODUCT MASTER IMPORT — THE ROW BUILDER
   ============================================================
   Step 11. Reads CASA's own already-curated Brand -> Collection ->
   Product -> Tile hierarchy (built by the Google Drive/Sheets
   extraction pipeline this step does not touch -- see
   docs/ERP_INTEGRATION.md §10) and shapes each Tile into a plain
   object keyed the same way the ERP's MASTER_COLUMNS mapping reads
   an Excel row (erp/server/import/mapping.mjs#mapMasterRow). Only
   the columns CASA's own data actually states are set; nothing is
   guessed to fill a column CASA has no signal for.

   THE ONE DELIBERATE GAP: no Floor/Wall signal. CASA's Tile model
   has no such field (type/bestRoom describe something else
   entirely), and the ERP's own import engine already refuses to
   guess this from anything else -- a row with no "Floor / Wall" /
   "Suitable for Wall" / "Suitable for Floor" lands REVIEW_REQUIRED
   on the ERP side, waiting for a person in the existing ERP import
   UI, exactly as an ambiguous row from the raw catalogue pipeline
   already does. This is honest, not a bug: CASA genuinely does not
   know this fact about its own tiles today.

   READ ONLY from CASA's own database. The actual push is a single
   HTTP call through erpClient.service.ts; nothing here opens a
   second database connection or writes anything, to either side.
   ============================================================ */

const MAX_ROWS = 4000; // ERP's own cap is 5000; margin kept deliberately.

function toAbsoluteImageUrl(imageUrl: string | null): string | undefined {
  const trimmed = imageUrl?.trim();
  if (!trimmed) return undefined;
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  const base = config.backend.publicUrl || `http://localhost:${config.app.port}`;
  return `${base}${trimmed.startsWith('/') ? trimmed : `/${trimmed}`}`;
}

export interface BuildErpImportRowsParams {
  brandId?: string;
  collectionId?: string;
}

export interface BuildErpImportRowsResult {
  rows: Array<Record<string, string>>;
  tileCount: number;
  truncated: boolean;
}

/**
 * One row per CASA Tile. A tile is included even with gaps (no
 * size, no SKU) -- the ERP's own validation reports exactly what
 * is missing, the same as it would for an incomplete row in an
 * uploaded spreadsheet; this function does not pre-filter rows a
 * person did not ask to exclude.
 */
export async function buildErpImportRows(params: BuildErpImportRowsParams = {}): Promise<BuildErpImportRowsResult> {
  const tiles = await prisma.tile.findMany({
    where: {
      ...(params.brandId ? { brandId: params.brandId } : {}),
      ...(params.collectionId ? { product: { collectionId: params.collectionId } } : {}),
    },
    select: {
      id: true,
      name: true,
      size: true,
      finish: true,
      colorTone: true,
      collection: true,
      thickness: true,
      imageUrl: true,
      productCode: true,
      brand: { select: { name: true } },
      product: { select: { name: true, collection: { select: { name: true } } } },
    },
    take: MAX_ROWS + 1,
    orderBy: { createdAt: 'asc' },
  });

  const truncated = tiles.length > MAX_ROWS;
  const scoped = truncated ? tiles.slice(0, MAX_ROWS) : tiles;

  const rows = scoped.map((tile): Record<string, string> => {
    const row: Record<string, string> = {
      Brand: tile.brand.name,
      'Product Name': tile.product?.name ?? tile.name,
    };
    const collectionName = tile.product?.collection?.name ?? tile.collection;
    if (collectionName) row.Collection = collectionName;
    if (tile.productCode) row['SKU / Product Code'] = tile.productCode;
    if (tile.size) row.Dimensions = tile.size;
    if (tile.thickness) row.Thickness = tile.thickness;
    if (tile.finish) row['Resolved Finish'] = tile.finish;
    if (tile.colorTone) row['AI Color'] = tile.colorTone;
    const imageUrl = toAbsoluteImageUrl(tile.imageUrl);
    if (imageUrl) row['Drive URL'] = imageUrl;
    return row;
  });

  return { rows, tileCount: tiles.length, truncated };
}

/**
 * Builds the rows and pushes them in one call -- the function the
 * OWNER-gated trigger endpoint calls. Never touches stock on
 * either side; the ERP route this reaches never posts one.
 */
export async function runErpProductImport(params: BuildErpImportRowsParams = {}): Promise<{
  tileCount: number;
  truncated: boolean;
  /** null when there was nothing to push -- the ERP is never called. */
  result: ErpImportResult | null;
}> {
  const { rows, tileCount, truncated } = await buildErpImportRows(params);
  if (rows.length === 0) {
    return { tileCount, truncated, result: null };
  }
  const result = await pushErpImportRows(rows);
  return { tileCount, truncated, result };
}
