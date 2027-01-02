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
import { logger } from '@utils/logger';
import { geminiClient, GeminiError, type GenerateContentOptions } from '@services/gemini.service';
import { instructionsFor, referenceImagesFor } from '@services/aiInstruction.service';
import { fetchReferenceImage } from '@services/libraryMatch.service';
import { drivePicture, MAX_PICTURE_BYTES, type Picture } from '@services/floorPlanPicture.service';
import { driveFileIdFromUrl, normalizeDriveImageUrl } from '@services/referenceImages.service';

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
export interface StairArrow {
  flow: 'up' | 'down';
  /** Walking line, first step to last, each point 0..1 of the room's box. */
  path: Point[];
}

export interface Stairs extends StairArrow {
  /** Further flights in the same stairwell, each with its own arrow. */
  more?: StairArrow[];
  /** What is between the flights: a hall to stand on, or nothing. Absent until somebody says. */
  middle?: 'hall' | 'open';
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

export const ITEM_TYPES = [
  'slider_cassette', 'book_cassette', 'low_cassette', 'sofa', 'chair', 'table', 'desk', 'counter', 'shelf', 'plant',
  'basin', 'wc', 'bed', 'wardrobe', 'kitchen', 'car',
] as const;
export type ItemType = (typeof ITEM_TYPES)[number];
export const FRONTS = ['N', 'E', 'S', 'W'] as const;

/** A piece of furniture or a fitting the drawing shows. */
export interface PlanItem {
  id: string;
  type: ItemType;
  /** The side it is used from, away from the wall behind it; N is up on the drawing. */
  front: (typeof FRONTS)[number];
  x: number;
  y: number;
  w: number;
  d: number;
  box: Box;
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
  items: PlanItem[];
  /** What the AI says it guessed or could not read. */
  unsure: string[];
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
You are an architectural drawing reader. You receive FLOOR PLAN drawing(s), residential or commercial. Your only job is to transcribe them into JSON that a studio checks and a 3D builder uses. Never describe the design and never invent anything that is not drawn.

Return ONLY JSON:
{"floors":[{"page":0,"name":"Ground Floor","scale":{"from":[92,40],"to":[951,40],"metres":14.71},
"lines":[{"kind":"wall","from":[100,80],"to":[260,80]},{"kind":"door","from":[260,80],"to":[330,80],"opens":"S","entrance":true},{"kind":"window","from":[330,80],"to":[480,80]}],
"rooms":[{"name":"Master Bedroom","type":"bedroom","box":[100,80,420,360],"w":3.6,"d":4.2,"dimensionSource":"written","question":""},
{"name":"Stairs","type":"staircase","box":[500,600,800,760],"w":2.1,"d":3.6,"dimensionSource":"estimated","question":"","stairs":{"flow":"up","path":[[640,790],[640,520],[720,520],[720,790]],"middle":"open"}}],
"items":[{"type":"bed","box":[110,150,260,290],"front":"S"}],
"columns":[{"shape":"square","box":[60,40,90,70],"w":0.3,"d":0.3}],
"wallHeight":2.8,"wallThickness":0.15,"ffl":0,"entranceQuestion":"","unsure":[]}]}

COORDINATES
- Everything is 0..1000 of the FULL image: x left to right by the image's width, y top to bottom by its height.
- Points ("from", "to", "path") are [x, y]. A "box" is [ymin, xmin, ymax, xmax].
- Up on the drawing is N, right is E, down is S, left is W.
- "page" is the index of the attached file the floor is drawn on, starting at 0. One entry per floor shown.

STEP 1 - SCALE
Pick the LONGEST dimension line whose text you can read with certainty. Give the two points it runs between and its length in METRES (48'-3" is 14.71; convert feet, inches, mm, cm). If no dimension is readable, leave "scale" out.

STEP 2 - WALLS, DOORS, WINDOWS ("lines")
- One segment per straight piece, along the CENTRE LINE of the wall. Walls are horizontal or vertical unless clearly slanted.
- Split a wall wherever a door or window interrupts it. A door or window is its own segment filling exactly that gap. Never draw a wall underneath it.
- door = a gap with a swing arc, or a label starting with D. window = a thin double or triple line inside a wall, or a label starting with W. An opening with no door leaf and no arc is simply left without a segment.
- Segments that meet must share exactly the same end coordinates.
- The outer boundary must be a closed loop of wall, door and window segments.
- Dimension lines, leader lines, hatching, furniture outlines, stair treads and the title block are NOT walls.
- DOOR SWING: look at the quarter-circle arc. The HINGE is the jamb where the straight leaf line meets the wall (the centre of the arc); the other jamb is where the arc ends. Put the hinge at "from" and the other jamb at "to". "opens" is the side of the wall the leaf and arc are drawn on (N, E, S or W). A door with two leaves is one segment across both. If no arc is drawn, leave "opens" out.
- MAIN ENTRANCE: on the whole floor at most one door may have "entrance":true: the building's primary, publicly used way in, judged by which exterior door connects to the main approach, reception, lobby or entry circulation. A door to a service yard, balcony or back alley is not automatically it. If you cannot tell, mark none and put one short question in "entranceQuestion".

STEP 3 - ROOMS
- Every named room or zone, and every other enclosed space, each listed ONCE. The box follows the inner face of its walls exactly.
- "name" is the label printed inside that space, exactly as written. Never give two spaces the same name: when a label repeats, or a space has no label, tell them apart by number ("Toilet 1", "Toilet 2").
- "type" is one of: ${ROOM_TYPES.filter((t) => t !== 'furniture').join(', ')}. A washroom or toilet is "bathroom"; veranda, terrace or sit-out "balcony"; a porch or car space "parking"; a wash-basin counter area "vanity"; a shop or display hall "living".
- w and d are its left-right and top-bottom size in METRES, from the written dimensions; estimate if none are written. "dimensionSource" is "written" only when you read a printed dimension for that space, otherwise "estimated". Never mark an estimate as "written".
- If you cannot tell what a space is, include it with type "other" and a short question for the studio in "question". Never guess silently.

STEP 4 - STAIRS
Every staircase is a room of type "staircase" whose box covers all its flights and landings, with "stairs":
- "path" is the walking line: where a person standing on THIS floor steps onto the first tread, then along the middle of each flight, a point at every turn or landing, to the last tread drawn. Follow the arrow on the drawing from its tail to its head. A straight flight has 2 points, an L 3, a U (dog-leg) 4.
- "flow" is "up" if that walk climbs (label UP, or tread numbers rising along the arrow) and "down" if it descends (label DN, DOWN).
- Check the direction against the label, the arrowhead, the tread numbers and the break line. An arrow labelled UP starts at the lowest tread; an arrow labelled DN starts at this floor's level and leads below it.
- If one stairwell shows more than one arrow (an UP and a DN flight, or two flights side by side), keep ONE staircase room and put every further arrow in "more", each with its own "flow" and "path".
- "middle" is what lies between the flights: "hall" if there is floor to stand on there (a hall, lobby or wide landing), "open" if there is nothing (a stairwell, void or just the gap between flights). Leave it out when the drawing does not show it, and ask in "question" what is in the middle of the stairs.
- If nothing drawn tells the direction, leave "stairs" out and ask in "question" whether the stairs go up or down from this floor.

STEP 5 - ITEMS
Every drawn piece of furniture or fitting, with its box and the side its "front" faces (N, E, S or W): the side a person uses it from, away from the wall behind it.
- Types: ${ITEM_TYPES.join(', ')}.
- slider_cassette: a display cabinet whose panels slide out. book_cassette: tall display panels turned like pages. low_cassette: a low display table of samples.
- Use the text label next to an object to choose its type. List repeated objects one by one. If an object fits no type, use "counter" and mention it in "unsure".
- Stairs, lifts and columns are not items: stairs and lifts are rooms, columns go in "columns".

STEP 6 - COLUMNS AND LEVELS
- "columns": every structural column, with its "shape" ("square", "rect" or "circular"), box, and real size in metres (for "circular" w and d are both the diameter). Judge by the drawn shape, hatching and dimensions, never by a red marking or a furniture symbol alone. Do not include beams.
- "wallHeight" and "wallThickness" are metres, only when the drawing states them. "ffl" is the floor's finished level in metres relative to the ground floor, only when marked (for example "FFL +3.00"). Leave them out otherwise.

HONESTY
List in "unsure" everything you guessed or could not read, in plain words with its location, at most 8 short entries. A short honest list is better than a confident wrong answer.

CHECK BEFORE ANSWERING
(a) the outer loop is closed, (b) no wall runs across a door, (c) every labelled door and window is present, (d) every door's "from" is its hinge, (e) every staircase's path runs the way its arrow does, (f) no item overlaps a wall, (g) the number of items matches the drawing.
If the drawing is not a floor plan, return {"floors":[]}.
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

const MAX_MORE_ARROWS = 3;

function arrowOf(value: unknown): StairArrow | undefined {
  const raw = value as StairArrow | null | undefined;
  const path = points(raw?.path, 2);
  return path && { flow: raw?.flow === 'down' ? 'down' : 'up', path };
}

function stairsOf(value: unknown): Stairs | undefined {
  const raw = value as Stairs | null | undefined;
  const first = arrowOf(raw);
  if (!first) return undefined;
  const more = (Array.isArray(raw?.more) ? raw!.more : []).map(arrowOf).filter((a): a is StairArrow => !!a).slice(0, MAX_MORE_ARROWS);
  return {
    ...first,
    ...(more.length ? { more } : {}),
    ...(raw?.middle === 'hall' || raw?.middle === 'open' ? { middle: raw.middle } : {}),
  };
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

function parseItems(value: unknown, scale: number | null, aspect: number): PlanItem[] {
  if (!Array.isArray(value) || !scale) return [];
  return (value as PlanItem[]).slice(0, 300).flatMap((item, i) => {
    const marked = box(item?.box);
    if (!marked) return [];
    return [{
      id: safeId(item.id, `i${i + 1}`),
      type: ITEM_TYPES.includes(item.type) ? item.type : 'counter',
      front: FRONTS.includes(item.front) ? item.front : 'S',
      x: num(marked.x * scale, 0, 0, 500),
      y: num((marked.y / aspect) * scale, 0, 0, 500),
      w: num(marked.w * scale, 0.5, 0.1, 100),
      d: num((marked.h / aspect) * scale, 0.5, 0.1, 100),
      box: marked,
    }];
  });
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

/** Two spaces never share a name: "Toilet", "Toilet" become "Toilet 1", "Toilet 2". */
function nameApart(rooms: Room[]): void {
  const key = (name: string) => name.toLowerCase();
  const used = new Map<string, number>();
  for (const room of rooms) used.set(key(room.name), (used.get(key(room.name)) ?? 0) + 1);
  const taken = new Set(used.keys());
  for (const room of rooms) {
    if (used.get(key(room.name))! < 2) continue;
    let n = 1;
    while (taken.has(key(`${room.name} ${n}`))) n += 1;
    room.name = `${room.name} ${n}`;
    taken.add(key(room.name));
  }
}

/** How much of two boxes is the same place, 0..1. */
function overlap(a: Box, b: Box): number {
  const w = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x);
  const h = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y);
  return w > 0 && h > 0 ? (w * h) / (a.w * a.h + b.w * b.h - w * h) : 0;
}

export function normaliseLayout(raw: unknown, origin: 'ai' | 'user' = 'ai'): Layout {
  const floors = (raw as Layout | null)?.floors;
  if (!Array.isArray(floors)) return { floors: [] };
  let counter = 0;
  const seen = new Set<string>();

  const layout: Layout = {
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
        items: parseItems(floor?.items, scale, aspect),
        unsure: (Array.isArray(floor?.unsure) ? floor.unsure : []).map((u) => String(u ?? '').trim().slice(0, 200)).filter(Boolean).slice(0, 8),
      };
    }),
  };
  nameApart(layout.floors.flatMap((floor) => floor.rooms));
  return layout;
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

interface ReadRoom { box?: number[]; w?: number; d?: number; dimensionSource?: string; stairs?: unknown; [key: string]: unknown }
interface ReadColumn { box?: number[]; w?: number; d?: number; [key: string]: unknown }
interface ReadLine { kind?: string; from?: number[]; to?: number[]; opens?: string; entrance?: boolean }
interface ReadFloor {
  scale?: { from?: number[]; to?: number[]; metres?: number };
  lines?: ReadLine[];
  items?: { box?: number[]; [key: string]: unknown }[];
  unsure?: string[];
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

const isPoint = (p: unknown): p is number[] => Array.isArray(p) && p.length === 2 && p.every((n) => Number.isFinite(Number(n)));

/**
 * The model's segments as drawn lines. A line's hinge is its first end, and
 * it swings to the right of the way it runs unless flipped.
 */
function readLines(raw: ReadLine[] | undefined): Partial<PlanLine>[] {
  return (Array.isArray(raw) ? raw : []).flatMap((line) => {
    if (!isPoint(line?.from) || !isPoint(line.to)) return [];
    const [x1, y1] = line.from.map((n) => Number(n) / 1000);
    let [x2, y2] = line.to.map((n) => Number(n) / 1000);
    // A hair off straight is the reading, not the building.
    if (Math.abs(x2 - x1) < 0.006) x2 = x1;
    else if (Math.abs(y2 - y1) < 0.006) y2 = y1;
    const opens = ({ N: [0, -1], E: [1, 0], S: [0, 1], W: [-1, 0] } as Record<string, number[]>)[line.opens ?? ''];
    const flip = !!opens && -(y2 - y1) * opens[0] + (x2 - x1) * opens[1] < 0;
    return [{ kind: line.kind as PlanLine['kind'], x1, y1, x2, y2, flip, entrance: line.entrance === true }];
  });
}

/** Do the drawn walls go round the building, so the rooms need none of their own? */
function enclose(lines: Partial<PlanLine>[], rooms: { box: Box | null }[]): boolean {
  const walls = lines.filter((l) => l.kind === 'wall');
  const boxes = rooms.flatMap((r) => (r.box ? [r.box] : []));
  if (walls.length < 4 || !boxes.length) return false;
  const reach = (from: number[], to: number[]) => Math.max(...to) - Math.min(...from);
  return reach(walls.flatMap((l) => [l.x1!, l.x2!]), walls.flatMap((l) => [l.x1!, l.x2!])) > 0.7 * reach(boxes.map((b) => b.x), boxes.map((b) => b.x + b.w))
    && reach(walls.flatMap((l) => [l.y1!, l.y2!]), walls.flatMap((l) => [l.y1!, l.y2!])) > 0.7 * reach(boxes.map((b) => b.y), boxes.map((b) => b.y + b.h));
}

/** Metres across the drawing, from one dimension line written on it. */
function readScale(raw: ReadFloor['scale'], aspect: number): number | null {
  if (!isPoint(raw?.from) || !isPoint(raw?.to)) return null;
  const across = Math.hypot(raw!.to![0] - raw!.from![0], (raw!.to![1] - raw!.from![1]) / aspect) / 1000;
  const scale = Number(raw!.metres) / across;
  return across > 0.02 && scale > 0.5 && scale < 500 ? scale : null;
}

/** The walking line, from points on the drawing to shares of the staircase's own box. */
function readStairs(raw: unknown, at: Box | null): unknown {
  const stairs = raw as { flow?: string; path?: unknown[]; more?: unknown[]; middle?: string } | undefined;
  if (!at || !Array.isArray(stairs?.path) || !['up', 'down'].includes(stairs!.flow ?? '')) return undefined;
  return {
    flow: stairs!.flow,
    path: stairs!.path!.filter(isPoint).map(([x, y]) => [(x / 1000 - at.x) / at.w, (y / 1000 - at.y) / at.h]),
    more: (Array.isArray(stairs!.more) ? stairs!.more : []).map((arrow) => readStairs(arrow, at)).filter(Boolean),
    middle: stairs!.middle,
  };
}

const BOX_SCHEMA = { type: 'ARRAY', items: { type: 'INTEGER' } };
const POINT_SCHEMA = BOX_SCHEMA;
const ARROW_SCHEMA = {
  type: 'OBJECT',
  properties: { flow: { type: 'STRING', enum: ['up', 'down'] }, path: { type: 'ARRAY', items: POINT_SCHEMA } },
  required: ['flow', 'path'],
};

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
          unsure: { type: 'ARRAY', items: { type: 'STRING' } },
          scale: {
            type: 'OBJECT',
            properties: { from: POINT_SCHEMA, to: POINT_SCHEMA, metres: { type: 'NUMBER' } },
            required: ['from', 'to', 'metres'],
          },
          lines: {
            type: 'ARRAY',
            items: {
              type: 'OBJECT',
              properties: {
                kind: { type: 'STRING', enum: ['wall', 'door', 'window'] },
                from: POINT_SCHEMA,
                to: POINT_SCHEMA,
                opens: { type: 'STRING', enum: [...FRONTS] },
                entrance: { type: 'BOOLEAN' },
              },
              required: ['kind', 'from', 'to'],
            },
          },
          items: {
            type: 'ARRAY',
            items: {
              type: 'OBJECT',
              properties: {
                type: { type: 'STRING', enum: [...ITEM_TYPES] },
                box: BOX_SCHEMA,
                front: { type: 'STRING', enum: [...FRONTS] },
              },
              required: ['type', 'box', 'front'],
            },
          },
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
                type: { type: 'STRING', enum: ROOM_TYPES.filter((t) => t !== 'furniture') },
                box: BOX_SCHEMA,
                w: { type: 'NUMBER' },
                d: { type: 'NUMBER' },
                dimensionSource: { type: 'STRING', enum: ['written', 'estimated'] },
                question: { type: 'STRING' },
                stairs: {
                  type: 'OBJECT',
                  properties: {
                    ...ARROW_SCHEMA.properties,
                    more: { type: 'ARRAY', items: ARROW_SCHEMA },
                    middle: { type: 'STRING', enum: ['hall', 'open'] },
                  },
                  required: ['flow', 'path'],
                },
              },
              required: ['name', 'type', 'box', 'w', 'd', 'dimensionSource'],
            },
          },
        },
        required: ['page', 'name', 'lines', 'rooms', 'items', 'columns', 'unsure'],
      },
    },
  },
  required: ['floors'],
};

