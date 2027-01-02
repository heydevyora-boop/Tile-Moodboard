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

import { jsonrepair } from 'jsonrepair';
import crypto from 'crypto';
import fs from 'fs';
import path from 'path';
import { TileType } from '@prisma/client';
import { prisma } from '@db/connection';
import { config } from '@config/index';
import { AppError } from '@utils/AppError';
import { isRealImageBuffer } from '@utils/fileSignature';
import { logger } from '@utils/logger';
import { geminiClient, GeminiError, type GenerateContentOptions } from '@services/gemini.service';
import { instructionsFor, referenceImagesFor } from '@services/aiInstruction.service';
import { fetchReferenceImage } from '@services/libraryMatch.service';
import { googleDriveClient } from '@services/googleDrive.service';
import { driveFileIdFromUrl } from '@services/referenceImages.service';

export const ROOM_TYPES = [
  'living', 'dining', 'bedroom', 'kitchen', 'bathroom', 'powder', 'vanity',
  'balcony', 'parking', 'staircase', 'passage', 'study', 'pooja', 'utility', 'lift', 'lobby',
  'pantry', 'sitting', 'washing', 'garden', 'office', 'furniture', 'other',
] as const;
export type RoomType = (typeof ROOM_TYPES)[number];

const SIDES = ['north', 'south', 'east', 'west'] as const;
type Side = (typeof SIDES)[number];

/**
 * Where a measurement came from. Never presented as more certain than this:
 * a default is shown as a default, not as something read off the drawing.
 */
export type DataStatus = 'drawing_verified' | 'user_confirmed' | 'default_applied';

export interface Opening {
  wall: Side;
  /** Centre of the opening along that wall, 0..1. */
  at: number;
  width: number;
  /** Only set when the drawing shows a door swing arc. */
  swing?: 'in' | 'out';
  hand?: 'left' | 'right';
  /** At most one door per floor; the building's primary entrance. */
  entrance?: boolean;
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
  /** Where the space sits on its drawing, each 0..1. */
  box: Box | null;
  color: string;
  /** The AI could not tell what this is, and asks. */
  question: string;
  /** Laying: joint in mm, joint colour, pattern. */
  spacer: number;
  grout: string;
  pattern: (typeof PATTERNS)[number];
  /** The studio's answers that guide the AI's choice of tiles. */
  brief: Brief;
  /** Where this room's w/d came from. */
  status: DataStatus;
  /** A hand-drawn outline, clockwise, each point 0..1 of the box; absent for a plain rectangle. */
  points?: Point[];
  /** Set when the studio decides; absent leaves it to the kind of space. */
  walls?: boolean;
  stairs?: Stairs;
}

export type Point = [number, number];

/** The way you walk from this floor: "up" to the floor above, "down" to the one below. */
export interface Stairs {
  flow: 'up' | 'down';
  /** Walking line, first step to last, each point 0..1 of the room's box. */
  path: Point[];
}

export const LINE_KINDS = ['wall', 'gap', 'door', 'window', 'dim'] as const;

/** Drawn by hand over the plan; the ends are 0..1 of the drawing. "gap" is where there is no wall. */
export interface PlanLine {
  id: string;
  kind: (typeof LINE_KINDS)[number];
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  /** Doors only. The hinge is at the first end; `flip` swings it to the other side. */
  entrance?: boolean;
  flip?: boolean;
}

/** Text on the drawing, with an arrow to `to` when it has one. */
export interface PlanNote {
  id: string;
  text: string;
  color: string;
  size: number;
  x: number;
  y: number;
  to: Point | null;
}

export const PATTERNS = ['straight', 'brick', 'diagonal'] as const;
export const COLUMN_SHAPES = ['square', 'rect', 'circular'] as const;
export type ColumnShape = (typeof COLUMN_SHAPES)[number];

export interface Box { x: number; y: number; w: number; h: number }
export interface Brief { themes: string[]; colours: string[]; size: string; note: string; match: boolean }

export interface Column {
  id: string;
  shape: ColumnShape;
  /** Position and plan size, metres; for "circular" w and d are the diameter. */
  x: number;
  y: number;
  w: number;
  d: number;
  box: Box | null;
  status: DataStatus;
}

export interface Floor {
  name: string;
  /** Which uploaded file this floor is drawn on. */
  page: number;
  /** Metres for a box of full drawing width; null for hand-made floors. */
  scale: number | null;
  aspect: number;
  rooms: Room[];
  columns: Column[];
  /** Metres. Not read off every drawing, so these default when absent. */
  wallHeight: number;
  wallThickness: number;
  /** Finished floor level, metres relative to the ground floor's FFL. */
  ffl: number;
  levelsStatus: DataStatus;
  /** Set only when no door could be told apart as the main entrance. */
  entranceQuestion: string;
  /** False on a hand-marked plan until the studio gives one real length. */
  scaleSet: boolean;
  lines: PlanLine[];
  notes: PlanNote[];
}

