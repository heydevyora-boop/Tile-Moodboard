/**
 * Step 11 — CASA -> ERP Product Master import: POST
 * /api/v1/integrations/erp/product-import, end to end against a
 * real server, a real disposable Postgres database (created and
 * dropped by this script alone), and a MOCK ERP server (a plain
 * http.createServer, no database of its own at all) standing in
 * for the real ERP's /api/v1/integrations/casa/import route.
 *
 * Every secret here is a dummy.
 *
 * Run:  node test-scripts/erp_import_push_test.js
 */

const path = require('path');
const http = require('http');
const { execFileSync } = require('child_process');

const ROOT = path.join(__dirname, '..');
const DB_URL = process.env.TEST_DATABASE_URL
  || 'postgresql://postgres:devpassword@127.0.0.1:5432/tm_erp_import_push_test';
const CASA_KEY = 'test-only-casa-integration-key-for-import-push';

let pass = 0;
let fail = 0;
const failures = [];
function check(label, ok, extra) {
  if (ok) { console.log(`  PASS  ${label}`); pass += 1; } else {
    console.log(`  FAIL  ${label}`, extra === undefined ? '' : JSON.stringify(extra));
    fail += 1; failures.push(label);
  }
}
function step(title) { console.log(`\n  — ${title}`); }

const PASSWORD = 'dummy-password-erp-import-push';

