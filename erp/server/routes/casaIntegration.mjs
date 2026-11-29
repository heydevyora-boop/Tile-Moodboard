import { Router } from 'express';
import { z } from 'zod';
import { requireCasaKey } from '../middleware/casaAuth.mjs';
import { handler, parse } from '../validate.mjs';
import { getCasaCatalogFeed } from '../services/casaExport.service.mjs';
import { stockBySkus } from '../services/inventory.service.mjs';
import * as importEngine from '../import/engine.mjs';
import { fingerprintCasaRows } from '../import/sources.mjs';
import { prisma } from '../../db/client.mjs';

/* ============================================================
   /api/v1/integrations/casa — THE ONE SURFACE CASA CALLS
   ============================================================
   New, v1-only, exactly like dashboard.mjs and parties.mjs were
   when step 8 added them -- there is no legacy /api equivalent to
   preserve, because nothing before this existed.

   Gated by requireCasaKey (x-casa-key / CASA_INTEGRATION_API_KEY),
   never by the x-erp-user placeholder or requirePermission(): the
   caller here is another SERVICE, not a person at a screen, and a
   shared secret is the whole of its identity. See
   server/middleware/casaAuth.mjs for why that is a separate secret
   from everything else in this file's sibling routes.
   ============================================================ */

const router = Router();

router.use(requireCasaKey);

router.get('/catalog-feed', handler(async (req, res) => {
  const q = req.query;
  res.json(await getCasaCatalogFeed({
    page: Number(q.page) || 1,
    pageSize: Number(q.pageSize) || 50,
    brandId: q.brandId || undefined,
    collectionId: q.collectionId || undefined,
  }));
}));

/*
 * Step 10: CASA's website stock display. Deliberately a batch of
 * SKUs, never a product name or a CASA id -- this ERP only knows
 * its own Products by sku, brandId etc., nothing about CASA's
 * Tile/Product rows. Read-only, same as every other route here:
 * it answers with current totals, it never adjusts anything.
 */
router.get('/stock', handler(async (req, res) => {
  const raw = req.query.skus;
  const skus = (Array.isArray(raw) ? raw : String(raw || '').split(','))
    .map((s) => s.trim())
    .filter(Boolean);
  res.json(await stockBySkus(skus));
}));

/*
 * Step 11: the CASA -> ERP Product Master import. A row is a plain
 * object of column name to value, in the same vocabulary MASTER_
 * COLUMNS already uses (server/import/mapping.mjs) -- CASA sends
 * whichever of those columns its own data actually has. Goes
 * through the SAME import engine every Excel upload already uses
 * (server/import/engine.mjs): mapped, validated, duplicate-checked
 * and classified exactly the same way, then auto-confirmed so a
 * clean row lands in the Product Master in this one call. A row
 * that needs a person's judgement (an ambiguous Floor/Wall
 * category, a possible duplicate) is left REVIEW_REQUIRED, same as
 * it would be from an Excel upload -- waiting in the existing
 * batches UI, never silently skipped and never silently forced
 * through. NO STOCK IS EVER POSTED: the engine's own importOneRow()
 * has no call that could write one (see engine.mjs's comment on
 * that function).
 */
const ImportBody = z.object({
  rows: z.array(z.record(z.string(), z.unknown()))
    .min(1, 'At least one product row is required.')
    .max(5000, 'At most 5000 rows per import.'),
});

router.post('/import', handler(async (req, res) => {
  const { rows } = parse(ImportBody, req.body ?? {});

  // IDEMPOTENT ON THE EXACT SAME PAYLOAD. A retried request (a
  // timeout on CASA's side, say) hashes identically and finds the
  // batch the first attempt already made, instead of creating and
  // re-importing a second one. This is in addition to, not instead
  // of, the row-level fingerprint/SKU matching every import already
  // has (duplicates.mjs) -- that one works across DIFFERENT
  // payloads too (yesterday's push vs. today's), this one is the
  // fast path for the IDENTICAL payload sent twice.
  const fingerprint = fingerprintCasaRows(rows);
  const existing = await prisma.importBatch.findFirst({
    where: { sourceType: 'CASA_PUSH', sourceFingerprint: fingerprint },
    orderBy: { startedAt: 'desc' },
  });

  let batchId;
  let batchNo;
  if (existing) {
    batchId = existing.id;
    batchNo = existing.batchNo;
  } else {
    const prepared = await importEngine.prepare({ sourceType: 'CASA_PUSH', rows }, req.actor);
    batchId = prepared.batchId;
    batchNo = prepared.batchNo;
    // includeReviewed defaults to false: a row needing review is
    // never auto-imported by this route either, the exact same
    // rule the existing confirm UI already applies.
    await importEngine.confirm(batchId, {}, req.actor);
  }

  const batch = await importEngine.getBatch(batchId);
  const importRows = await prisma.importRow.findMany({
    where: { batchId },
    orderBy: { sourceRowNumber: 'asc' },
    select: {
      sourceRowNumber: true,
      status: true,
      classification: true,
      errors: true,
      lastError: true,
      createdProductId: true,
      mappedData: true,
    },
  });

  res.status(existing ? 200 : 201).json({
    idempotent: Boolean(existing),
    batch,
    rows: importRows.map((r) => ({
      sourceRowNumber: r.sourceRowNumber,
      status: r.status,
      classification: r.classification,
      productId: r.createdProductId,
      sku: r.mappedData?.sourceSku ?? null,
      brand: r.mappedData?.brandName ?? null,
      name: r.mappedData?.name ?? null,
      errors: r.errors ?? (r.lastError ? [{ field: '(row)', message: r.lastError }] : []),
    })),
  });
}));

export default router;
