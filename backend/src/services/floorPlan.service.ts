/**
 * FLOOR PLAN 3D.
 *
 * An architect's drawing goes to Gemini, which returns the spaces in it
 * as rectangles measured in metres. Each space is then offered tiles
 * from the extracted catalog, and the browser builds the 3D from that
 * layout -- see frontend/assets/floorplan-3d.js.
 *
 * The model's answer is never trusted as it arrives: everything passes
 * through normaliseLayout, which is also what validates the studio's
 * own corrections before they are saved.
 */

import crypto from 'crypto';
import fs from 'fs';
import path from 'path';
import { prisma } from '@db/connection';
import { config } from '@config/index';
import { AppError } from '@utils/AppError';
import { isRealImageBuffer } from '@utils/fileSignature';
import { geminiClient } from '@services/gemini.service';
import { fetchReferenceImage } from '@services/libraryMatch.service';
import { googleDriveClient } from '@services/googleDrive.service';
import { driveFileIdFromUrl } from '@services/referenceImages.service';

export const ROOM_TYPES = [
  'living', 'dining', 'bedroom', 'kitchen', 'bathroom', 'powder', 'vanity',
  'balcony', 'parking', 'staircase', 'passage', 'study', 'pooja', 'utility', 'other',
] as const;
export type RoomType = (typeof ROOM_TYPES)[number];

const SIDES = ['north', 'south', 'east', 'west'] as const;
type Side = (typeof SIDES)[number];

export interface Opening {
  wall: Side;
  /** Centre of the opening along that wall, 0..1. */
  at: number;
  width: number;
}

export interface Room {
  id: string;
  name: string;
  type: RoomType;
  /** Top-left corner and size on the plan, metres. */
  x: number;
  y: number;
  w: number;
  d: number;
  doors: Opening[];
  windows: Opening[];
  floorTileId: string | null;
  wallTileId: string | null;
  floorOptions: string[];
  wallOptions: string[];
}

export interface Layout {
  floors: Array<{ name: string; rooms: Room[] }>;
}

export interface PlanFile {
  name: string;
  mimeType: string;
  data: string;
}

const MAX_FLOORS = 6;
const MAX_ROOMS_PER_FLOOR = 40;
const OPTIONS_PER_SURFACE = 4;

const READ_PLAN = `
You are reading an architect's or interior designer's FLOOR PLAN drawing(s). List every space drawn on it so a 3D model can be built.

Return ONLY JSON:
{"floors":[{"name":"Ground Floor","rooms":[{"name":"Master Bedroom","type":"bedroom","x":0,"y":0,"w":3.6,"d":4.2,
"doors":[{"wall":"south","at":0.5,"width":0.9}],"windows":[{"wall":"north","at":0.5,"width":1.5}]}]}]}

Rules:
- "type" is one of: ${ROOM_TYPES.join(', ')}. A washroom/toilet is "bathroom"; a veranda, terrace or sit-out is "balcony"; a porch or car space is "parking"; a wash-basin counter drawn as its own area is "vanity".
- x, y, w, d are METRES. x grows to the right of the drawing, y grows downwards; (0,0) is the top-left of that floor's outline. w is the left-right size, d the top-bottom size.
- Read the dimensions written on the drawing and convert feet/inches, mm or cm to metres. If none are written, estimate from doors (about 0.9 m wide) and furniture.
- Keep rooms where they are drawn, sharing edges with their neighbours and not overlapping. Use the closest rectangle for an irregular room.
- "north" is the top wall on the drawing, "south" the bottom, "west" the left, "east" the right. "at" is the centre of the opening along the wall from 0 (left or top end) to 1.
- One entry in "floors" per floor shown. Include only spaces really on the drawing; never invent one.
- If the drawing is not a floor plan, return {"floors":[]}.
`.trim();

function num(value: unknown, fallback: number, min: number, max: number): number {
  const n = Number(value);
  if (!Number.isFinite(n)) return fallback;
  return Math.round(Math.min(max, Math.max(min, n)) * 100) / 100;
}

function text(value: unknown, fallback: string): string {
  const s = String(value ?? '').replace(/\s+/g, ' ').trim().slice(0, 80);
  return s || fallback;
}

function openings(value: unknown): Opening[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter((o) => o && SIDES.includes((o as Opening).wall))
    .slice(0, 8)
    .map((o) => ({
      wall: (o as Opening).wall,
      at: num((o as Opening).at, 0.5, 0, 1),
      width: num((o as Opening).width, 0.9, 0.4, 6),
    }));
}