export interface Layout {
  floors: Floor[];
}

export interface PlanFile {
  name: string;
  mimeType: string;
  data: string;
  /** Pixel size of the drawing, so boxes keep their proportions. */
  width?: number;
  height?: number;
}

const PLAN_MODEL = process.env.FLOOR_PLAN_MODEL || 'gemini-3.5-flash';
const RENDER_MODEL = process.env.FLOOR_PLAN_RENDER_MODEL || 'gemini-3.1-flash-image';
const MAX_FLOORS = 6;
const MAX_ROOMS_PER_FLOOR = 80;
export const TYPE_COLOURS: Record<RoomType, string> = {
  living: '#e07a5f', dining: '#f2a65a', bedroom: '#6d8ee0', kitchen: '#e0b13c', bathroom: '#38a6c4', powder: '#5fc0b0',
  vanity: '#8fd0c8', balcony: '#6fae5c', parking: '#8d8d99', staircase: '#a9785a', passage: '#c9b79c', study: '#8b6fc0',
  pooja: '#e59a2f', utility: '#7f9a94', lift: '#c0504d', lobby: '#d08bb4', pantry: '#c7a23a', sitting: '#d9735f',
  washing: '#4d8fb3', garden: '#4f9a4f', office: '#5b7bd0', furniture: '#7a5236', other: '#999999',
};
const OPTIONS_PER_SURFACE = 4;

const READ_PLAN = `
You are reading an architect's or interior designer's FLOOR PLAN drawing(s), residential or commercial. Mark up every space so a studio can check it and a 3D model can be built.

Return ONLY JSON:
{"floors":[{"page":0,"name":"Ground Floor","wallHeight":2.8,"wallThickness":0.15,"ffl":0,"entranceQuestion":"",
"columns":[{"shape":"square","box":[60,40,90,70],"w":0.3,"d":0.3}],
"rooms":[{"name":"Master Bedroom","type":"bedroom","box":[100,80,420,360],"w":3.6,"d":4.2,"dimensionSource":"written",
"question":"","doors":[{"wall":"south","at":0.5,"width":0.9,"entrance":false}],"windows":[{"wall":"north","at":0.5,"width":1.5}]}]}]}

Rules:
- "page" is the index of the attached file the floor is drawn on, starting at 0. One entry per floor shown.
- "box" is [ymin, xmin, ymax, xmax] of the space or object on that drawing, each 0..1000 of the whole image. Follow the inner face of walls exactly.
- "type" is one of: ${ROOM_TYPES.join(', ')}. A washroom or toilet is "bathroom"; veranda, terrace or sit-out "balcony"; a porch or car space "parking"; a wash-basin counter area "vanity"; fixed furniture, counters and panels (for example ceiling cassette panels) "furniture".
- w and d are the space's left-right and top-bottom size in METRES, from the written dimensions (convert feet/inches, mm, cm); estimate if none are written. Set "dimensionSource" to "written" when you read an actual printed dimension for that space, or "estimated" when you worked it out from the drawing's scale or proportions instead. Never mark an estimate as "written".
- If you cannot tell what a space or a drawn shape is, still include it with type "other" and put a short question for the studio in "question". Never guess silently and never invent a space that is not drawn.
- "north" is the top wall on the drawing. "at" is the centre of an opening along the wall, 0 (left or top end) to 1.

COLUMNS: list every structural column as its own entry in "columns" (not inside a room), each with "shape" ("square", "rect" or "circular"), its "box" on the drawing, and its real size in metres ("w"/"d"; for "circular" both are the diameter). Use the column's drawn shape, hatching and dimensions, never a red marking or a furniture symbol alone, to decide it is a column. Do not include beams: only mark what is actually drawn as a column on a floor plan.

MAIN ENTRANCE: across the WHOLE floor, at most one door anywhere may have "entrance":true -- the building's primary, publicly-used entry, judged by which exterior door connects to the main approach, reception, lobby or entry circulation. An exterior door to a service yard, balcony or back alley is not automatically the entrance. If you can tell the door's swing, also set "swing" ("in" opens into the room, "out" opens away from it) and "hand" ("left" or "right", the side the hinge is on, facing the door from outside). If you cannot confidently single out the main entrance, leave every door's "entrance" unset (or false) and instead put one short question in the floor's "entranceQuestion"; never mark more than one door as the entrance and never guess the swing or hand if the drawing does not show it.

LEVELS: "wallHeight" and "wallThickness" are metres, only when the drawing actually states them (a section, a note, or a dimensioned wall) -- omit them otherwise and the studio's own defaults will be used. "ffl" is the floor's finished-floor level in metres relative to the ground floor, only when marked (for example "FFL +3.00"); omit it for an ordinary floor with no stated level.
- If the drawing is not a floor plan, return {"floors":[]}.
`.trim();

