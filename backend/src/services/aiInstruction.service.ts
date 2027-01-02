/**
 * The studio's own instructions to the AI, with reference pictures and
 * videos. Each reference is looked at once, when it is attached, and the
 * notes taken from it travel with every later prompt -- sending a video
 * with every call would be slow and would be paid for every time.
 */

import { prisma } from '@db/connection';
import { AppError } from '@utils/AppError';
import { geminiClient } from '@services/gemini.service';
import { STANDING_INSTRUCTIONS } from '@services/floorPlanInstructions';

export const MAX_REFERENCE_BYTES = 15 * 1024 * 1024;
export const REFERENCE_TYPES = ['image/jpeg', 'image/png', 'image/webp', 'video/mp4', 'video/quicktime', 'video/webm'];

async function bytesOf(referenceId: string): Promise<Buffer> {
  const chunks = await prisma.aiReferenceChunk.findMany({ where: { referenceId }, orderBy: { index: 'asc' } });
  return Buffer.concat(chunks.map((c) => Buffer.from(c.data, 'base64')));
}

export async function readReference(id: string, userId?: string) {
  const reference = await prisma.aiReference.findUnique({ where: { id } });
  if (!reference) throw AppError.notFound('Reference not found');
  const data = await bytesOf(id);
  if (data.length !== reference.size) throw AppError.badRequest('The upload is incomplete. Attach the file again.');

  let notes = reference.notes;
  try {
    const result = await geminiClient.generateContent(
      'This is a reference an interior and tile studio attached to guide its designs. '
      + 'Describe, in under 120 words, what a designer should copy from it: colours, materials, '
      + 'tile sizes and laying patterns, style, lighting and camera feel. Plain text.',
      {
        images: [{ mimeType: reference.mimeType, data: data.toString('base64') }],
        temperature: 0.2,
        feature: 'Reference reading (AI Control)',
        detail: reference.name,
        userId,
        timeoutMs: 55_000,
        maxRetries: 0,
      },
    );
    notes = result.text.trim().slice(0, 1500);
  } catch (error) {
    // The file is kept; the studio can write the note or read it again.
    notes = notes ?? `(Not read yet: ${(error as Error).message.slice(0, 160)})`;
  }
  return prisma.aiReference.update({ where: { id }, data: { notes, ready: true } });
}

/** The standing instruction, the studio's own and its reference notes for these keys, as one prompt block. */
export async function instructionsFor(keys: string[]): Promise<string> {
  const [texts, references] = await Promise.all([
    prisma.aiInstruction.findMany({ where: { key: { in: keys } } }),
    prisma.aiReference.findMany({ where: { key: { in: keys }, ready: true }, take: 30, orderBy: { createdAt: 'desc' } }),
  ]).catch(() => [[], []] as [{ key: string; text: string }[], { key: string; name: string; notes: string | null }[]]);
  return keys.map((key) => {
    const lines = [
      STANDING_INSTRUCTIONS[key],
      texts.find((t) => t.key === key)?.text.trim(),
      ...references.filter((r) => r.key === key && r.notes && !r.notes.startsWith('(Not read'))
        .map((r) => `Reference "${r.name}": ${r.notes}`),
    ].filter(Boolean);
    return lines.length ? `[${key}]\n${lines.join('\n')}` : '';
  }).filter(Boolean).join('\n\n');
}

/** Up to `limit` reference pictures themselves, for the image model. */
export async function referenceImagesFor(keys: string[], limit: number) {
  try {
    const rows = await prisma.aiReference.findMany({
      where: { key: { in: keys }, ready: true, mimeType: { startsWith: 'image/' }, size: { lte: 3 * 1024 * 1024 } },
      orderBy: { createdAt: 'desc' },
      take: limit,
    });
    return Promise.all(rows.map(async (r) => ({ mimeType: r.mimeType, data: (await bytesOf(r.id)).toString('base64') })));
  } catch {
    return [];
  }
}
