/**
 * What every AI call cost.
 *
 * Rates are the studio's to edit (AI Control -> Usage): the defaults are
 * approximations and the provider changes its prices.
 */

import { prisma } from '@db/connection';
import { logger } from '@utils/logger';

export interface ModelRate {
  /** USD per million tokens. */
  input: number;
  output: number;
  /** USD per generated picture. */
  image: number;
}

export interface Rates {
  usdInr: number;
  /** Matched against the model name, first hit wins; "default" last. */
  models: Record<string, ModelRate>;
}

export const DEFAULT_RATES: Rates = {
  usdInr: 85,
  models: {
    'flash-lite': { input: 0.1, output: 0.4, image: 0.035 },
    image: { input: 0.3, output: 2.5, image: 0.067 },
    pro: { input: 2, output: 12, image: 0.134 },
    default: { input: 0.3, output: 2.5, image: 0.067 },
  },
};

const RATES_KEY = 'ai.rates';

export async function getRates(): Promise<Rates> {
  try {
    const row = await prisma.setting.findUnique({ where: { key: RATES_KEY } });
    const value = row?.value as unknown as Rates | undefined;
    if (value?.usdInr && value.models?.default) return value;
  } catch {
    // The defaults are good enough to carry on with.
  }
  return DEFAULT_RATES;
}

export async function saveRates(rates: Rates): Promise<void> {
  const value = rates as unknown as object;
  await prisma.setting.upsert({
    where: { key: RATES_KEY },
    create: { key: RATES_KEY, value, category: 'ai' },
    update: { value },
  });
}

export function costInr(rates: Rates, model: string, input: number, output: number, images: number): number {
  const name = model.toLowerCase();
  const key = Object.keys(rates.models).find((k) => k !== 'default' && name.includes(k));
  const rate = rates.models[key ?? 'default'];
  const usd = (input * rate.input + output * rate.output) / 1_000_000 + images * rate.image;
  return Math.round(usd * rates.usdInr * 10_000) / 10_000;
}

/** Never throws: losing a usage row must not lose the work that was paid for. */
export async function recordUsage(call: {
  feature: string;
  detail?: string;
  model: string;
  inputTokens?: number;
  outputTokens?: number;
  images?: number;
  estimated?: boolean;
  userId?: string;
}): Promise<void> {
  try {
    const inputTokens = call.inputTokens ?? 0;
    const outputTokens = call.outputTokens ?? 0;
    const images = call.images ?? 0;
    await prisma.aiUsage.create({
      data: {
        feature: call.feature,
        detail: call.detail?.slice(0, 200),
        model: call.model,
        inputTokens,
        outputTokens,
        images,
        estimated: call.estimated ?? false,
        userId: call.userId,
        costInr: costInr(await getRates(), call.model, inputTokens, outputTokens, images),
      },
    });
  } catch (error) {
    logger.warn(`AI usage was not recorded: ${(error as Error).message.split('\n').pop()}`);
  }
}

export async function usageReport(days: number) {
  const since = new Date(Date.now() - days * 24 * 60 * 60 * 1000);
  const where = { createdAt: { gte: since } };
  const [total, byFeature, recent] = await Promise.all([
    prisma.aiUsage.aggregate({ where, _sum: { costInr: true }, _count: true }),
    prisma.aiUsage.groupBy({ by: ['feature'], where, _sum: { costInr: true }, _count: true }),
    prisma.aiUsage.findMany({ where, orderBy: { createdAt: 'desc' }, take: 200 }),
  ]);
  const users = await prisma.user.findMany({
    where: { id: { in: recent.map((r) => r.userId).filter((v): v is string => !!v) } },
    select: { id: true, name: true },
  });
  const names = new Map(users.map((u) => [u.id, u.name]));
  return {
    totalInr: Number(total._sum.costInr ?? 0),
    calls: total._count,
    byFeature: byFeature
      .map((f) => ({ feature: f.feature, calls: f._count, costInr: Number(f._sum.costInr ?? 0) }))
      .sort((a, b) => b.costInr - a.costInr),
    recent: recent.map((r) => ({ ...r, costInr: Number(r.costInr), user: r.userId ? names.get(r.userId) ?? null : null })),
  };
}