const round = (n: number) => Math.round(n * 100) / 100;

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
    .map((o) => {
      const raw = o as Opening;
      const opening: Opening = {
        wall: raw.wall,
        at: num(raw.at, 0.5, 0, 1),
        width: num(raw.width, 0.9, 0.4, 6),
      };
      if (raw.swing === 'in' || raw.swing === 'out') opening.swing = raw.swing;
      if (raw.hand === 'left' || raw.hand === 'right') opening.hand = raw.hand;
      if (raw.entrance === true) opening.entrance = true;
      return opening;
    });
}

/** At most one door on a floor is ever the main entrance; one drawn by hand comes first. */
function enforceSingleEntrance(rooms: Room[], lines: PlanLine[]): void {
  let found = false;
  for (const line of lines) {
    if (!line.entrance) continue;
    if (found) delete line.entrance;
    else found = true;
  }
  for (const room of rooms) {
    for (const door of room.doors) {
      if (!door.entrance) continue;
      if (found) door.entrance = false;
      else found = true;
    }
  }
}

/**
 * Never more certain than the evidence: a value read straight off the
 * drawing is "drawing_verified", a studio save is "user_confirmed", and
 * anything else -- including re-reading a value already carrying one of
 * these statuses -- keeps or falls back to "default_applied".
 */
function statusOf(existing: unknown, origin: 'ai' | 'user', writtenEvidence: boolean): DataStatus {
  if (origin === 'user') return 'user_confirmed';
  if (existing === 'drawing_verified' || existing === 'user_confirmed' || existing === 'default_applied') return existing;
  return writtenEvidence ? 'drawing_verified' : 'default_applied';
}

const MAX_COLUMNS_PER_FLOOR = 80;

function parseColumns(value: unknown, scale: number | null, aspect: number, origin: 'ai' | 'user'): Column[] {
  if (!Array.isArray(value)) return [];
  let counter = 0;
  return value
    .filter((c) => c && typeof c === 'object')
    .slice(0, MAX_COLUMNS_PER_FLOOR)
    .map((c: Record<string, unknown>) => {
      counter += 1;
      const id = typeof c.id === 'string' && /^[\w-]{1,40}$/.test(c.id) ? c.id : `col${counter}`;
      const shape = (COLUMN_SHAPES as readonly string[]).includes(c.shape as string) ? (c.shape as ColumnShape) : 'square';
      const marked = box(c.box);
      const at = marked && scale
        ? { x: marked.x * scale, y: (marked.y / aspect) * scale, w: marked.w * scale, d: (marked.h / aspect) * scale }
        : c;
      const writtenEvidence = marked !== null || [c.w, c.d].every((n) => Number.isFinite(Number(n)));
      return {
        id,
        shape,
        x: num((at as Record<string, unknown>).x, 0, 0, 500),
        y: num((at as Record<string, unknown>).y, 0, 0, 500),
        w: num((at as Record<string, unknown>).w, 0.3, 0.05, 3),
        d: num((at as Record<string, unknown>).d, 0.3, 0.05, 3),
        box: marked,
        status: statusOf(c.status, origin, writtenEvidence),
      };
    });
}

function ids(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string').slice(0, 12) : [];
}

function box(value: unknown): Box | null {
  const b = value as Box | null;
  if (!b || ![b.x, b.y, b.w, b.h].every((n) => Number.isFinite(Number(n)))) return null;
  const x = Math.min(0.99, Math.max(0, Number(b.x)));
  const y = Math.min(0.99, Math.max(0, Number(b.y)));
  return { x, y, w: Math.min(1 - x, Math.max(0.005, Number(b.w))), h: Math.min(1 - y, Math.max(0.005, Number(b.h))) };
}

const share = (value: unknown) => Math.round(Math.min(1, Math.max(0, Number(value))) * 10_000) / 10_000;
const safeId = (value: unknown, fallback: string) => (typeof value === 'string' && /^[\w-]{1,40}$/.test(value) ? value : fallback);

function points(value: unknown, least: number): Point[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const list = value
    .filter((p): p is Point => Array.isArray(p) && Number.isFinite(Number(p[0])) && Number.isFinite(Number(p[1])))
    .slice(0, 60)
    .map((p): Point => [share(p[0]), share(p[1])]);
  return list.length >= least ? list : undefined;
}