function ids(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string').slice(0, 12) : [];
}

export function normaliseLayout(raw: unknown): Layout {
  const floors = (raw as Layout | null)?.floors;
  if (!Array.isArray(floors)) return { floors: [] };
  let counter = 0;
  const seen = new Set<string>();

  return {
    floors: floors.slice(0, MAX_FLOORS).map((floor, f) => ({
      name: text(floor?.name, `Floor ${f + 1}`),
      rooms: (Array.isArray(floor?.rooms) ? floor.rooms : [])
        .filter((r) => r && typeof r === 'object')
        .slice(0, MAX_ROOMS_PER_FLOOR)
        .map((r) => {
          counter += 1;
          let id = typeof r.id === 'string' && /^[\w-]{1,40}$/.test(r.id) ? r.id : `r${counter}`;
          while (seen.has(id)) id = `${id}-${counter}`;
          seen.add(id);
          return {
            id,
            name: text(r.name, `Space ${counter}`),
            type: ROOM_TYPES.includes(r.type) ? r.type : 'other',
            x: num(r.x, 0, 0, 200),
            y: num(r.y, 0, 0, 200),
            w: num(r.w, 3, 0.5, 60),
            d: num(r.d, 3, 0.5, 60),
            doors: openings(r.doors),
            windows: openings(r.windows),
            floorTileId: typeof r.floorTileId === 'string' ? r.floorTileId : null,
            wallTileId: typeof r.wallTileId === 'string' ? r.wallTileId : null,
            floorOptions: ids(r.floorOptions),
            wallOptions: ids(r.wallOptions),
          };
        }),
    })).filter((floor) => floor.rooms.length > 0),
  };
}

export async function analysePlan(files: PlanFile[]): Promise<Layout> {
  const raw = await geminiClient.generateJSON<unknown>(READ_PLAN, {
    images: files.map((f) => ({ mimeType: f.mimeType, data: f.data })),
    temperature: 0.1,
    maxOutputTokens: 32768,
    // One long attempt: the serverless function ends at 60s, so a second
    // try could never finish.
    timeoutMs: 55_000,
    maxRetries: 0,
  });
  const layout = normaliseLayout(raw);
  if (layout.floors.length === 0) {
    throw AppError.badRequest('No rooms could be read from this file. Upload a clear floor plan drawing.');
  }
  return layout;
}

// ─────────────────────────────────────────────────────────────────────────
// Tile suggestions
// ─────────────────────────────────────────────────────────────────────────

/** Words a catalog's `bestRoom` might use for each kind of space. */
const ROOM_WORDS: Record<RoomType, string[]> = {
  living: ['living', 'drawing', 'hall', 'lounge'],
  dining: ['dining', 'living'],
  bedroom: ['bed'],
  kitchen: ['kitchen'],
  bathroom: ['bath', 'wash', 'toilet'],
  powder: ['powder', 'bath', 'wash'],
  vanity: ['vanity', 'powder', 'bath'],
  balcony: ['balcony', 'patio', 'terrace', 'outdoor', 'veranda'],
  parking: ['parking', 'outdoor', 'porch'],
  staircase: ['stair', 'living'],
  passage: ['passage', 'corridor', 'living'],
  study: ['study', 'office', 'bed'],
  pooja: ['pooja', 'temple'],
  utility: ['utility', 'kitchen', 'wash'],
  other: ['living'],
};

export interface TileSummary {
  id: string;
  name: string;
  size: string | null;
  finish: string | null;
  type: string;
  productCode: string | null;
  bestRoom: string | null;
  imageUrl: string | null;
  brand: string;
}

const TILE_SELECT = {
  id: true, name: true, size: true, finish: true, type: true,
  productCode: true, bestRoom: true, imageUrl: true,
  brand: { select: { name: true } },
} as const;

type TileRow = Omit<TileSummary, 'brand'> & { brand: { name: string } };
const summary = (t: TileRow): TileSummary => ({ ...t, brand: t.brand.name });

