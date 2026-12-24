/**
 * Floor Plan 3D.
 *
 *   public (the link an architect receives)
 *     GET  /floor-plans/public/:token              layout + tiles, published only
 *     GET  /floor-plans/public/:token/tiles/:id    a tile picture used by that plan
 *
 *   studio (signed in)
 *     POST   /floor-plans            upload drawings, read them, suggest tiles
 *     GET    /floor-plans            list
 *     GET    /floor-plans/tiles      search the catalog to swap a tile
 *     GET    /floor-plans/:id        one plan, with its drawings
 *     PATCH  /floor-plans/:id        save corrections / publish
 *     DELETE /floor-plans/:id
 */

import { Router, Request, Response } from 'express';
import { Prisma } from '@prisma/client';
import { z } from 'zod';
import { prisma } from '@db/connection';
import { authenticate } from '@middlewares/auth';
import { catchAsync } from '@utils/catchAsync';
import { AppError } from '@utils/AppError';
import * as floorPlan from '@services/floorPlan.service';

const router = Router();

/** Vercel refuses a request body over 4.5 MB, so this stays under it. */
const MAX_BASE64_TOTAL = 4_300_000;

const createSchema = z.object({
  title: z.string().trim().min(1).max(120),
  clientName: z.string().trim().max(120).optional(),
  files: z.array(z.object({
    name: z.string().max(200),
    mimeType: z.enum(['image/jpeg', 'image/png', 'image/webp', 'application/pdf']),
    data: z.string().min(1).regex(/^[A-Za-z0-9+/=]+$/),
  })).min(1).max(4),
});

const updateSchema = z.object({
  title: z.string().trim().min(1).max(120).optional(),
  clientName: z.string().trim().max(120).optional(),
  layout: z.unknown().optional(),
  published: z.boolean().optional(),
});

function parse<T>(schema: z.ZodType<T>, body: unknown): T {
  const result = schema.safeParse(body);
  if (!result.success) {
    const first = result.error.issues[0];
    throw AppError.badRequest(`${first.path.join('.') || 'request'}: ${first.message}`);
  }
  return result.data;
}

const json = (value: unknown) => value as Prisma.InputJsonValue;
const layoutOf = (row: { layout: unknown }) => floorPlan.normaliseLayout(row.layout);

async function findPlan(id: string) {
  const row = await prisma.floorPlan.findUnique({ where: { id } });
  if (!row) throw AppError.notFound('Floor plan not found');
  return row;
}

async function detail(row: Awaited<ReturnType<typeof findPlan>>) {
  const layout = layoutOf(row);
  return { ...row, layout, tiles: await floorPlan.tilesFor(layout) };
}

// ---- public -------------------------------------------------------------

router.get('/public/:token', catchAsync(async (req: Request, res: Response) => {
  const row = await prisma.floorPlan.findUnique({ where: { token: String(req.params.token) } });
  if (!row || !row.published) throw AppError.notFound('This link is not available.');
  const layout = layoutOf(row);
  res.json({
    success: true,
    data: {
      title: row.title,
      clientName: row.clientName,
      layout,
      tiles: await floorPlan.tilesFor(layout),
    },
  });
}));

// Not gated on `published`, so the studio can preview before sharing; the
// token is still required, and only this plan's own tiles are served.
router.get('/public/:token/tiles/:tileId', catchAsync(async (req: Request, res: Response) => {
  const row = await prisma.floorPlan.findUnique({
    where: { token: String(req.params.token) },
    select: { layout: true },
  });
  const tileId = String(req.params.tileId);
  if (!row || !floorPlan.tileIdsIn(layoutOf(row)).includes(tileId)) throw AppError.notFound('Picture not found');

  const tile = await prisma.tile.findUnique({ where: { id: tileId }, select: { imageUrl: true } });
  const image = tile?.imageUrl ? await floorPlan.readTileImage(tile.imageUrl) : null;
  if (!image) throw AppError.notFound('Picture not found');

  res.setHeader('Cross-Origin-Resource-Policy', 'cross-origin');
  res.setHeader('Content-Type', image.mimeType.startsWith('image/') ? image.mimeType : 'image/jpeg');
  res.setHeader('Cache-Control', 'public, max-age=86400');
  res.status(200).end(image.bytes);
}));

// ---- studio -------------------------------------------------------------

router.use(authenticate);

router.post('/', catchAsync(async (req: Request, res: Response) => {
  const body = parse(createSchema, req.body);
  const files = body.files as floorPlan.PlanFile[];
  if (files.reduce((sum, f) => sum + f.data.length, 0) > MAX_BASE64_TOTAL) {
    throw AppError.badRequest('These files are too large together. Keep them under about 3 MB.');
  }
  const layout = await floorPlan.suggestTiles(await floorPlan.analysePlan(files));
  const row = await prisma.floorPlan.create({
    data: {
      token: floorPlan.newToken(),
      title: body.title,
      clientName: body.clientName || null,
      files: json(files),
      layout: json(layout),
      createdById: req.user!.id,
    },
  });
  res.status(201).json({ success: true, data: await detail(row) });
}));

router.get('/', catchAsync(async (_req: Request, res: Response) => {
  const rows = await prisma.floorPlan.findMany({
    orderBy: { createdAt: 'desc' },
    take: 100,
    select: { id: true, token: true, title: true, clientName: true, published: true, createdAt: true, layout: true },
  });
  res.json({
    success: true,
    data: rows.map(({ layout, ...row }) => ({
      ...row,
      spaces: floorPlan.normaliseLayout(layout).floors.reduce((n, f) => n + f.rooms.length, 0),
    })),
  });
}));

router.get('/tiles', catchAsync(async (req: Request, res: Response) => {
  res.json({ success: true, data: await floorPlan.searchTiles(String(req.query.search ?? '')) });
}));

router.get('/:id', catchAsync(async (req: Request, res: Response) => {
  res.json({ success: true, data: await detail(await findPlan(String(req.params.id))) });
}));

router.patch('/:id', catchAsync(async (req: Request, res: Response) => {
  const body = parse(updateSchema, req.body);
  const existing = await findPlan(String(req.params.id));
  let layout: floorPlan.Layout | undefined;
  if (body.layout !== undefined) {
    layout = floorPlan.normaliseLayout(body.layout);
    if (layout.floors.length === 0) throw AppError.badRequest('A plan needs at least one space.');
    // Spaces the studio added have no tiles yet.
    layout = await floorPlan.suggestTiles(layout);
  }
  const row = await prisma.floorPlan.update({
    where: { id: existing.id },
    data: {
      title: body.title,
      clientName: body.clientName,
      published: body.published,
      ...(layout ? { layout: json(layout) } : {}),
    },
  });
  res.json({ success: true, data: await detail(row) });
}));

router.delete('/:id', catchAsync(async (req: Request, res: Response) => {
  const existing = await findPlan(String(req.params.id));
  await prisma.floorPlan.delete({ where: { id: existing.id } });
  res.json({ success: true });
}));

export default router;