function stairsOf(value: unknown): Stairs | undefined {
  const raw = value as Stairs | null | undefined;
  const path = points(raw?.path, 2);
  return path && { flow: raw?.flow === 'down' ? 'down' : 'up', path };
}

function parseLines(value: unknown): PlanLine[] {
  if (!Array.isArray(value)) return [];
  return (value as PlanLine[])
    .filter((l) => l && LINE_KINDS.includes(l.kind) && [l.x1, l.y1, l.x2, l.y2].every((n) => Number.isFinite(Number(n))))
    .slice(0, 400)
    .map((l, i) => ({
      id: safeId(l.id, `l${i + 1}`),
      kind: l.kind,
      x1: share(l.x1), y1: share(l.y1), x2: share(l.x2), y2: share(l.y2),
      ...(l.kind === 'door' && l.entrance === true ? { entrance: true } : {}),
      ...(l.kind === 'door' && l.flip === true ? { flip: true } : {}),
    }));
}

function parseNotes(value: unknown): PlanNote[] {
  if (!Array.isArray(value)) return [];
  return (value as PlanNote[])
    .filter((n) => n && String(n.text ?? '').trim() && Number.isFinite(Number(n.x)) && Number.isFinite(Number(n.y)))
    .slice(0, 200)
    .map((n, i) => ({
      id: safeId(n.id, `n${i + 1}`),
      text: String(n.text).trim().slice(0, 300),
      color: /^#[0-9a-f]{6}$/i.test(n.color) ? n.color : '#1a1512',
      size: num(n.size, 16, 8, 60),
      x: share(n.x),
      y: share(n.y),
      to: points([n.to], 1)?.[0] ?? null,
    }));
}

/** Floor area in square metres, following a hand-drawn outline. */
export function areaOf(room: Room): number {
  if (!room.points) return round(room.w * room.d);
  const twice = room.points.reduce((sum, [x, y], i, all) => {
    const [nx, ny] = all[(i + 1) % all.length];
    return sum + x * ny - nx * y;
  }, 0);
  return round((Math.abs(twice) / 2) * room.w * room.d);
}

function words(value: unknown): string[] {
  return Array.isArray(value) ? value.map((v) => text(v, '')).filter(Boolean).slice(0, 6) : [];
}

export function normaliseLayout(raw: unknown, origin: 'ai' | 'user' = 'ai'): Layout {
  const floors = (raw as Layout | null)?.floors;
  if (!Array.isArray(floors)) return { floors: [] };
  let counter = 0;
  const seen = new Set<string>();

  return {
    floors: floors.slice(0, MAX_FLOORS).map((floor, f) => {
      const scale = Number(floor?.scale) > 0 ? Number(floor.scale) : null;
      const aspect = Number(floor?.aspect) > 0 ? Number(floor.aspect) : 1;
      const rooms = (Array.isArray(floor?.rooms) ? floor.rooms : [])
        .filter((r) => r && typeof r === 'object')
        .slice(0, MAX_ROOMS_PER_FLOOR)
        .map((r) => {
          counter += 1;
          let id = typeof r.id === 'string' && /^[\w-]{1,40}$/.test(r.id) ? r.id : `r${counter}`;
          while (seen.has(id)) id = `${id}-${counter}`;
          seen.add(id);
          const type: RoomType = ROOM_TYPES.includes(r.type) ? r.type : 'other';
          const marked = box(r.box);
          const outline = marked ? points(r.points, 3) : undefined;
          const stairs = type === 'staircase' ? stairsOf(r.stairs) : undefined;
          // The marked box is the truth where there is one: moving it on
          // the drawing moves the space in 3D.
          const at = marked && scale
            ? { x: marked.x * scale, y: (marked.y / aspect) * scale, w: marked.w * scale, d: (marked.h / aspect) * scale }
            : r;
          return {
            id,
            name: text(r.name, `Space ${counter}`),
            type,
            x: num(at.x, 0, 0, 500),
            y: num(at.y, 0, 0, 500),
            w: num(at.w, 3, 0.2, 200),
            d: num(at.d, 3, 0.2, 200),
            box: marked,
            color: /^#[0-9a-f]{6}$/i.test(r.color) ? r.color : TYPE_COLOURS[type],
            question: String(r.question ?? '').slice(0, 200),
            doors: openings(r.doors),
            windows: openings(r.windows),
            floorTileId: typeof r.floorTileId === 'string' ? r.floorTileId : null,
            wallTileId: typeof r.wallTileId === 'string' ? r.wallTileId : null,
            floorOptions: ids(r.floorOptions),
            wallOptions: ids(r.wallOptions),
            spacer: num(r.spacer, 2, 0, 12),
            grout: /^#[0-9a-f]{6}$/i.test(r.grout) ? r.grout : '#b9b0a2',
            pattern: PATTERNS.includes(r.pattern) ? r.pattern : 'straight',
            brief: {
              themes: words(r.brief?.themes),
              colours: words(r.brief?.colours),
              size: String(r.brief?.size ?? '').slice(0, 30),
              note: String(r.brief?.note ?? '').slice(0, 500),
              match: r.brief?.match === true,
            },
            status: statusOf(r.status, origin, (r as unknown as Record<string, unknown>).dimensionSource === 'written'),
            ...(outline ? { points: outline } : {}),
            ...(typeof r.walls === 'boolean' ? { walls: r.walls } : {}),
            ...(stairs ? { stairs } : {}),
          };
        });
      const lines = parseLines(floor?.lines);
      enforceSingleEntrance(rooms, lines);
      const hasWallHeight = floor?.wallHeight != null;
      const hasWallThickness = floor?.wallThickness != null;
      const hasFfl = floor?.ffl != null;
      return {
        name: text(floor?.name, `Floor ${f + 1}`),
        page: num(floor?.page, 0, 0, 3),
        scale,
        aspect,
        rooms,
        columns: parseColumns(floor?.columns, scale, aspect, origin),
        wallHeight: num(floor?.wallHeight, 2.8, 2.0, 6.0),
        wallThickness: num(floor?.wallThickness, 0.15, 0.05, 0.5),
        ffl: num(floor?.ffl, 0, -2, 20),
        levelsStatus: statusOf(floor?.levelsStatus, origin, hasWallHeight || hasWallThickness || hasFfl),
        entranceQuestion: text(floor?.entranceQuestion, ''),
        scaleSet: floor?.scaleSet !== false,
        lines,
        notes: parseNotes(floor?.notes),
      };
    }),
  };
}

