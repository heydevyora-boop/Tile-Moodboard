/**
 * Web-upload extraction -> Postgres: catalogue metadata produced by the Unified Metadata Engine is persisted, and nothing
 * guessed from the PDF ever is.
 *
 * Runs the REAL runExtraction() (Node service + Prisma) against an ISOLATED local test database, with the REAL extract.py
 * (wrapped only to replace the Gemini validator and, in one scenario, the engine -- see fixtures/extract_wrapper.py).
 * It refuses to run unless DATABASE_URL points at a local database whose name contains "test": it never touches a real DB.
 *
 * Run (after `npx prisma migrate deploy` on the test DB):
 *   DATABASE_URL=postgresql://casa@127.0.0.1:55432/casa_test DIRECT_URL=$DATABASE_URL \
 *   PYTHON_EXECUTABLE=/path/to/python-with-pymupdf \
 *   npx ts-node -r tsconfig-paths/register test-scripts/unified_metadata_persistence_test.ts
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

const dbUrl = process.env.DATABASE_URL ?? '';
if (!/^postgres(ql)?:\/\/[^/]*(127\.0\.0\.1|localhost)[^/]*\/[^/]*test/i.test(dbUrl)) {
  console.error('REFUSING to run: DATABASE_URL must be a local database whose name contains "test".');
  process.exit(2);
}

const work = fs.mkdtempSync(path.join(os.tmpdir(), 'unified-persist-'));
const scriptsDir = path.join(work, 'scripts');
fs.mkdirSync(scriptsDir);
fs.copyFileSync(path.join(__dirname, 'fixtures', 'extract_wrapper.py'), path.join(scriptsDir, 'extract.py'));
process.env.PYTHON_SCRIPTS_DIR = scriptsDir;
process.env.REAL_PYTHON_DIR = path.resolve(__dirname, '..', 'python');
process.env.CATALOG_EXTRACTED_DIR = path.join(work, 'extracted');
process.env.CATALOG_UPLOADS_DIR = path.join(work, 'uploads');
process.env.UNIFIED_METADATA_ENABLED = 'true';
delete process.env.GOOGLE_SERVICE_ACCOUNT_KEY_PATH;
delete process.env.GOOGLE_SERVICE_ACCOUNT_JSON;

function makePdf(file: string): void {
  // one tall textured image with legacy-looking text under it (what the old extract.py used to turn into name/size/finish/code)
  const py = `
import io, numpy as np, pymupdf
from PIL import Image
rng = np.random.default_rng(7)
buf = io.BytesIO(); Image.fromarray(rng.integers(60, 200, (480, 240, 3)).astype('uint8')).save(buf, 'PNG')
doc = pymupdf.open(); page = doc.new_page(width=595, height=842)
page.insert_image(pymupdf.Rect(150, 150, 330, 510), stream=buf.getvalue())
for i, line in enumerate(['Marble Dream Collection', 'Venice Beige 600x1200mm Matte Cream', 'Code AB-12345']):
    page.insert_text((150, 540 + 18 * i), line, fontsize=12)
doc.save(${JSON.stringify(file)})
`;
  execFileSync(process.env.PYTHON_EXECUTABLE ?? 'python3', ['-c', py]);
}

async function main(): Promise<void> {
  const { prisma } = await import('@db/connection');
  const { runExtraction } = await import('@services/catalogExtractor.service');

  const suffix = Date.now().toString(36);
  const brand = await prisma.brand.create({ data: { name: `PersistTest ${suffix}`, slug: `persist-test-${suffix}` } });
  const legacy = await prisma.tile.create({
    data: { name: 'Pre-existing tile', brandId: brand.id, size: '600x1200mm', finish: 'Matte', productCode: 'OLD-0001' },
  });

  async function runOne(label: string, fake: string | null) {
    const pdf = path.join(work, `${label}.pdf`);
    makePdf(pdf);
    const catalog = await prisma.catalog.create({ data: { brandId: brand.id, fileName: `${label}.pdf`, filePath: pdf } });
    if (fake) process.env.FAKE_ENGINE = fake; else delete process.env.FAKE_ENGINE;
    await runExtraction(catalog.id);
    const done = await prisma.catalog.findUniqueOrThrow({ where: { id: catalog.id } });
    const tiles = await prisma.tile.findMany({ where: { catalogId: catalog.id } });
    return { catalog: done, tiles };
  }

  try {
    // 1. unsupported / engine failure path: nothing guessed is persisted, placeholder is unique per catalogue
    delete process.env.UNIFIED_ENGINE_ROOT;
    process.env.UNIFIED_ENGINE_ROOT = path.join(work, 'no-engine-here');
    const a = await runOne('catalog-a', null);
    assert.equal(a.catalog.status, 'COMPLETED', `status ${a.catalog.status}: ${a.catalog.errorMessage}`);
    assert.equal(a.tiles.length, 1);
    const ta = a.tiles[0];
    assert.equal(ta.size, null); assert.equal(ta.finish, null); assert.equal(ta.colorTone, null);
    assert.equal(ta.productCode, null); assert.equal(ta.sku, null);
    assert.equal(ta.metadataStatus, 'unavailable');
    assert.match(ta.metadataReason ?? '', /engine not importable/);
    assert.ok(ta.name.includes(a.catalog.id), 'placeholder name carries the catalogue id');
    for (const guess of ['Marble', 'Venice', '600x1200', 'Matte', 'Cream', 'AB-12345']) {
      assert.ok(!JSON.stringify(ta).includes(guess), `legacy PDF text "${guess}" was persisted`);
    }
    assert.equal(ta.brandId, brand.id); assert.equal(ta.catalogId, a.catalog.id); assert.ok(ta.imageUrl);
    assert.equal(ta.sourcePage, 1); assert.ok(ta.imageBbox);

    // 2. a SECOND catalogue of the same brand: same page/tile position must NOT be skipped as a duplicate
    const b = await runOne('catalog-b', null);
    assert.equal(b.tiles.length, 1, 'second catalogue tile must be inserted, not de-duplicated against the first');
    assert.equal(b.catalog.duplicateTilesSkipped, 0);
    assert.notEqual(b.tiles[0].name, ta.name);

    // 3. verified engine record: values + SKU + status persisted; productCode stays blank (never the SKU)
    delete process.env.UNIFIED_ENGINE_ROOT;
    const c = await runOne('catalog-c', 'verified');
    assert.equal(c.tiles.length, 1);
    const tc = c.tiles[0];
    assert.equal(tc.name, 'Engine Verified Name'); assert.equal(tc.size, '800X1600'); assert.equal(tc.finish, 'MATT');
    assert.equal(tc.colorTone, 'GREY'); assert.equal(tc.collection, 'Craft'); assert.equal(tc.thickness, '9 mm');
    assert.equal(tc.sku, 'SE-ENG-CR-800X1600-MAT-GRY');
    assert.equal(tc.metadataStatus, 'verified');
    assert.equal(tc.productCode, null, 'productCode is the Product ID and must never receive the SKU');
    assert.notEqual(tc.productCode, tc.sku);
    assert.ok(!JSON.stringify(tc).includes('Venice'));

    // 4. existing rows and relationships untouched
    const still = await prisma.tile.findUniqueOrThrow({ where: { id: legacy.id } });
    assert.equal(still.name, 'Pre-existing tile'); assert.equal(still.productCode, 'OLD-0001');
    assert.equal(still.sku, null); assert.equal(still.metadataStatus, null);
    assert.equal(await prisma.tile.count({ where: { brandId: brand.id } }), 4);
    console.log('PASS unified_metadata_persistence_test');
  } finally {
    await prisma.tile.deleteMany({ where: { brandId: brand.id } });
    await prisma.catalog.deleteMany({ where: { brandId: brand.id } });
    await prisma.brand.delete({ where: { id: brand.id } });
    await prisma.$disconnect();
    fs.rmSync(work, { recursive: true, force: true });
  }
}

main().catch((err) => { console.error(err); process.exit(1); });
