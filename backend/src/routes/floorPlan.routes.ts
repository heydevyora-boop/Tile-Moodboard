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
 *     GET    /floor-plans/tiles/pictures   small pictures of catalog tiles
 *     GET    /floor-plans/:id        one plan, with its drawings
 *     PATCH  /floor-plans/:id        save corrections / publish
 *     POST   /floor-plans/:id/recheck   the AI corrects its own first reading
 *     POST   /floor-plans/:id/similar   find more of one marked element
 *     POST   /floor-plans/:id/ai-tiles  the AI lays the tiles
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
    width: z.number().positive().optional(),
    height: z.number().positive().optional(),
  })).min(1).max(4),
  /** The studio marks the spaces itself: no AI call. */
  manual: z.boolean().optional(),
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

/** Photo renders and link requests are extras: without their tables the plan itself must still open. */
async function extras<T>(query: Promise<T[]>): Promise<T[]> {
  try {
    return await query;
  } catch (err) {
    if ((err as { code?: string }).code === 'P2021') return [];
    throw err;
  }
}

async function detail(row: Awaited<ReturnType<typeof findPlan>>) {
  const layout = layoutOf(row);
  const [tiles, renders, requests] = await Promise.all([
    floorPlan.tilesFor(layout),
    extras(prisma.floorPlanRender.findMany({ where: { planId: row.id }, select: { id: true, roomId: true }, orderBy: { createdAt: 'desc' } })),
    extras(prisma.floorPlanRequest.findMany({ where: { planId: row.id }, orderBy: { createdAt: 'desc' } })),
  ]);
  return { ...row, layout, tiles, renders, requests };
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
      renders: await extras(prisma.floorPlanRender.findMany({
        where: { planId: row.id }, select: { id: true, roomId: true }, orderBy: { createdAt: 'desc' },
      })),
    },
  });
}));

/** A change asked for by whoever holds the link. */
router.post('/public/:token/requests', catchAsync(async (req: Request, res: Response) => {
  const body = parse(z.object({
    roomName: z.string().trim().max(80).optional(),
    name: z.string().trim().max(80).optional(),
    message: z.string().trim().min(3).max(1000),
  }), req.body);
  const row = await prisma.floorPlan.findUnique({
    where: { token: String(req.params.token) },
    select: { id: true, published: true, _count: { select: { requests: true } } },
  });
  if (!row || !row.published) throw AppError.notFound('This link is not available.');
  if (row._count.requests >= 200) throw AppError.badRequest('Too many requests on this plan. Please call the studio.');
  await prisma.floorPlanRequest.create({
    data: { planId: row.id, roomName: body.roomName, name: body.name, message: body.message },
  });
  res.status(201).json({ success: true });
}));

router.get('/public/:token/renders/:id', catchAsync(async (req: Request, res: Response) => {
  const render = await prisma.floorPlanRender.findFirst({
    where: { id: String(req.params.id), plan: { token: String(req.params.token) } },
  });
  if (!render) throw AppError.notFound('Picture not found');
  res.setHeader('Cross-Origin-Resource-Policy', 'cross-origin');
  res.setHeader('Content-Type', render.mimeType);
  res.setHeader('Cache-Control', 'public, max-age=86400');
  res.status(200).end(Buffer.from(render.data, 'base64'));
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
  const image = await floorPlan.tilePicture(tile?.imageUrl);
  if (typeof image === 'string') throw AppError.notFound(image);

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
  // Tiles are chosen later, after the studio has checked the markup.
  const layout = body.manual ? floorPlan.blankLayout(files) : await floorPlan.analysePlan(files, req.user!.id, body.title);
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
  const q = (name: string) => (typeof req.query[name] === 'string' ? (req.query[name] as string).slice(0, 80) : undefined);
  res.json({
    success: true,
    data: await floorPlan.searchTiles({ search: q('search'), brand: q('brand'), size: q('size'), category: q('category') }),
  });
}));

/** Small pictures of any catalog tiles: ones being looked at are in no plan yet. */
router.get('/tiles/pictures', catchAsync(async (req: Request, res: Response) => {
  const ids = String(req.query.ids ?? '').split(',').filter(Boolean).slice(0, 12);
  const data = await floorPlan.smallPictures(ids);
  res.setHeader('Cache-Control', Object.values(data).every((p) => p.src) ? 'private, max-age=86400' : 'no-store');
  res.json({ success: true, data });
}));

router.get('/facets', catchAsync(async (_req: Request, res: Response) => {
  res.json({ success: true, data: await floorPlan.tileFacets() });
}));