function rank(pool: TileRow[], type: RoomType, surface: 'floor' | 'wall', offset: number): string[] {
  const words = ROOM_WORDS[type];
  const scored = pool.map((tile) => {
    const room = (tile.bestRoom ?? '').toLowerCase();
    const isFloorKind = tile.type === 'BASE' || tile.type === 'LARGE_FORMAT_BASE';
    let score = 0;
    if (words.some((word) => room.includes(word))) score += 4;
    if (surface === 'floor') score += isFloorKind ? 3 : tile.type === 'BORDER' ? -5 : -2;
    else score += tile.type === 'HIGHLIGHTER' || tile.type === 'ACCENT' ? 2 : tile.type === 'BORDER' ? -5 : 1;
    return { id: tile.id, score };
  }).sort((a, b) => b.score - a.score);

  // Rotate among the equally good, so every room is not offered the same tile.
  const best = scored.filter((s) => s.score === scored[0]?.score);
  const shift = best.length ? offset % best.length : 0;
  const ordered = [...best.slice(shift), ...best.slice(0, shift), ...scored.slice(best.length)];
  return ordered.slice(0, OPTIONS_PER_SURFACE).map((s) => s.id);
}

export async function suggestTiles(layout: Layout): Promise<Layout> {
  const pool = await prisma.tile.findMany({
    where: { inStock: true, imageUrl: { not: null } },
    select: TILE_SELECT,
    orderBy: { createdAt: 'desc' },
    take: 2000,
  });
  let index = 0;
  for (const floor of layout.floors) {
    for (const room of floor.rooms) {
      if (room.floorOptions.length === 0) room.floorOptions = rank(pool, room.type, 'floor', index);
      if (room.wallOptions.length === 0) room.wallOptions = rank(pool, room.type, 'wall', index + 1);
      room.floorTileId = room.floorTileId ?? room.floorOptions[0] ?? null;
      room.wallTileId = room.wallTileId ?? room.wallOptions[0] ?? null;
      index += 1;
    }
  }
  return layout;
}

export function tileIdsIn(layout: Layout): string[] {
  const out = new Set<string>();
  for (const floor of layout.floors) {
    for (const r of floor.rooms) {
      [r.floorTileId, r.wallTileId, ...r.floorOptions, ...r.wallOptions]
        .forEach((id) => { if (id) out.add(id); });
    }
  }
  return [...out];
}

export async function tilesFor(layout: Layout): Promise<Record<string, TileSummary>> {
  const rows = await prisma.tile.findMany({ where: { id: { in: tileIdsIn(layout) } }, select: TILE_SELECT });
  return Object.fromEntries(rows.map((t) => [t.id, summary(t)]));
}

export async function searchTiles(query: string): Promise<TileSummary[]> {
  const q = query.trim();
  const rows = await prisma.tile.findMany({
    where: {
      inStock: true,
      imageUrl: { not: null },
      ...(q ? {
        OR: [
          { name: { contains: q, mode: 'insensitive' as const } },
          { productCode: { contains: q, mode: 'insensitive' as const } },
          { brand: { name: { contains: q, mode: 'insensitive' as const } } },
        ],
      } : {}),
    },
    select: TILE_SELECT,
    orderBy: { createdAt: 'desc' },
    take: 40,
  });
  return rows.map(summary);
}

/**
 * A tile's picture, served from this host: WebGL refuses a texture from
 * another origin that sends no CORS header, and Drive sends none.
 */
export async function readTileImage(imageUrl: string): Promise<{ bytes: Buffer; mimeType: string } | null> {
  if (imageUrl.startsWith('/static/extracted/')) {
    const root = path.resolve(config.catalog.extractedDir);
    const file = path.resolve(root, decodeURIComponent(imageUrl.slice('/static/extracted/'.length)));
    if (!file.startsWith(root + path.sep) || !fs.existsSync(file)) return null;
    const ext = path.extname(file).slice(1).toLowerCase();
    return { bytes: fs.readFileSync(file), mimeType: `image/${ext === 'jpg' ? 'jpeg' : ext || 'jpeg'}` };
  }
  const driveId = driveFileIdFromUrl(imageUrl);
  if (driveId) {
    try {
      const got = await googleDriveClient.downloadFile(driveId);
      if (isRealImageBuffer(got.bytes)) return got;
    } catch {
      // No credential for this file; the public address is tried next.
    }
  }
  if (!/^https?:\/\//i.test(imageUrl)) return null;
  return fetchReferenceImage(imageUrl);
}

export function newToken(): string {
  return crypto.randomBytes(24).toString('base64url');
}