/** Metres across a drawing nobody has measured yet; the studio corrects it in the editor. */
const UNMEASURED_SCALE = 15;

/** An empty floor per drawing, for a plan the studio marks up itself. */
export function blankLayout(files: PlanFile[]): Layout {
  return normaliseLayout({
    floors: files.map((file, page) => ({
      name: files.length > 1 ? `Page ${page + 1}` : 'Floor plan',
      page,
      aspect: (file.width || 1) / (file.height || 1),
      scale: UNMEASURED_SCALE,
      scaleSet: false,
      rooms: [],
    })),
  });
}

interface ReadRoom { box?: number[]; w?: number; d?: number; [key: string]: unknown }
interface ReadColumn { box?: number[]; w?: number; d?: number; [key: string]: unknown }
interface ReadFloor {
  page?: number;
  name?: string;
  rooms?: ReadRoom[];
  columns?: ReadColumn[];
  wallHeight?: number;
  wallThickness?: number;
  ffl?: number;
  levelsStatus?: string;
  entranceQuestion?: string;
}

const median = (values: number[]) => values.sort((a, b) => a - b)[Math.floor(values.length / 2)];

/** The model's [ymin,xmin,ymax,xmax]/1000 box, as the {x,y,w,h} box() expects. */
function readBox(raw: number[] | undefined): Box | null {
  const [y0, x0, y1, x1] = (raw ?? []).map((v) => Number(v) / 1000);
  return x1 > x0 && y1 > y0 ? { x: x0, y: y0, w: x1 - x0, h: y1 - y0 } : null;
}

const OPENING_SCHEMA = {
  type: 'OBJECT',
  properties: {
    wall: { type: 'STRING', enum: [...SIDES] },
    at: { type: 'NUMBER' },
    width: { type: 'NUMBER' },
    entrance: { type: 'BOOLEAN' },
    swing: { type: 'STRING', enum: ['in', 'out'] },
    hand: { type: 'STRING', enum: ['left', 'right'] },
  },
  required: ['wall', 'at', 'width'],
};

const BOX_SCHEMA = { type: 'ARRAY', items: { type: 'INTEGER' } };