const base64 = (max: number) => z.string().min(1).max(max).regex(/^[A-Za-z0-9+/=]+$/);

/** The AI checks its own reading, drawn over the plan by the browser. Only ever asked right after the reading. */
router.post('/:id/recheck', catchAsync(async (req: Request, res: Response) => {
  const { overlays } = parse(z.object({ overlays: z.array(base64(4_000_000)).min(1).max(6) }), req.body);
  const existing = await findPlan(String(req.params.id));
  const files = existing.files as unknown as floorPlan.PlanFile[];
  const layout = await floorPlan.recheckPlan(
    files, layoutOf(existing), overlays.map((data) => ({ name: 'overlay', mimeType: 'image/jpeg', data })), req.user!.id, existing.title,
  );
  const row = await prisma.floorPlan.update({ where: { id: existing.id }, data: { layout: json(layout) } });
  res.json({ success: true, data: await detail(row) });
}));

/** Everything on one page that looks like the one thing marked. Nothing is saved here. */
router.post('/:id/similar', catchAsync(async (req: Request, res: Response) => {
  const share = z.number().min(0).max(1);
  const { page, sample, ...like } = parse(z.object({
    page: z.number().int().min(0).max(3),
    kind: z.enum(floorPlan.SIMILAR_KINDS),
    label: z.string().trim().min(1).max(120),
    box: z.object({ x: share, y: share, w: share, h: share }),
    sample: base64(2_000_000).optional(),
  }), req.body);
  const existing = await findPlan(String(req.params.id));
  const file = (existing.files as unknown as floorPlan.PlanFile[])[page];
  if (!file) throw AppError.notFound('This page of the plan was not found.');
  res.json({ success: true, data: await floorPlan.findSimilar(file, like, sample, req.user!.id, existing.title) });
}));

router.post('/:id/ai-tiles', catchAsync(async (req: Request, res: Response) => {
  const words = z.array(z.string().trim().min(1).max(40)).max(3).default([]);
  const whole = parse(z.object({ themes: words, colours: words }), req.body ?? {});
  const existing = await findPlan(String(req.params.id));
  const layout = await floorPlan.chooseTiles(layoutOf(existing), { themes: whole.themes ?? [], colours: whole.colours ?? [] }, req.user!.id, existing.title);
  const row = await prisma.floorPlan.update({ where: { id: existing.id }, data: { layout: json(layout) } });
  res.json({ success: true, data: await detail(row) });
}));

router.post('/:id/renders', catchAsync(async (req: Request, res: Response) => {
  const body = parse(z.object({
    roomId: z.string().max(40),
    snapshot: z.string().max(4_000_000).regex(/^[A-Za-z0-9+/=]+$/),
  }), req.body);
  const existing = await findPlan(String(req.params.id));
  const room = layoutOf(existing).floors.flatMap((f) => f.rooms).find((r) => r.id === body.roomId);
  if (!room) throw AppError.notFound('Space not found. Save the plan first.');
  const picture = await floorPlan.photoRender(room, body.snapshot, req.user!.id, existing.title);
  // One picture per space: a new one replaces the old.
  await prisma.$transaction([
    prisma.floorPlanRender.deleteMany({ where: { planId: existing.id, roomId: room.id } }),
    prisma.floorPlanRender.create({ data: { planId: existing.id, roomId: room.id, mimeType: picture.mimeType, data: picture.data } }),
  ]);
  res.status(201).json({ success: true, data: await detail(existing) });
}));

router.patch('/:id/requests/:requestId', catchAsync(async (req: Request, res: Response) => {
  const { done } = parse(z.object({ done: z.boolean() }), req.body);
  await prisma.floorPlanRequest.updateMany({
    where: { id: String(req.params.requestId), planId: String(req.params.id) },
    data: { done },
  });
  res.json({ success: true, data: await detail(await findPlan(String(req.params.id))) });
}));

router.get('/:id', catchAsync(async (req: Request, res: Response) => {
  res.json({ success: true, data: await detail(await findPlan(String(req.params.id))) });
}));

router.patch('/:id', catchAsync(async (req: Request, res: Response) => {
  const body = parse(updateSchema, req.body);
  const existing = await findPlan(String(req.params.id));
  let layout: floorPlan.Layout | undefined;
  if (body.layout !== undefined) {
    layout = floorPlan.normaliseLayout(body.layout, 'user');
    if (layout.floors.length === 0) throw AppError.badRequest('A plan needs at least one floor.');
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
