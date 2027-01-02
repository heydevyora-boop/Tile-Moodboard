/**
 * AI Control (Owner and Admin): what the AI has cost, and what it is told.
 */

import { Router, Request, Response } from 'express';
import { z } from 'zod';
import { prisma } from '@db/connection';
import { authenticate, authorize } from '@middlewares/auth';
import { catchAsync } from '@utils/catchAsync';
import { AppError } from '@utils/AppError';
import * as usage from '@services/aiUsage.service';
import * as instructions from '@services/aiInstruction.service';
import { STANDING_INSTRUCTIONS } from '@services/floorPlanInstructions';

const router = Router();
router.use(authenticate, authorize('OWNER', 'ADMIN'));

const keySchema = z.string().regex(/^[a-z]+(\.[a-z_]+)+$/).max(60);

function parse<T>(schema: z.ZodType<T>, value: unknown): T {
  const result = schema.safeParse(value);
  if (!result.success) throw AppError.badRequest(`${result.error.issues[0].path.join('.') || 'value'}: ${result.error.issues[0].message}`);
  return result.data;
}

router.get('/usage', catchAsync(async (req: Request, res: Response) => {
  const days = Math.min(365, Math.max(1, Number(req.query.days) || 30));
  res.json({ success: true, data: { ...(await usage.usageReport(days)), rates: await usage.getRates() } });
}));

const rate = z.object({ input: z.number().min(0), output: z.number().min(0), image: z.number().min(0) });
router.put('/rates', catchAsync(async (req: Request, res: Response) => {
  const body = parse(z.object({ usdInr: z.number().positive(), models: z.record(rate) }), req.body);
  if (!body.models.default) throw AppError.badRequest('A "default" rate is needed');
  await usage.saveRates(body as usage.Rates);
  res.json({ success: true, data: body });
}));

router.get('/instructions', catchAsync(async (_req: Request, res: Response) => {
  const [texts, references] = await Promise.all([
    prisma.aiInstruction.findMany(),
    prisma.aiReference.findMany({ orderBy: { createdAt: 'asc' } }),
  ]);
  res.json({ success: true, data: { texts, references, standing: STANDING_INSTRUCTIONS } });
}));

router.put('/instructions/:key', catchAsync(async (req: Request, res: Response) => {
  const key = parse(keySchema, req.params.key);
  const { text } = parse(z.object({ text: z.string().max(8000) }), req.body);
  const row = await prisma.aiInstruction.upsert({ where: { key }, create: { key, text }, update: { text } });
  res.json({ success: true, data: row });
}));

router.post('/references', catchAsync(async (req: Request, res: Response) => {
  const body = parse(z.object({
    key: keySchema,
    name: z.string().min(1).max(200),
    mimeType: z.string().refine((t) => instructions.REFERENCE_TYPES.includes(t), 'Attach a JPG, PNG, WEBP, MP4, MOV or WEBM file'),
    size: z.number().int().positive().max(instructions.MAX_REFERENCE_BYTES, 'Files up to 15 MB'),
  }), req.body);
  const row = await prisma.aiReference.create({
    data: { key: body.key, name: body.name, mimeType: body.mimeType, size: body.size },
  });
  res.status(201).json({ success: true, data: row });
}));

router.put('/references/:id/chunks/:index', catchAsync(async (req: Request, res: Response) => {
  const index = parse(z.coerce.number().int().min(0).max(20), req.params.index);
  const { data } = parse(z.object({ data: z.string().max(4_200_000).regex(/^[A-Za-z0-9+/=]+$/) }), req.body);
  const referenceId = String(req.params.id);
  await prisma.aiReferenceChunk.upsert({
    where: { referenceId_index: { referenceId, index } },
    create: { referenceId, index, data },
    update: { data },
  });
  res.json({ success: true });
}));

/** Called when the upload finishes, and again to re-read. */
router.post('/references/:id/read', catchAsync(async (req: Request, res: Response) => {
  res.json({ success: true, data: await instructions.readReference(String(req.params.id), req.user!.id) });
}));

router.patch('/references/:id', catchAsync(async (req: Request, res: Response) => {
  const { notes } = parse(z.object({ notes: z.string().max(1500) }), req.body);
  res.json({ success: true, data: await prisma.aiReference.update({ where: { id: String(req.params.id) }, data: { notes } }) });
}));

router.delete('/references/:id', catchAsync(async (req: Request, res: Response) => {
  await prisma.aiReference.deleteMany({ where: { id: String(req.params.id) } });
  res.json({ success: true });
}));

export default router;