/** READ_PLAN's JSON, as the schema Gemini has to generate against. */
const PLAN_SCHEMA = {
  type: 'OBJECT',
  properties: {
    floors: {
      type: 'ARRAY',
      items: {
        type: 'OBJECT',
        properties: {
          page: { type: 'INTEGER' },
          name: { type: 'STRING' },
          wallHeight: { type: 'NUMBER' },
          wallThickness: { type: 'NUMBER' },
          ffl: { type: 'NUMBER' },
          entranceQuestion: { type: 'STRING' },
          columns: {
            type: 'ARRAY',
            items: {
              type: 'OBJECT',
              properties: {
                shape: { type: 'STRING', enum: [...COLUMN_SHAPES] },
                box: BOX_SCHEMA,
                w: { type: 'NUMBER' },
                d: { type: 'NUMBER' },
              },
              required: ['shape', 'box', 'w', 'd'],
            },
          },
          rooms: {
            type: 'ARRAY',
            items: {
              type: 'OBJECT',
              properties: {
                name: { type: 'STRING' },
                type: { type: 'STRING', enum: [...ROOM_TYPES] },
                box: BOX_SCHEMA,
                w: { type: 'NUMBER' },
                d: { type: 'NUMBER' },
                dimensionSource: { type: 'STRING', enum: ['written', 'estimated'] },
                question: { type: 'STRING' },
                doors: { type: 'ARRAY', items: OPENING_SCHEMA },
                windows: { type: 'ARRAY', items: OPENING_SCHEMA },
              },
              required: ['name', 'type', 'box', 'w', 'd', 'dimensionSource', 'doors', 'windows'],
            },
          },
        },
        required: ['page', 'name', 'columns', 'rooms'],
      },
    },
  },
  required: ['floors'],
};

interface PlanReading { floors?: ReadFloor[] }

/** Broken JSON mended, or null if mending would lose any space or column. */
export function repairReading(answer: string): PlanReading | null {
  try {
    const mended = JSON.parse(jsonrepair(answer));
    // Text after the JSON comes back as a list with the JSON first.
    const reading = (Array.isArray(mended) ? mended[0] : mended) as PlanReading;
    const kept = (reading.floors ?? []).reduce((n, f) => n
      + [...(f.rooms ?? []), ...(f.columns ?? [])].filter((item) => Array.isArray(item?.box)).length, 0);
    return kept > 0 && kept === (answer.match(/"box"\s*:/g) ?? []).length ? reading : null;
  } catch {
    return null;
  }
}

/** The serverless function ends at 60s, so both attempts share this. */
const READ_BUDGET_MS = 55_000;
const MIN_ATTEMPT_MS = 15_000;

async function readPlan(prompt: string, options: GenerateContentOptions): Promise<PlanReading> {
  const deadline = Date.now() + READ_BUDGET_MS;
  const broken: string[] = [];
  let responseSchema: object | undefined = PLAN_SCHEMA;
  let failure: unknown;

  for (let attempt = 1; attempt <= 2 && deadline - Date.now() >= MIN_ATTEMPT_MS; attempt += 1) {
    try {
      const result = await geminiClient.generateContent(prompt, {
        ...options, responseMimeType: 'application/json', responseSchema, timeoutMs: deadline - Date.now(), maxRetries: 0,
      });
      try {
        return JSON.parse(result.text) as PlanReading;
      } catch (err) {
        logger.warn(`Floor plan reading ${attempt} was not valid JSON (finishReason=${result.finishReason}, length=${result.text.length}): ${(err as Error).message}`);
        // A reading cut off by the token limit is missing spaces; never mend it.
        if (result.finishReason !== 'MAX_TOKENS') broken.push(result.text);
      }
    } catch (err) {
      failure = err;
      logger.warn(`Floor plan reading ${attempt} failed: ${(err as Error).message}`);
      // A model that refuses the schema can still read the plan without it.
      if (err instanceof GeminiError && err.statusCode === 400) responseSchema = undefined;
    }
  }

  for (const answer of broken) {
    const reading = repairReading(answer);
    if (reading) return reading;
  }
  throw failure ?? new GeminiError('The AI could not finish reading this plan. Please try again.', 502, false);
}