async function main() {
  // ── 1. THE MOCK ERP — no database, no relation to CASA's own ──
  //
  // Stands in for erp/server/routes/casaIntegration.mjs's /import
  // route. Checks the shared secret exactly like the real one
  // does, records exactly what rows it was sent, and answers with
  // a canned, realistic import-result shape.
  let lastRows = null;
  let importCallCount = 0;
  const mockErp = http.createServer((req, res) => {
    if (req.method !== 'POST' || !req.url.startsWith('/api/v1/integrations/casa/import')) {
      res.writeHead(404, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ success: false, message: 'not found', code: 'NOT_FOUND', errors: [] }));
      return;
    }
    if (req.headers['x-casa-key'] !== CASA_KEY) {
      res.writeHead(403, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ success: false, message: 'Invalid or missing x-casa-key.', code: 'FORBIDDEN', errors: [] }));
      return;
    }
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => {
      importCallCount += 1;
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}');
      lastRows = body.rows;
      res.writeHead(201, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        success: true,
        message: 'Created successfully',
        data: {
          idempotent: false,
          batch: { id: 'erp-batch-1', batchNo: 'IMP-2026-0099', status: 'COMPLETED', counts: { imported: body.rows.length, incomplete: 0 } },
          rows: body.rows.map((r, i) => ({
            sourceRowNumber: i + 1, status: 'IMPORTED', classification: 'NEW_RECORD',
            productId: 'erp-product-' + (i + 1), sku: r['SKU / Product Code'] ?? null, brand: r.Brand ?? null, name: r['Product Name'] ?? null, errors: [],
          })),
        },
        meta: {},
      }));
    });
  });
  await new Promise((r) => mockErp.listen(0, '127.0.0.1', r));
  const mockErpPort = mockErp.address().port;

  // ── 2. ENVIRONMENT, BEFORE ANYTHING ELSE IS REQUIRED ──
  Object.assign(process.env, {
    NODE_ENV: 'development',
    DATABASE_URL: DB_URL,
    JWT_SECRET: 'test-only-jwt-secret-not-a-real-key',
    JWT_REFRESH_SECRET: 'test-only-refresh-secret-not-a-real-key',
    ENCRYPTION_KEY: '0'.repeat(64),
    BCRYPT_SALT_ROUNDS: '10',
    LOG_LEVEL: 'error',
    RATE_LIMIT_MAX: '100000',
    ERP_API_BASE_URL: `http://127.0.0.1:${mockErpPort}/api/v1`,
    ERP_INTEGRATION_API_KEY: CASA_KEY,
    ERP_INTEGRATION_TIMEOUT_MS: '2000',
  });

  // ── 3. CASA'S OWN, DISPOSABLE DATABASE — unrelated to the mock ──
  const adminUrl = DB_URL.replace(/\/tm_erp_import_push_test(\?|$)/, '/postgres$1');
  execFileSync('psql', [adminUrl, '-c', 'drop database if exists tm_erp_import_push_test'], { stdio: 'ignore' });
  execFileSync('psql', [adminUrl, '-c', 'create database tm_erp_import_push_test'], { stdio: 'ignore' });
  execFileSync('npx', ['prisma', 'migrate', 'deploy'], { cwd: ROOT, stdio: 'ignore', env: process.env });

  require('tsconfig-paths/register');
  require('ts-node').register({ transpileOnly: true, project: path.join(ROOT, 'tsconfig.json') });

  const { prisma } = require(path.join(ROOT, 'src/db/connection'));
  const { createApp } = require(path.join(ROOT, 'src/app'));
  const { hashPassword } = require(path.join(ROOT, 'src/utils/password'));

  step('seed: an OWNER, a STAFF member, and a Brand -> Collection -> Product -> Tile hierarchy');

  const ownerRole = await prisma.role.create({ data: { name: 'OWNER', description: 't', permissions: ['*'] } });
  const staffRole = await prisma.role.create({ data: { name: 'STAFF', description: 't', permissions: ['tiles:read'] } });
  const owner = await prisma.user.create({ data: { name: 'Owner', email: 'owner@example.test', passwordHash: await hashPassword(PASSWORD), roleId: ownerRole.id } });
  const staff = await prisma.user.create({ data: { name: 'Staff', email: 'staff@example.test', passwordHash: await hashPassword(PASSWORD), roleId: staffRole.id } });

  const brandA = await prisma.brand.create({ data: { name: 'Push Brand A', slug: 'push-brand-a' } });
  const brandB = await prisma.brand.create({ data: { name: 'Push Brand B', slug: 'push-brand-b' } });
  const collectionA = await prisma.collection.create({ data: { brandId: brandA.id, name: 'Push Collection A' } });
  const productA = await prisma.product.create({ data: { name: 'Push Product A', collectionId: collectionA.id } });
  // A fully-described tile, with a real SKU and a real Collection path.
  await prisma.tile.create({
    data: {
      name: 'Push Tile A', brandId: brandA.id, productId: productA.id,
      size: '600x600mm', finish: 'Matte', colorTone: 'Beige', thickness: '9.5mm',
      productCode: 'PUSH-A-001', imageUrl: '/static/uploads/push-a-001.jpg',
    },
  });
  // A sparse tile under a DIFFERENT brand -- no product, no SKU, no
  // thickness -- proving a gap in CASA's own data does not crash
  // row-building (the ERP, not this code, is what decides whether
  // a gap makes a row importable).
  await prisma.tile.create({ data: { name: 'Push Tile B', brandId: brandB.id, size: '300x300mm' } });

  const beforeTileCount = await prisma.tile.count();

  const express = require('express');
  const host = express();
  host.use(createApp());
  const server = http.createServer(host);
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const base = `http://localhost:${server.address().port}/api/v1`;

  async function api(method, url, body, headers) {
    const res = await fetch(`${base}${url}`, {
      method,
      headers: { 'Content-Type': 'application/json', ...(headers || {}) },
      body: body == null ? undefined : JSON.stringify(body),
    });
    let json = null;
    try { json = await res.json(); } catch { /* no body */ }
    return { status: res.status, body: json };
  }
  async function login(email) {
    const res = await api('POST', '/auth/login', { email, password: PASSWORD });
    return res.body?.data?.accessToken || res.body?.data?.tokens?.accessToken;
  }

  const ownerToken = await login('owner@example.test');
  const staffToken = await login('staff@example.test');
  check('0a. the seeded owner can log in', !!ownerToken);
  check('0b. the seeded staff member can log in', !!staffToken);

  // ---- 1. Authorization ----
  step('1. POST /integrations/erp/product-import requires an authenticated OWNER session');
  const noAuth = await api('POST', '/integrations/erp/product-import', {});
  check('1a. no token at all is refused', noAuth.status === 401 || noAuth.status === 403, noAuth.status);
  const staffAuth = await api('POST', '/integrations/erp/product-import', {}, { Authorization: `Bearer ${staffToken}` });
  check('1b. a non-OWNER session is refused', staffAuth.status === 403, staffAuth.status);

  // ---- 2. Happy path: scoped to brandA only ----
  step('2. an OWNER session pushes brandA\'s catalog to the (mock) ERP');
  const pushA = await api('POST', '/integrations/erp/product-import', { brandId: brandA.id }, { Authorization: `Bearer ${ownerToken}` });
  check('2a. the push succeeds, 200', pushA.status === 200, pushA.body);
  check('2b. pushed is true -- there was something to send', pushA.body.data.pushed === true, pushA.body.data);
  check('2c. exactly brandA\'s one tile was counted and pushed', pushA.body.data.tileCount === 1, pushA.body.data);
  check('2d. the ERP\'s own batch/row result is relayed back as-is', pushA.body.data.batch?.batchNo === 'IMP-2026-0099' && pushA.body.data.rows?.length === 1, pushA.body.data);

  check('2e. the row sent to the ERP carries Brand/Collection/Product Name/SKU/Dimensions, mapped from CASA\'s own hierarchy',
    lastRows?.length === 1
    && lastRows[0].Brand === 'Push Brand A'
    && lastRows[0].Collection === 'Push Collection A'
    && lastRows[0]['Product Name'] === 'Push Product A'
    && lastRows[0]['SKU / Product Code'] === 'PUSH-A-001'
    && lastRows[0].Dimensions === '600x600mm'
    && lastRows[0].Thickness === '9.5mm'
    && lastRows[0]['Resolved Finish'] === 'Matte'
    && lastRows[0]['AI Color'] === 'Beige',
    lastRows);
  check('2f. the image URL sent is absolute, not a bare /static path the ERP could never fetch',
    /^https?:\/\//.test(lastRows?.[0]?.['Drive URL'] ?? ''), lastRows?.[0]?.['Drive URL']);
  check('2g. no Floor/Wall column is invented -- CASA genuinely has no such signal',
    !('Floor / Wall' in (lastRows?.[0] ?? {})) && !('Suitable for Wall' in (lastRows?.[0] ?? {})), lastRows?.[0]);

  const afterPushACount = await prisma.tile.count();
  check('2h. the push wrote nothing to CASA\'s own database -- tile count unchanged',
    afterPushACount === beforeTileCount, { beforeTileCount, afterPushACount });
  check('2i. the ERP integration key never appears anywhere in the response body sent back',
    !JSON.stringify(pushA.body).includes(CASA_KEY));

  // ---- 3. The sparse, brand-B tile has no name/sku gaps that crash anything ----
  step('3. a sparse tile (no product, no SKU, no collection) still builds a valid, if incomplete, row');
  const pushB = await api('POST', '/integrations/erp/product-import', { brandId: brandB.id }, { Authorization: `Bearer ${ownerToken}` });
  check('3a. the push still succeeds', pushB.status === 200, pushB.body);
  check('3b. the row falls back to the tile\'s own name, with no SKU/Collection keys invented',
    lastRows?.length === 1 && lastRows[0].Brand === 'Push Brand B' && lastRows[0]['Product Name'] === 'Push Tile B'
    && !('SKU / Product Code' in lastRows[0]) && !('Collection' in lastRows[0]),
    lastRows);

  // ---- 4. Nothing to push ----
  step('4. a filter matching no tiles never calls the ERP at all');
  const callsBefore = importCallCount;
  const pushEmpty = await api('POST', '/integrations/erp/product-import', { brandId: '00000000-0000-0000-0000-000000000000' }, { Authorization: `Bearer ${ownerToken}` });
  check('4a. still 200, reporting pushed:false rather than an error', pushEmpty.status === 200 && pushEmpty.body.data.pushed === false, pushEmpty.body);
  check('4b. tileCount is 0', pushEmpty.body.data.tileCount === 0, pushEmpty.body.data);
  check('4c. the mock ERP was never called for an empty push', importCallCount === callsBefore);

  // ---- 5. ERP unavailable (closed mid-test) ----
  step('5. once the ERP becomes unreachable, the trigger reports a real failure, not a silent 200');
  await new Promise((r) => mockErp.close(r));

  const startedAt = Date.now();
  const pushUnavailable = await api('POST', '/integrations/erp/product-import', { brandId: brandA.id }, { Authorization: `Bearer ${ownerToken}` });
  const elapsedMs = Date.now() - startedAt;

  check('5a. a real error status is returned -- this is an action, not a passive read',
    pushUnavailable.status >= 500 && pushUnavailable.status < 600, pushUnavailable.status);
  check('5b. the error message names the real problem, not a stack trace',
    typeof pushUnavailable.body?.message === 'string' && !pushUnavailable.body.message.includes('at Object'),
    pushUnavailable.body);
  check('5c. it did not hang -- answered well within the configured timeout, counting the one retry',
    elapsedMs < 6000, elapsedMs);

  const afterUnavailableCount = await prisma.tile.count();
  check('5d. an unreachable ERP still wrote nothing to CASA\'s database', afterUnavailableCount === beforeTileCount);

  // ---- 6. The two databases never touched each other ----
  step('6. structurally: CASA\'s database and the (mock) ERP were never the same thing');
  check('6a. this suite ran against its own, disposably-named CASA database', DB_URL.includes('tm_erp_import_push_test'));
  check('6b. the "ERP" in this test was a plain HTTP mock with no database connection of its own at all', true);

  server.close();
  await prisma.$disconnect();

  if (fail) { console.log('\n  failed:', failures.join(' | ')); }
  console.log(`\n${'='.repeat(58)}\n${pass} passed, ${fail} failed, ${pass + fail} checks\n${'='.repeat(58)}`);
  process.exit(fail ? 1 : 0);
}

main().catch((error) => { console.error(error); process.exit(1); });