interface PlanReading { floors?: ReadFloor[] }

/** Broken JSON mended, or null if mending would lose any space, column or item. */
export function repairReading(answer: string): PlanReading | null {
  try {
    const mended = JSON.parse(jsonrepair(answer));
    // Text after the JSON comes back as a list with the JSON first.
    const reading = (Array.isArray(mended) ? mended[0] : mended) as PlanReading;
    const kept = (reading.floors ?? []).reduce((n, f) => n
      + [...(f.rooms ?? []), ...(f.columns ?? []), ...(f.items ?? [])].filter((item) => Array.isArray(item?.box)).length, 0);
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
  return layoutFrom(await readPlan(await readingPrompt(), readingOptions(files, 'Floor plan reading', userId, detail)), files);
}

async function readingPrompt(): Promise<string> {
  const own = await instructionsFor(['floorplan.analyse']);
  return own ? `${READ_PLAN}\n\nThe studio's own instructions:\n${own}` : READ_PLAN;
}

const readingOptions = (images: { mimeType: string; data: string }[], feature: string, userId?: string, detail?: string): GenerateContentOptions => ({
  images: images.map((f) => ({ mimeType: f.mimeType, data: f.data })),
  temperature: 0.1,
  maxOutputTokens: 65536,
  model: PLAN_MODEL,
  feature,
  detail,
  userId,
});

const mille = (n: number) => Math.round(n * 1000);
const milleBox = (b: Box) => [mille(b.y), mille(b.x), mille(b.y + b.h), mille(b.x + b.w)];

/** A layout back in the form the AI writes it, so it can correct its own reading. */
function asReading(layout: Layout): PlanReading {
  return {
    floors: layout.floors.map((floor) => ({
      page: floor.page,
      name: floor.name,
      lines: floor.lines.filter((l) => l.kind === 'wall' || l.kind === 'door' || l.kind === 'window').map((l) => {
        const [dx, dy] = [l.x2 - l.x1, l.y2 - l.y1];
        const [nx, ny] = l.flip ? [dy, -dx] : [-dy, dx];
        const opens = Math.abs(nx) > Math.abs(ny) ? (nx > 0 ? 'E' : 'W') : ny > 0 ? 'S' : 'N';
        return {
          kind: l.kind, from: [mille(l.x1), mille(l.y1)], to: [mille(l.x2), mille(l.y2)],
          ...(l.kind === 'door' ? { opens } : {}), ...(l.entrance ? { entrance: true } : {}),
        };
      }),
      rooms: floor.rooms.flatMap((room) => {
        if (!room.box) return [];
        const { x, y, w, h } = room.box;
        const arrow = (a: StairArrow) => ({ flow: a.flow, path: a.path.map(([u, v]) => [mille(x + u * w), mille(y + v * h)]) });
        return [{
          name: room.name, type: room.type, box: milleBox(room.box), w: room.w, d: room.d,
          dimensionSource: room.status === 'drawing_verified' ? 'written' : 'estimated', question: room.question,
          ...(room.stairs ? { stairs: { ...arrow(room.stairs), more: (room.stairs.more ?? []).map(arrow), middle: room.stairs.middle } } : {}),
        }];
      }),
      items: floor.items.map((item) => ({ type: item.type, box: milleBox(item.box), front: item.front })),
      columns: floor.columns.flatMap((c) => (c.box ? [{ shape: c.shape, box: milleBox(c.box), w: c.w, d: c.d }] : [])),
      // A default was never read off the drawing, so it is not handed back as if it had been.
      ...(floor.levelsStatus === 'drawing_verified' ? { wallHeight: floor.wallHeight, wallThickness: floor.wallThickness, ffl: floor.ffl } : {}),
      entranceQuestion: floor.entranceQuestion, unsure: floor.unsure,
    })),
  };
}

const marksIn = (layout: Layout) => layout.floors.reduce((n, f) => n + f.rooms.length + f.lines.length + f.items.length, 0);

/**
 * The AI compares its first reading, drawn over the plan, with the plan
 * itself and corrects it. The first reading stands if this fails or comes
 * back with most of it missing.
 */
export async function recheckPlan(files: PlanFile[], first: Layout, overlays: PlanFile[], userId?: string, detail?: string): Promise<Layout> {
  const prompt = [
    await readingPrompt(),
    `\nSECOND LOOK. The first ${files.length} image(s) are the plan. The next ${overlays.length} are your first reading drawn on top of the same pages: walls red, doors orange, windows blue, rooms in their own colours with their names, furniture green, columns black.`,
    'Compare them closely. Find every misplaced, missing, doubled or extra wall, door, window, room, stair arrow, item and column, and every wrong name, and return the corrected FULL JSON. Keep what is already right unchanged, and include "scale" again.',
    `First reading: ${JSON.stringify(asReading(first))}`,
  ].join('\n');
  const second = layoutFrom(await readPlan(prompt, readingOptions([...files, ...overlays], 'Floor plan second look', userId, detail)), files);
  if (marksIn(second) < marksIn(first) * 0.6) throw new GeminiError('The second look lost part of the plan.', 502, false);
  return second;
}

/** The same space listed twice is one space. */
function onceEach<T extends { box: Box | null; type?: unknown }>(rooms: T[]): T[] {
  return rooms.filter((room, i) => !rooms.slice(0, i).some((other) => room.box && other.box && other.type === room.type && overlap(room.box, other.box) > 0.7));
}

function layoutFrom(raw: PlanReading, files: PlanFile[]): Layout {
  const floors = (raw.floors ?? []).map((floor) => {
    const page = Math.min(files.length - 1, Math.max(0, Number(floor.page) || 0));
    const aspect = (files[page]?.width || 1) / (files[page]?.height || 1);
    const lines = readLines(floor.lines);
    const read = onceEach((floor.rooms ?? []).map((room) => ({ ...room, stairs: room.stairs, dimensionSource: room.dimensionSource, box: readBox(room.box) })));
    const closed = enclose(lines, read);
    const rooms = read.map((room) => ({
      ...room,
      // The walls as drawn stand for themselves; a room adds its own only when they were not read.
      ...(closed ? { walls: false } : {}),
      stairs: readStairs(room.stairs, room.box),
    }));
    // One scale for the whole drawing: its longest written dimension, unless the rooms' written sizes disagree.
    const sizes = (from: ReadRoom[]) => from.flatMap((r) => {
      const at = r.box as unknown as Box | null;
      return at ? [Number(r.w) / at.w, (Number(r.d) / at.h) * aspect] : [];
    }).filter((n) => Number.isFinite(n) && n > 0);
    const written = sizes(rooms.filter((r) => r.dimensionSource === 'written') as unknown as ReadRoom[]);
    const all = sizes(rooms as unknown as ReadRoom[]);
    const measured = readScale(floor.scale, aspect);
    const byRooms = written.length >= 4 ? median(written) : 0;
    const agreed = measured && (!byRooms || Math.abs(measured / byRooms - 1) < 0.25);
    const scale = agreed ? round(measured) : all.length ? round(byRooms || median(all)) : measured && round(measured);
    const columns = (floor.columns ?? []).map((column) => ({ ...column, box: readBox(column.box) }));
    const items = (floor.items ?? []).map((item) => ({ ...item, box: readBox(item.box) }));
    return {
      name: floor.name, page, aspect, scale, rooms, columns, lines, items, unsure: floor.unsure,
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
// Everything else on the drawing that looks like one marked thing
// ─────────────────────────────────────────────────────────────────────────

export const SIMILAR_KINDS = ['room', 'column', 'item', 'door', 'window'] as const;
export interface Likeness { kind: (typeof SIMILAR_KINDS)[number]; label: string; box: Box }
export interface Found { box: Box; front?: PlanItem['front']; line?: Pick<PlanLine, 'x1' | 'y1' | 'x2' | 'y2' | 'flip'> }

const SIMILAR_SCHEMA = {
  type: 'OBJECT',
  properties: {
    found: {
      type: 'ARRAY',
      items: {
        type: 'OBJECT',
        properties: {
          box: BOX_SCHEMA,
          front: { type: 'STRING', enum: [...FRONTS] },
          from: POINT_SCHEMA,
          to: POINT_SCHEMA,
          opens: { type: 'STRING', enum: [...FRONTS] },
        },
        required: ['box'],
      },
    },
  },
  required: ['found'],
};

export async function findSimilar(file: PlanFile, like: Likeness, sample: string | undefined, userId?: string, detail?: string): Promise<Found[]> {
  const opening = like.kind === 'door' || like.kind === 'window';
  const prompt = [
    `Image 1 is a floor plan. One ${like.kind === 'item' ? 'piece of furniture' : like.kind === 'room' ? 'element' : like.kind} on it is marked: "${like.label}", inside the box [${milleBox(like.box).join(', ')}] ([ymin, xmin, ymax, xmax], 0..1000 of the full image).`,
    sample ? 'Image 2 is a close-up of that marked element.' : '',
    'Find EVERY other element on the plan drawn with the same symbol or shape: same kind of thing and similar size. It may be rotated or mirrored. Check the whole drawing, row by row.',
    'Give each one a tight box in the same coordinates. Do not repeat the marked one, do not list the same element twice, and leave out anything that is a different thing or that you are not confident about.',
    like.kind === 'item' ? '"front" is the side it is used from, away from the wall behind it: N is up on the drawing, E right, S down, W left.' : '',
    opening ? 'Also give "from" and "to" as [x, y], the two jambs on the centre line of the wall. For a door, "from" is the hinge jamb and "opens" is the side of the wall the swing arc is drawn on.' : '',
    'Return ONLY JSON: {"found":[...]}. If there is no other one, return {"found":[]}.',
  ].filter(Boolean).join('\n');
  const answer = await geminiClient.generateJSON<{ found?: Array<{ box?: number[]; front?: string } & ReadLine> }>(prompt, {
    images: [{ mimeType: file.mimeType, data: file.data }, ...(sample ? [{ mimeType: 'image/jpeg', data: sample }] : [])],
    responseSchema: SIMILAR_SCHEMA,
    temperature: 0.1,
    maxOutputTokens: 16384,
    model: PLAN_MODEL,
    feature: 'Floor plan find similar',
    detail,
    userId,
    timeoutMs: 55_000,
    maxRetries: 0,
  });
  const out: Found[] = [];
  for (const one of (answer.found ?? []).slice(0, 150)) {
    const line = opening ? readLines([{ ...one, kind: like.kind }])[0] : undefined;
    const at = box(readBox(one.box) ?? (line && { x: Math.min(line.x1!, line.x2!), y: Math.min(line.y1!, line.y2!), w: Math.abs(line.x2! - line.x1!), h: Math.abs(line.y2! - line.y1!) }));
    if (!at || (opening && !line) || [like.box, ...out.map((o) => o.box)].some((other) => overlap(other, at) > 0.5)) continue;
    out.push({
      box: at,
      ...(FRONTS.includes(one.front as PlanItem['front']) ? { front: one.front as PlanItem['front'] } : {}),
      ...(line ? { line: { x1: share(line.x1), y1: share(line.y1), x2: share(line.x2), y2: share(line.y2), flip: line.flip } } : {}),
    });
  }
  return out;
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
const summary = (t: TileRow): TileSummary => ({ ...t, imageUrl: normalizeDriveImageUrl(t.imageUrl), brand: t.brand.name });

/** The file of a picture kept on this server, or null if it is not there. */
function extractedFile(imageUrl: string): string | null {
  const root = path.resolve(config.catalog.extractedDir);
  const file = path.resolve(root, decodeURIComponent(imageUrl.slice('/static/extracted/'.length)));
  return file.startsWith(root + path.sep) && fs.existsSync(file) ? file : null;
}

/** Can this tile's picture be shown at all? One that cannot is never suggested. */
function hasPicture({ imageUrl }: { imageUrl: string | null }): boolean {
  if (!imageUrl) return false;
  return imageUrl.startsWith('/static/extracted/') ? !!extractedFile(imageUrl) : /^https?:\/\//i.test(imageUrl);
}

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
  const pool = (await prisma.tile.findMany({
    where: { inStock: true, imageUrl: { not: null } },
    select: TILE_SELECT,
    orderBy: { createdAt: 'desc' },
    take: 2000,
  })).filter(hasPicture);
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
  return rows.filter(hasPicture).map(summary);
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
export async function chooseTiles(layout: Layout, whole: Pick<Brief, 'themes' | 'colours'>, userId?: string, detail?: string): Promise<Layout> {
  const rows = (await prisma.tile.findMany({
    where: { inStock: true, imageUrl: { not: null } },
    select: TILE_SELECT,
    orderBy: { createdAt: 'desc' },
    take: 2000,
  })).filter(hasPicture);
  if (rows.length === 0) throw AppError.badRequest('The catalog has no tiles with pictures yet.');

  const rooms = layout.floors.flatMap((f) => f.rooms).filter((r) => !NOT_TILED.includes(r.type));
  // A manageable shortlist: what matches the answers first.
  const wanted = [...whole.themes, ...whole.colours, ...rooms.flatMap((r) => [...r.brief.colours, ...r.brief.themes, r.brief.size])].filter(Boolean).map((w) => w.toLowerCase());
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
    whole.themes.length || whole.colours.length
      ? `The whole plan: themes ${whole.themes.join(', ') || 'your choice'}; colours ${whole.colours.join(', ') || 'your choice'}. A space with its own themes or colours follows its own.`
      : '',
    'Where a space names no theme or colour, decide it yourself: one coherent scheme for the whole plan, suited to what each space is used for.',
    'Floors need floor-suitable tiles (BASE or LARGE_FORMAT_BASE where possible); avoid BORDER tiles. Bathrooms and balconies need matte or anti-skid floors when the catalog says so.',
    'Return ONLY JSON: {"rooms":[{"id":"r1","floor":[12,40,7],"wall":[3,8,21]}]}, where the numbers are catalog ids.',
    own ? `\nTHE STUDIO'S INSTRUCTIONS (follow them over the general rules):\n${own}` : '',
    '\nSPACES:',
    JSON.stringify(rooms.map((r) => ({
      id: r.id, name: r.name, type: r.type, areaM2: areaOf(r),
      themes: r.brief.themes, colours: r.brief.colours, size: r.brief.size || undefined, note: r.brief.note || undefined, match: r.brief.match,
    }))),
    '\nCATALOG:',
    // Short numbers instead of database ids: far less for the AI to read and write, so it answers sooner.
    JSON.stringify(shortlist.map((t, i) => ({
      id: i + 1, name: t.name, size: t.size, type: t.type, finish: t.finish, colour: t.colorTone,
      material: t.material, collection: t.collection, brand: t.brand.name,
    }))),
  ].join('\n');

  const answer = await geminiClient.generateJSON<{ rooms?: Array<{ id: string; floor?: number[]; wall?: number[] }> }>(prompt, {
    temperature: 0.3,
    maxOutputTokens: 32768,
    model: PLAN_MODEL,
    feature: 'Floor plan tile selection',
    detail,
    userId,
    timeoutMs: 55_000,
    maxRetries: 0,
  });

  const picks = (list: number[] | undefined) => [...new Set((Array.isArray(list) ? list : []).flatMap((n) => shortlist[Number(n) - 1]?.id ?? []))].slice(0, OPTIONS_PER_SURFACE);
  for (const room of rooms) {
    const picked = answer.rooms?.find((r) => r.id === room.id);
    const floor = picks(picked?.floor);
    const wall = picks(picked?.wall);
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
 * another origin that sends no CORS header, and Drive sends none. Comes
 * back as the reason, in words, when there is no picture to be had.
 */
export async function tilePicture(imageUrl: string | null | undefined, width?: number): Promise<Picture | string> {
  if (!imageUrl) return 'This tile has no picture in the catalog.';
  if (imageUrl.startsWith('/static/extracted/')) {
    const file = extractedFile(imageUrl);
    if (!file) return 'This tile’s picture file is no longer on the server.';
    const ext = path.extname(file).slice(1).toLowerCase();
    return { bytes: fs.readFileSync(file), mimeType: `image/${ext === 'jpg' ? 'jpeg' : ext || 'jpeg'}` };
  }
  if (!/^https?:\/\//i.test(imageUrl)) return 'This tile’s picture address in the catalog cannot be opened.';
  const driveId = driveFileIdFromUrl(imageUrl);
  if (driveId) return drivePicture(driveId, width);
  const got = await fetchReferenceImage(imageUrl);
  return got && got.bytes.length <= MAX_PICTURE_BYTES ? got : 'This tile’s picture could not be downloaded from its address.';
}

/** A reply carries at most this much of any one small picture. */
const MAX_SMALL_BYTES = 300_000;

/** Small pictures of several tiles in one answer: one request each would soon reach the request limit. */
export async function smallPictures(ids: string[]): Promise<Record<string, { src?: string; reason?: string }>> {
  const tiles = await prisma.tile.findMany({ where: { id: { in: ids } }, select: { id: true, imageUrl: true } });
  const found = await Promise.all(tiles.map(async ({ id, imageUrl }) => {
    const got = await tilePicture(imageUrl, 400);
    if (typeof got === 'string') return [id, { reason: got }] as const;
    if (got.bytes.length > MAX_SMALL_BYTES) return [id, { reason: 'This tile’s picture is too large for a small preview.' }] as const;
    return [id, { src: `data:${got.mimeType};base64,${got.bytes.toString('base64')}` }] as const;
  }));
  return Object.fromEntries(found);
}

async function readTileImage(imageUrl: string): Promise<Picture | null> {
  const got = await tilePicture(imageUrl);
  return typeof got === 'string' ? null : got;
}

export function newToken(): string {
  return crypto.randomBytes(24).toString('base64url');
}