export async function analysePlan(files: PlanFile[], userId?: string, detail?: string): Promise<Layout> {
  const own = await instructionsFor(['floorplan.analyse']);
  const raw = await readPlan(
    own ? `${READ_PLAN}\n\nThe studio's own instructions:\n${own}` : READ_PLAN,
    {
      images: files.map((f) => ({ mimeType: f.mimeType, data: f.data })),
      temperature: 0.1,
      maxOutputTokens: 65536,
      model: PLAN_MODEL,
      feature: 'Floor plan reading',
      detail,
      userId,
    },
  );

  const floors = (raw.floors ?? []).map((floor) => {
    const page = Math.min(files.length - 1, Math.max(0, Number(floor.page) || 0));
    const aspect = (files[page]?.width || 1) / (files[page]?.height || 1);
    const rooms = (floor.rooms ?? []).map((room) => ({ ...room, box: readBox(room.box) }));
    // One scale for the whole drawing, from every room's stated size.
    const scales = rooms.flatMap((r) => (r.box ? [Number(r.w) / r.box.w, (Number(r.d) / r.box.h) * aspect] : []))
      .filter((n) => Number.isFinite(n) && n > 0);
    const scale = scales.length ? round(median(scales)) : null;
    const columns = (floor.columns ?? []).map((column) => ({ ...column, box: readBox(column.box) }));
    return {
      name: floor.name, page, aspect, scale, rooms, columns,
      wallHeight: floor.wallHeight, wallThickness: floor.wallThickness, ffl: floor.ffl,
      entranceQuestion: floor.entranceQuestion,
    };
  });

  const layout = normaliseLayout({ floors });
  layout.floors = layout.floors.filter((floor) => floor.rooms.length > 0);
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
  lift: ['lift', 'lobby'],
  lobby: ['lobby', 'living'],
  pantry: ['pantry', 'kitchen'],
  sitting: ['living', 'sitting'],
  washing: ['wash', 'utility'],
  garden: ['outdoor', 'garden'],
  office: ['office'],
  furniture: [],
  other: ['living'],
};

export interface TileSummary {
  id: string;
  name: string;
  size: string | null;
  finish: string | null;
  type: string;
  productCode: string | null;
  colorTone: string | null;
  material: string | null;
  collection: string | null;
  bestRoom: string | null;
  imageUrl: string | null;
  brand: string;
}

const TILE_SELECT = {
  id: true, name: true, size: true, finish: true, type: true,
  productCode: true, bestRoom: true, imageUrl: true, colorTone: true, material: true, collection: true,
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

export interface TileQuery { search?: string; brand?: string; size?: string; category?: string }

export async function searchTiles(query: TileQuery): Promise<TileSummary[]> {
  const q = query.search?.trim();
  const rows = await prisma.tile.findMany({
    where: {
      inStock: true,
      imageUrl: { not: null },
      ...(query.brand ? { brand: { name: query.brand } } : {}),
      ...(query.size ? { size: query.size } : {}),
      ...(query.category ? { type: query.category as TileType } : {}),
      ...(q ? {
        OR: [
          { name: { contains: q, mode: 'insensitive' as const } },
          { productCode: { contains: q, mode: 'insensitive' as const } },
          { colorTone: { contains: q, mode: 'insensitive' as const } },
          { collection: { contains: q, mode: 'insensitive' as const } },
          { brand: { name: { contains: q, mode: 'insensitive' as const } } },
        ],
      } : {}),
    },
    select: TILE_SELECT,
    orderBy: { createdAt: 'desc' },
    take: 60,
  });
  return rows.map(summary);
}

export async function tileFacets() {
  const where = { inStock: true, imageUrl: { not: null } };
  const [brands, sizes, types] = await Promise.all([
    prisma.brand.findMany({ where: { tiles: { some: where } }, select: { name: true }, orderBy: { name: 'asc' } }),
    prisma.tile.findMany({ where, distinct: ['size'], select: { size: true } }),
    prisma.tile.findMany({ where, distinct: ['type'], select: { type: true } }),
  ]);
  return {
    brands: brands.map((b) => b.name),
    sizes: sizes.map((t) => t.size).filter((v): v is string => !!v).sort(),
    categories: types.map((t) => t.type),
  };
}

const NOT_TILED: RoomType[] = ['furniture', 'garden'];

/**
 * The AI picks each space's tiles from the catalog, guided by the
 * studio's instructions for that kind of room and by the answers given.
 */
export async function chooseTiles(layout: Layout, userId?: string, detail?: string): Promise<Layout> {
  const rows = await prisma.tile.findMany({
    where: { inStock: true, imageUrl: { not: null } },
    select: TILE_SELECT,
    orderBy: { createdAt: 'desc' },
    take: 2000,
  });
  if (rows.length === 0) throw AppError.badRequest('The catalog has no tiles with pictures yet.');

  const rooms = layout.floors.flatMap((f) => f.rooms).filter((r) => !NOT_TILED.includes(r.type));
  // A manageable shortlist: what matches the answers first.
  const wanted = rooms.flatMap((r) => [...r.brief.colours, ...r.brief.themes, r.brief.size]).filter(Boolean).map((w) => w.toLowerCase());
  const shortlist = rows
    .map((t) => {
      const hay = [t.name, t.colorTone, t.collection, t.material, t.finish, t.size, t.bestRoom].join(' ').toLowerCase();
      return { t, score: wanted.filter((w) => hay.includes(w)).length };
    })
    .sort((a, b) => b.score - a.score)
    .slice(0, 250)
    .map(({ t }) => t);

  const types = [...new Set(rooms.map((r) => r.type))];
  const own = await instructionsFor(['floorplan.select', ...types.map((t) => `floorplan.room.${t}`)]);
  const prompt = [
    'You are the tile designer of a studio. Choose tiles for every space below, ONLY from the catalog listed, by id.',
    'For each space give 3 floor options and 3 wall options, best first. Keep the whole home or office coherent: a space marked match=true follows the themes and colours of the other spaces.',
    'Floors need floor-suitable tiles (BASE or LARGE_FORMAT_BASE where possible); avoid BORDER tiles. Bathrooms and balconies need matte or anti-skid floors when the catalog says so.',
    'Return ONLY JSON: {"rooms":[{"id":"r1","floor":["id"],"wall":["id"]}]}',
    own ? `\nTHE STUDIO'S INSTRUCTIONS (follow them over the general rules):\n${own}` : '',
    '\nSPACES:',
    JSON.stringify(rooms.map((r) => ({
      id: r.id, name: r.name, type: r.type, areaM2: areaOf(r),
      themes: r.brief.themes, colours: r.brief.colours, size: r.brief.size || undefined, note: r.brief.note || undefined, match: r.brief.match,
    }))),
    '\nCATALOG:',
    JSON.stringify(shortlist.map((t) => ({
      id: t.id, name: t.name, size: t.size, type: t.type, finish: t.finish, colour: t.colorTone,
      material: t.material, collection: t.collection, brand: t.brand.name,
    }))),
  ].join('\n');

  const answer = await geminiClient.generateJSON<{ rooms?: Array<{ id: string; floor?: string[]; wall?: string[] }> }>(prompt, {
    temperature: 0.3,
    maxOutputTokens: 32768,
    model: PLAN_MODEL,
    feature: 'Floor plan tile selection',
    detail,
    userId,
    timeoutMs: 55_000,
    maxRetries: 0,
  });

  const known = new Set(shortlist.map((t) => t.id));
  for (const room of rooms) {
    const picked = answer.rooms?.find((r) => r.id === room.id);
    const floor = (picked?.floor ?? []).filter((id) => known.has(id)).slice(0, OPTIONS_PER_SURFACE);
    const wall = (picked?.wall ?? []).filter((id) => known.has(id)).slice(0, OPTIONS_PER_SURFACE);
    room.floorOptions = floor;
    room.wallOptions = wall;
    room.floorTileId = floor[0] ?? null;
    room.wallTileId = wall[0] ?? null;
  }
  // Anything the model skipped still gets a suggestion.
  return suggestTiles(layout);
}

// ─────────────────────────────────────────────────────────────────────────
// Photoreal picture of one space
// ─────────────────────────────────────────────────────────────────────────

export async function photoRender(room: Room, snapshot: string, userId?: string, detail?: string) {
  const tileIds = [room.floorTileId, room.wallTileId].filter((v): v is string => !!v);
  const tiles = await prisma.tile.findMany({ where: { id: { in: tileIds } }, select: TILE_SELECT });
  const images = [{ mimeType: 'image/jpeg', data: snapshot }];
  const captions: string[] = [];
  for (const [surface, id] of [['floor', room.floorTileId], ['wall', room.wallTileId]] as const) {
    const tile = tiles.find((t) => t.id === id);
    const picture = tile?.imageUrl ? await readTileImage(tile.imageUrl) : null;
    if (!tile || !picture) continue;
    images.push({ mimeType: picture.mimeType, data: picture.bytes.toString('base64') });
    captions.push(`Image ${images.length}: the ${surface} tile "${tile.name}" (${tile.size ?? 'size unknown'}, ${tile.finish ?? 'finish unknown'}).`);
  }
  const keys = ['floorplan.render', `floorplan.room.${room.type}`];
  const references = await referenceImagesFor(keys, 2);
  if (references.length) captions.push(`The last ${references.length} image(s) are style references for mood and lighting only.`);
  const own = await instructionsFor(keys);
  const prompt = [
    `Turn image 1 into a photorealistic architectural visualisation of this ${room.name} (${room.type}), ${room.w} x ${room.d} metres.`,
    'Image 1 is a rough 3D model: keep its camera, room proportions, walls, openings and furniture positions, but make materials, furniture, daylight, shadows and reflections completely real, like a high-end resort brochure.',
    'The tiles must be exactly the ones shown: same colour, pattern, veining and size. Do not add text or watermarks.',
    ...captions,
    own,
  ].filter(Boolean).join('\n');
  return geminiClient.generateImage(prompt, [...images, ...references], {
    model: RENDER_MODEL,
    feature: 'Floor plan photo render',
    detail: detail ? `${detail} · ${room.name}` : room.name,
    userId,
  });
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
