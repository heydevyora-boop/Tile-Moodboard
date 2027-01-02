/**
 * The drawing editor of Floor Plan 3D's mark-up step.
 *
 * Everything is drawn over the uploaded plan and kept on the floor itself,
 * so what is marked here is what the 3D view builds: blocks of any shape,
 * walls and where there is none, doors, windows, columns, the way stairs
 * run, text with arrows, and dimensions.
 */
import { timing } from './floorplan-loading.js';
import {
  outline, sidesOf, side, along, straightPath, SIDES, pushSide, pullCorner, isSquareCorner, cutOut, cutInTwo, lineOutside, arrowsOf,
} from './floorplan-geometry.js';

const NS = 'http://www.w3.org/2000/svg';
const W = 1000;
const TOOLS = [
  ['select', 'Select', 'Tap a mark to open it. While it is open, drag it, pull its handles, or double-click a side to add a corner. Tap ✓ or anywhere else to set it.'],
  ['rect', 'Rectangle', 'Tap the plan to place a block, or drag its exact size.'],
  ['square', 'Square', 'Tap the plan to place a square, or drag its exact size.'],
  ['circle', 'Circle', 'Tap the plan to place a circle, or drag its exact size.'],
  ['shape', 'Free shape', 'Click each corner of the space. Click the first corner again to finish.'],
  ['cut', 'Cut', 'Click a wall or the side of a block to cut it there. Or drag a line right across a block to cut it in two.'],
  ['trim', 'Cut out', 'Drag a box over the part to remove: a corner, a piece of a side, or a stretch of wall.'],
  ['text', 'Text', 'Click to write text, or drag from the text to what it points at for an arrow.'],
  ['wall', 'Wall', 'Tap to place a wall and pull its ends, or drag it from end to end.'],
  ['gap', 'No wall', 'Drag along a wall, or click one side of a block, where there is no wall.'],
  ['door', 'Door', 'Tap where the door is, or drag its exact width. Near a wall it sits on the wall.'],
  ['entrance', 'Entrance', 'Tap where the main entrance is, or drag its exact width. Near a wall it sits on the wall.'],
  ['window', 'Window', 'Tap where the window is, or drag its exact width. Near a wall it sits on the wall.'],
  ['stairs', 'Stairs', 'Tap to place stairs, or drag a block over them. Then choose up or down on the right.'],
  ['column', 'Column', 'Tap to place a column, or drag over it.'],
  ['item', 'Furniture', 'Tap to place furniture, or drag over it. Then choose what it is and which way it faces.'],
  ['dim', 'Dimension', 'Drag from end to end to measure, or tap and pull the ends. Type the length written on the plan to set the scale.'],
];
/** Each tool as a picture, drawn in a 24 by 24 square. */
const ICONS = {
  select: '<path d="M6 3l12 9-5.2 1.1L16 19l-2.6 1.3-3-6L6 17.5z"/>',
  rect: '<rect x="3" y="6" width="18" height="12"/>',
  square: '<rect x="5" y="5" width="14" height="14"/>',
  circle: '<circle cx="12" cy="12" r="8"/>',
  shape: '<path d="M4 8l7-4 9 5-3 11H6z"/><path class="dot" d="M4 8h.01M11 4h.01M20 9h.01M17 20h.01M6 20h.01"/>',
  cut: '<circle cx="6" cy="6.5" r="2.5"/><circle cx="6" cy="17.5" r="2.5"/><path d="M8 8l12 9M8 16L20 7"/>',
  trim: '<path d="M4 4h9v7h7v9H4z"/><path d="M16 4h4v4" stroke-dasharray="2 2"/>',
  text: '<path d="M5 7V5h14v2M12 5v14M9 19h6"/>',
  wall: '<path d="M3 8h18v8H3zM3 12h18M9 8v4M15 8v4M6 12v4M12 12v4M18 12v4"/>',
  gap: '<path d="M2 12h5M17 12h5"/><path d="M9 12h6" stroke-dasharray="1.5 2"/><path d="M7 8v8M17 8v8"/>',
  door: '<path d="M4 20V5a15 15 0 0 1 15 15z"/>',
  entrance: '<path d="M11 4h8v16h-8M3 12h11M10 8l4 4-4 4"/>',
  window: '<rect x="4" y="4" width="16" height="16"/><path d="M12 4v16M4 12h16"/>',
  stairs: '<path d="M3 20h4.5v-4H12v-4h4.5V8H21V4"/>',
  column: '<path d="M6 4h12M6 20h12M8.5 4v16M15.5 4v16"/>',
  item: '<path d="M5 11V7a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v4M3 11h3v4h12v-4h3v7H3zM6 18v2M18 18v2"/>',
  dim: '<path d="M3 7v10M21 7v10M4 12h16M7 9l-3 3 3 3M17 9l3 3-3 3"/>',
};
const icon = (id) => '<svg viewBox="0 0 24 24" aria-hidden="true">' + ICONS[id] + '</svg>';
const BLOCKS = ['rect', 'square', 'circle', 'stairs', 'column', 'item'];
const LINE_TOOLS = ['wall', 'gap', 'door', 'entrance', 'window', 'dim'];
const INK = { wall: '#2b2622', gap: '#ffffff', door: '#a8552a', entrance: '#8e2fc4', window: '#1f86c9', dim: '#1d4fd7' };
const ITEMS = [['slider_cassette', 'Sliding cassette'], ['book_cassette', 'Book cassette'], ['low_cassette', 'Low cassette'], ['sofa', 'Sofa'], ['chair', 'Chair'], ['table', 'Table'], ['desk', 'Desk'], ['counter', 'Counter'], ['shelf', 'Shelf'], ['plant', 'Plant'], ['basin', 'Wash basin'], ['wc', 'WC'], ['bed', 'Bed'], ['wardrobe', 'Wardrobe'], ['kitchen', 'Kitchen counter'], ['car', 'Car']];
/** Which way a piece faces, as a point on the edge of its box. */
const FRONTS = { N: [0.5, 0], E: [1, 0.5], S: [0.5, 1], W: [0, 0.5] };
const NAMES = { wall: 'Wall', gap: 'No wall here', door: 'Door', window: 'Window', dim: 'Dimension' };
/** Sizes in metres of what one tap places. */
const USUAL = { door: 0.9, entrance: 1.2, window: 1.5, wall: 2, dim: 2 };
const USUAL_BLOCK = { rect: [4, 3], square: [3, 3], circle: [2.5, 2.5], stairs: [2.5, 4], column: [0.4, 0.4], item: [1.5, 0.8] };
/** What a name says the space is, when the studio has not chosen a kind. */
const WORDS = [
  [/wash ?room|toilet|bath|\bwc\b/i, 'bathroom'], [/stair/i, 'staircase'], [/\blift|elevator/i, 'lift'], [/bed ?room/i, 'bedroom'],
  [/kitchen/i, 'kitchen'], [/pantry/i, 'pantry'], [/dining/i, 'dining'], [/drawing|living/i, 'living'], [/utility/i, 'utility'],
  [/balcony|terrace|veranda/i, 'balcony'], [/parking|garage/i, 'parking'], [/garden|landscape/i, 'garden'], [/mandir|pooja|temple/i, 'pooja'],
  [/office|cabin\b/i, 'office'], [/study/i, 'study'], [/passage|corridor/i, 'passage'], [/reception|lobby/i, 'lobby'], [/sitting/i, 'sitting'],
  [/cabinet|cassett?e|counter|display|table|sofa|wardrobe/i, 'furniture'],
];

const clamp = (n, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, n));
const round = (n) => Math.round(n * 100) / 100;
const fine = (n) => Math.round(n * 10000) / 10000;
const far = (a, b) => Math.hypot(b[0] - a[0], b[1] - a[1]);
const MAX_ARROWS = 4;
/** How much of two boxes is the same place, 0..1. */
const overlap = (a, b) => {
  const w = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x);
  const h = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y);
  return w > 0 && h > 0 ? (w * h) / (a.w * a.h + b.w * b.h - w * h) : 0;
};
const newId = (letter) => letter + Date.now().toString(36) + Math.random().toString(36).slice(2, 5);

/** 4.34 m, or 14'3" */
export function showLength(m, unit) {
  if (unit === 'm') return m.toFixed(2) + ' m';
  const inches = Math.round(m / 0.0254);
  return Math.floor(inches / 12) + "'" + (inches % 12) + '"';
}

/** Metres from "14'3\"", "14 ft 3 in", "4250 mm", "4.25 m", or a bare number in the unit shown. */
export function readLength(text, unit) {
  const s = String(text).trim().toLowerCase().replace(/[’′]/g, "'").replace(/[”″]|''/g, '"');
  const feet = s.match(/^(\d+(?:\.\d+)?)\s*(?:'|ft|feet)\s*-?\s*(?:(\d+(?:\.\d+)?)\s*(?:"|in|inch|inches)?)?$/);
  if (feet) return Number(feet[1]) * 0.3048 + Number(feet[2] || 0) * 0.0254;
  const plain = s.match(/^(\d+(?:\.\d+)?)\s*(mm|cm|m|"|in)?$/);
  if (!plain) return null;
  const size = { mm: 0.001, cm: 0.01, m: 1, '"': 0.0254, in: 0.0254 }[plain[2]] || (unit === 'm' ? 1 : 0.3048);
  return Number(plain[1]) * size || null;
}

/** The plan with what was read drawn over it, as a JPEG, for the AI to compare the two. */
export async function overlayOf(file, floor) {
  const image = new Image();
  image.src = 'data:' + file.mimeType + ';base64,' + file.data;
  await image.decode();
  const fit = Math.min(1, 1800 / Math.max(image.naturalWidth, image.naturalHeight));
  const canvas = document.createElement('canvas');
  const [w, h] = [canvas.width, canvas.height] = [image.naturalWidth, image.naturalHeight].map((n) => Math.round(n * fit));
  const g = canvas.getContext('2d');
  const thick = Math.max(3, w / 320);
  const size = Math.max(11, w / 95);
  g.font = '600 ' + size + 'px sans-serif';
  g.drawImage(image, 0, 0, w, h);
  const label = (text, x, y, ink) => { g.lineWidth = size / 3; g.strokeStyle = '#fff'; g.strokeText(text, x, y); g.fillStyle = ink; g.fillText(text, x, y); };
  const line = (points, ink) => {
    g.strokeStyle = ink;
    g.lineWidth = thick;
    g.beginPath();
    points.forEach(([x, y], i) => (i ? g.lineTo(x * w, y * h) : g.moveTo(x * w, y * h)));
    g.stroke();
  };
  for (const { box, color, name, stairs } of floor.rooms) {
    if (!box) continue;
    g.fillStyle = color + '40';
    g.fillRect(box.x * w, box.y * h, box.w * w, box.h * h);
    label(name, box.x * w + 4, box.y * h + size + 2, '#111');
    for (const arrow of arrowsOf(stairs)) {
      const path = arrow.path.map(([u, v]) => [box.x + u * box.w, box.y + v * box.h]);
      line(path, '#c020c0');
      label(arrow.flow === 'down' ? 'DOWN starts here' : 'UP starts here', path[0][0] * w, path[0][1] * h, '#c020c0');
    }
  }
  for (const { box, type, front } of floor.items) {
    g.strokeStyle = '#008c5a';
    g.lineWidth = thick * 0.7;
    g.strokeRect(box.x * w, box.y * h, box.w * w, box.h * h);
    label(type + ' ' + front, box.x * w + 2, (box.y + box.h) * h - 3, '#005a3c');
  }
  for (const { box } of floor.columns) if (box) { g.fillStyle = '#000'; g.fillRect(box.x * w, box.y * h, box.w * w, box.h * h); }
  for (const l of floor.lines) {
    line([[l.x1, l.y1], [l.x2, l.y2]], { door: '#f08c00', window: '#006edc' }[l.kind] || '#dc1e1e');
    if (l.kind === 'door') label(l.entrance ? 'entrance, hinge' : 'hinge', l.x1 * w, l.y1 * h, '#a04a00');
  }
  return canvas.toDataURL('image/jpeg', 0.8).split(',')[1];
}

export function createEditor(host, { plan, floorIndex, types, colours, esc, ui, onChange, onSave, onSimilar }) {
  const floor = () => plan.layout.floors[floorIndex];
  const file = plan.files[floor().page];
  const H = W / floor().aspect;
  const off = new AbortController();
  const undo = [];
  const redo = [];
  let tool = 'select';
  let colour = null;
  let sel = ui.room ? { kind: 'room', id: ui.room } : null;
  /** Several marks of one kind selected together, as {kind, id}. */
  let group = [];
  /** The corner last taken hold of on the selected block. */
  let spot = null;
  /** The last press with the select tool, to tell a double-click. */
  let pressed = null;
  let pen = null;
  let ghost = null;
  let zoom = 1;
  let k = 1;
  let typing = null;

  for (const list of ['lines', 'notes', 'columns', 'items']) floor()[list] = floor()[list] || [];
  if (!floor().scale) {
    floor().scale = 15;
    floor().scaleSet = false;
    floor().rooms.forEach(measure);
  }

  host.innerHTML = '<div class="ed-bar" id="edTools">' + TOOLS.map(([id, label]) => '<button type="button" class="ed-tool" data-tool="' + id + '">' + icon(id) + '<span>' + label + '</span></button>').join('') + '</div>' +
    '<div class="ed-bar"><label class="ed-colour">Colour<input type="color" id="edColour" value="#8e2fc4"></label>' +
    '<button type="button" class="chip" id="edUndo">Undo</button><button type="button" class="chip" id="edRedo">Redo</button>' +
    '<button type="button" class="chip" id="edOut" aria-label="Zoom out">−</button><button type="button" class="chip" id="edIn" aria-label="Zoom in">+</button>' +
    '<button type="button" class="chip" id="edUnit"></button><button type="button" class="chip" id="edClear">Clear all</button><button type="button" class="chip" id="edSave">Save</button></div>' +
    '<p class="ed-hint" id="edHint"></p>' +
    '<div class="markup"><div class="sheet-wrap"><div class="sheet" id="sheet"><img alt="Floor plan" draggable="false" src="data:' + esc(file.mimeType) + ';base64,' + file.data + '"></div></div><div class="side" id="side"></div></div>';
  const $ = (id) => host.querySelector('#' + id);
  const sheet = $('sheet');
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  svg.setAttribute('preserveAspectRatio', 'none');
  svg.setAttribute('class', 'ed-svg');
  sheet.appendChild(svg);

  // ---- positions: 0..1 on the drawing is what is stored, units are what is drawn ----

  const X = (x) => x * W;
  const Y = (y) => y * H;
  const unit = (p) => [X(p[0]), Y(p[1])];
  const share = (p) => [fine(clamp(p[0] / W)), fine(clamp(p[1] / H))];
  const perMetre = () => W / floor().scale;
  const length = (a, b) => Math.hypot(b[0] - a[0], b[1] - a[1]) / perMetre();

  function measure(room) {
    const f = floor();
    if (!f.scale || !room.box) return;
    room.x = round(room.box.x * f.scale);
    room.y = round((room.box.y / f.aspect) * f.scale);
    room.w = round(room.box.w * f.scale);
    room.d = round((room.box.h / f.aspect) * f.scale);
  }
  const pointsOf = (room) => outline(room).map(([u, v]) => [X(room.box.x + u * room.box.w), Y(room.box.y + v * room.box.h)]);
  const within = (box, p) => [fine((p[0] / W - box.x) / box.w), fine((p[1] / H - box.y) / box.h)];

  /** A stair arrow's line, in drawing units. */
  const arrowOn = (room, arrow) => arrow.path.map(([u, v]) => [X(room.box.x + u * room.box.w), Y(room.box.y + v * room.box.h)]);

  /** Give a space the outline through these points; its box is what they span. */
  function setOutline(room, points) {
    const xs = points.map((p) => p[0]);
    const ys = points.map((p) => p[1]);
    const box = { x: Math.min(...xs) / W, y: Math.min(...ys) / H };
    box.w = Math.max(0.005, Math.max(...xs) / W - box.x);
    box.h = Math.max(0.005, Math.max(...ys) / H - box.y);
    const edge = (n, from, long, full) => Math.min(Math.abs(n - from * full), Math.abs(n - (from + long) * full)) < 0.5;
    const plain = points.length === 4 && points.every((p) => edge(p[0], box.x, box.w, W) && edge(p[1], box.y, box.h, H));
    // Doors the AI read hang on the sides of a rectangle; once it is another shape they stand for themselves.
    if (!plain && room.box) readOpenings().filter((l) => l.read.room === room).forEach(adopt);
    const arrows = room.box ? arrowsOf(room.stairs).map((arrow) => [arrow, arrowOn(room, arrow)]) : [];
    room.box = box;
    if (plain) delete room.points;
    else room.points = points.map((p) => within(box, p));
    for (const [arrow, path] of arrows) arrow.path = path.map((p) => within(box, p).map((n) => clamp(n)));
    measure(room);
  }

  // ---- walls that a door, window or gap can sit on ----

  const walls = () => [
    ...floor().rooms.filter((r) => r.box).flatMap((r) => sidesOf(pointsOf(r))),
    ...floor().lines.filter((l) => l.kind === 'wall').map((l) => side(unit([l.x1, l.y1]), unit([l.x2, l.y2]))),
  ];

  /** The wall nearest to a point, within reach of it. */
  function wallAt(p, reach, direction) {
    let best = null;
    for (const s of walls()) {
      if (direction && Math.abs(direction[0] * s.dir[0] + direction[1] * s.dir[1]) < 0.94) continue;
      const at = along(s, p);
      if (at.t < -reach / 2 || at.t > s.length + reach / 2 || Math.abs(at.off) > reach) continue;
      if (!best || Math.abs(at.off) < best.off) best = { s, off: Math.abs(at.off), t: at.t };
    }
    return best;
  }
  const onWall = (s, t) => [s.a[0] + s.dir[0] * t, s.a[1] + s.dir[1] * t];
  /** Same distance the 3D allows, or a comfortable click, whichever is less strict. */
  const reach = () => Math.max(0.4 * perMetre(), 12 * k);
  const isSeated = (l) => {
    const [a, b] = [unit([l.x1, l.y1]), unit([l.x2, l.y2])];
    return !!wallAt([(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], 0.4 * perMetre(), side(a, b).dir);
  };

  const straighten = (from, to) => {
    const dx = Math.abs(to[0] - from[0]);
    const dy = Math.abs(to[1] - from[1]);
    // Only a hand's wobble is straightened; a wall drawn at a slight slant stays so.
    if (dy < Math.min(dx * 0.08, 5 * k)) return [to[0], from[1]];
    if (dx < Math.min(dy * 0.08, 5 * k)) return [from[0], to[1]];
    return to;
  };

  /** Doors and windows the AI read belong to a room; here they look like the drawn ones. */
  function readOpenings() {
    const out = [];
    for (const room of floor().rooms) {
      if (!room.box || room.points) continue;
      const sides = sidesOf(pointsOf(room));
      for (const kind of ['door', 'window']) {
        room[kind + 's'].forEach((o, index) => {
          const s = sides.find((item) => item.name === o.wall);
          if (!s) return;
          const wide = Math.min(o.width * perMetre(), s.length * 0.9);
          const middle = (o.wall === 'south' || o.wall === 'west' ? 1 - o.at : o.at) * s.length;
          const from = clamp(middle - wide / 2, 0, s.length - wide);
          // Seen from outside, a left hinge is at the far end of the side.
          const [a, b] = o.hand === 'left' ? [from + wide, from] : [from, from + wide];
          const [p, q] = [share(onWall(s, a)), share(onWall(s, b))];
          out.push({ id: room.id + '_' + kind + index, kind, x1: p[0], y1: p[1], x2: q[0], y2: q[1], entrance: o.entrance, flip: (o.hand === 'left') !== (o.swing === 'out'), read: { room, list: kind + 's', item: o } });
        });
      }
    }
    return out;
  }

  /** Once it is touched, an opening read by the AI becomes one of the studio's own. */
  function adopt(line) {
    if (!line.read) return line;
    const { room, list, item } = line.read;
    const mine = { id: newId('l'), kind: line.kind, x1: line.x1, y1: line.y1, x2: line.x2, y2: line.y2 };
    if (line.entrance) mine.entrance = true;
    if (line.flip) mine.flip = true;
    room[list] = room[list].filter((o) => o !== item);
    floor().lines.push(mine);
    return mine;
  }

  function onlyEntrance(line) {
    floor().lines.forEach((l) => { delete l.entrance; });
    floor().rooms.forEach((r) => r.doors.forEach((d) => { delete d.entrance; }));
    line.entrance = true;
    floor().entranceQuestion = '';
  }

  // ---- history ----

  const snapshot = () => JSON.stringify(floor());
  /** Call before changing anything. */
  function remember(before = snapshot()) {
    undo.push(before);
    if (undo.length > 60) undo.shift();
    redo.length = 0;
    onChange();
  }
  function travel(from, to) {
    if (!from.length) return;
    to.push(snapshot());
    plan.layout.floors[floorIndex] = JSON.parse(from.pop());
    if ((sel && !selected()) || group.length) select(null);
    spot = null;
    onChange();
    draw();
    panel();
  }

  // ---- selection ----

  const LISTS = { room: 'rooms', line: 'lines', note: 'notes', column: 'columns', item: 'items' };
  const selected = () => sel && floor()[LISTS[sel.kind]].find((item) => item.id === sel.id);
  function select(next) {
    sel = next;
    group = [];
    spot = null;
    ui.room = next && next.kind === 'room' ? next.id : null;
  }
  /** The mark is as it should be: put it down. Nothing moves it until it is tapped again. */
  function letGo() {
    select(null);
    draw();
    panel();
    hint('Set. Tap it to change it again, or pick the next shape.');
  }
  const isOn = (kind, id) => [sel, ...group].some((one) => one && one.kind === kind && one.id === id);
  const grouped = () => group.map(({ kind, id }) => floor()[LISTS[kind]].find((item) => item.id === id)).filter(Boolean);

  function removeSelected() {
    const gone = group.length ? grouped() : [selected()].filter(Boolean);
    if (!gone.length) return;
    remember();
    const key = LISTS[(sel || group[0]).kind];
    floor()[key] = floor()[key].filter((item) => !gone.includes(item));
    select(null);
    draw();
    panel();
  }

  // ---- drawing on screen ----

  function add(name, attrs, parent = svg, text) {
    const el = document.createElementNS(NS, name);
    for (const [key, value] of Object.entries(attrs)) if (value !== undefined && value !== null) el.setAttribute(key, value);
    if (text !== undefined) el.textContent = text;
    parent.appendChild(el);
    return el;
  }
  const poly = (points) => points.map((p) => p.map((n) => n.toFixed(1)).join(',')).join(' ');
  const arrowHead = (from, to, size) => {
    const a = Math.atan2(to[1] - from[1], to[0] - from[0]);
    return [to, [to[0] - size * Math.cos(a - 0.45), to[1] - size * Math.sin(a - 0.45)], [to[0] - size * Math.cos(a + 0.45), to[1] - size * Math.sin(a + 0.45)]];
  };

  /** Text on a white rounded plate. */
  function plate(parent, lines, x, y, size, colourOf, attrs = {}) {
    const g = add('g', attrs, parent);
    const rect = add('rect', { fill: '#fff', stroke: colourOf, 'stroke-width': size * 0.14, rx: size * 0.5 }, g);
    const text = add('text', { 'font-size': size, 'text-anchor': 'middle', fill: '#1a1512', 'font-weight': 600 }, g);
    lines.forEach((line, i) => add('tspan', { x, y: y + (i - (lines.length - 1) / 2) * size * 1.2 + size * 0.35 }, text, line || ' '));
    const box = text.getBBox();
    for (const [key, value] of Object.entries({ x: box.x - size * 0.5, y: box.y - size * 0.25, width: box.width + size, height: box.height + size * 0.5 })) rect.setAttribute(key, value);
    return g;
  }

  function drawStairs(g, room) {
    const tone = '#d9730d';
    if (room.stairs.middle) plate(g, [room.stairs.middle === 'hall' ? 'HALL' : 'OPEN'], X(room.box.x + room.box.w / 2), Y(room.box.y + room.box.h / 2) + (arrowsOf(room.stairs).length % 2 ? 20 * k : 0), 10 * k, room.stairs.middle === 'hall' ? '#2f7d4f' : '#6b6f76');
    for (const arrow of arrowsOf(room.stairs)) drawArrow(g, arrowOn(room, arrow), arrow.flow, tone);
  }

  function drawArrow(g, path, flow, tone) {
    add('polyline', { points: poly(path), fill: 'none', stroke: tone, 'stroke-width': 3 * k, 'stroke-linejoin': 'round' }, g);
    add('circle', { cx: path[0][0], cy: path[0][1], r: 4 * k, fill: tone }, g);
    add('polygon', { points: poly(arrowHead(path[path.length - 2], path[path.length - 1], 13 * k)), fill: tone }, g);
    const middle = path[Math.floor((path.length - 1) / 2)];
    const next = path[Math.floor((path.length - 1) / 2) + 1];
    plate(g, [flow === 'down' ? 'DOWN' : 'UP'], (middle[0] + next[0]) / 2, (middle[1] + next[1]) / 2, 10 * k, tone);
  }

  function drawLine(line, parent = svg) {
    const [a, b] = [unit([line.x1, line.y1]), unit([line.x2, line.y2])];
    const on = isOn('line', line.id);
    const g = add('g', { 'data-line': line.id, class: 'ed-item' + (on ? ' on' : '') }, parent);
    const ink = line.entrance ? INK.entrance : INK[line.kind];
    const s = side(a, b);
    const normal = [-s.dir[1], s.dir[0]];
    if (line.kind === 'wall') add('line', { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: ink, 'stroke-width': Math.max(4 * k, floor().wallThickness * perMetre() || 0) }, g);
    if (line.kind === 'gap') {
      add('line', { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: ink, 'stroke-width': 9 * k }, g);
      add('line', { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: '#d23c3c', 'stroke-width': 2 * k, 'stroke-dasharray': `${6 * k} ${5 * k}` }, g);
    }
    if (line.kind === 'window') {
      add('line', { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: ink, 'stroke-width': 8 * k }, g);
      add('line', { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: '#fff', 'stroke-width': 3 * k }, g);
    }
    if (line.kind === 'door') {
      const turn = line.flip ? -1 : 1;
      const open = [a[0] + normal[0] * s.length * turn, a[1] + normal[1] * s.length * turn];
      add('line', { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: '#fff', 'stroke-width': 7 * k }, g);
      add('path', { d: `M${b[0]} ${b[1]} A${s.length} ${s.length} 0 0 ${turn > 0 ? 1 : 0} ${open[0]} ${open[1]} L${a[0]} ${a[1]} Z`, fill: ink + '22', stroke: ink, 'stroke-width': (line.entrance ? 3 : 2) * k }, g);
      if (line.entrance) plate(g, ['ENTRANCE'], (a[0] + b[0]) / 2 - normal[0] * 16 * k * turn, (a[1] + b[1]) / 2 - normal[1] * 16 * k * turn, 10 * k, ink);
    }
    if (line.kind === 'dim') {
      add('line', { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: ink, 'stroke-width': 1.5 * k }, g);
      add('polygon', { points: poly(arrowHead(a, b, 9 * k)), fill: ink }, g);
      add('polygon', { points: poly(arrowHead(b, a, 9 * k)), fill: ink }, g);
      plate(g, [showLength(length(a, b), ui.unit)], (a[0] + b[0]) / 2, (a[1] + b[1]) / 2, 11 * k, ink);
    }
    add('line', { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: 'transparent', 'stroke-width': 16 * k }, g);
    if (on && !group.length) for (const [end, p] of [[1, a], [2, b]]) handle(p, { 'data-end': end });
  }

  const handle = (p, attrs) => add('circle', { cx: p[0], cy: p[1], r: 7 * k, class: 'ed-handle', 'stroke-width': 2 * k, ...attrs });

  function draw() {
    k = W / (sheet.clientWidth || W);
    svg.textContent = '';
    const f = floor();
    // Small blocks lie over big ones, so each can be reached.
    for (const room of f.rooms.filter((r) => r.box).sort((a, b) => b.box.w * b.box.h - a.box.w * a.box.h)) {
      const on = isOn('room', room.id);
      const g = add('g', { 'data-room': room.id, class: 'ed-item mark' + (on ? ' on' : '') });
      const points = pointsOf(room);
      add('polygon', { points: poly(points), fill: room.color, 'fill-opacity': 0.28, stroke: room.color, 'stroke-width': (on ? 4 : 2.5) * k, 'stroke-linejoin': 'round' }, g);
      if (room.stairs && room.type === 'staircase') drawStairs(g, room);
      const size = 11 * k;
      const [bx, by] = [X(room.box.x), Y(room.box.y)];
      const label = add('text', { x: bx + 5 * k, y: by + 14 * k, 'font-size': size, 'font-weight': 700, class: 'ed-label', 'stroke-width': 3 * k }, g, (room.question ? '? ' : '') + room.name);
      if (Y(room.box.h) > 34 * k) add('text', { x: bx + 5 * k, y: by + 27 * k, 'font-size': size * 0.9, class: 'ed-label', 'stroke-width': 3 * k }, g, showLength(room.w, ui.unit) + ' × ' + showLength(room.d, ui.unit));
      // A name wider than its block is squeezed into it rather than spilling over the next one.
      const space = X(room.box.w) - 10 * k;
      if (label.getComputedTextLength() > space && space > 0) { label.setAttribute('textLength', space); label.setAttribute('lengthAdjust', 'spacingAndGlyphs'); }
    }
    for (const c of f.columns.filter((item) => item.box)) {
      const on = isOn('column', c.id);
      const g = add('g', { 'data-column': c.id, class: 'ed-item' + (on ? ' on' : '') });
      const box = [X(c.box.x), Y(c.box.y), X(c.box.w), Y(c.box.h)];
      const look = { fill: '#e01b1b', stroke: on ? '#1a1512' : '#8f0f0f', 'stroke-width': (on ? 3 : 1) * k };
      if (c.shape === 'circular') add('ellipse', { cx: box[0] + box[2] / 2, cy: box[1] + box[3] / 2, rx: box[2] / 2, ry: box[3] / 2, ...look }, g);
      else add('rect', { x: box[0], y: box[1], width: box[2], height: box[3], ...look }, g);
    }
    for (const piece of f.items) {
      const on = isOn('item', piece.id);
      const g = add('g', { 'data-piece': piece.id, class: 'ed-item' + (on ? ' on' : '') });
      const { x, y, w, h } = piece.box;
      add('rect', { x: X(x), y: Y(y), width: X(w), height: Y(h), rx: 2 * k, fill: '#c08a4a', 'fill-opacity': 0.4, stroke: '#7a5236', 'stroke-width': (on ? 3 : 1.5) * k }, g);
      // A dot on the side it is used from.
      const [fx, fy] = FRONTS[piece.front];
      add('circle', { cx: X(x + fx * w), cy: Y(y + fy * h), r: 3.2 * k, fill: '#7a5236' }, g);
    }
    const order = { wall: 0, gap: 1, window: 2, door: 3, dim: 4 };
    [...f.lines, ...readOpenings()].sort((a, b) => order[a.kind] - order[b.kind]).forEach((line) => drawLine(line));
    for (const note of f.notes) {
      const on = isOn('note', note.id);
      const g = add('g', { 'data-note': note.id, class: 'ed-item' + (on ? ' on' : '') });
      const at = unit([note.x, note.y]);
      const size = note.size * Math.max(1, k);
      if (note.to) {
        const to = unit(note.to);
        add('line', { x1: at[0], y1: at[1], x2: to[0], y2: to[1], stroke: note.color, 'stroke-width': size * 0.2 }, g);
        add('polygon', { points: poly(arrowHead(at, to, size * 0.9)), fill: note.color }, g);
      }
      plate(g, note.text.split('\n'), at[0], at[1], size, note.color);
      if (on && note.to && !group.length) handle(unit(note.to), { 'data-tip': 1 });
    }
    const item = selected();
    if (item && item.box) {
      const { x, y, w, h } = item.box;
      if (sel.kind === 'room') {
        const points = pointsOf(item);
        const many = points.length > 12;
        // One square, off the corner, to make the whole block bigger or smaller.
        const [cx, cy] = [Math.min(X(x + w) + 16 * k, W - 7 * k), Math.min(Y(y + h) + 16 * k, H - 7 * k)];
        add('rect', { x: cx - 6 * k, y: cy - 6 * k, width: 12 * k, height: 12 * k, class: 'ed-handle', 'stroke-width': 2 * k, 'data-corner': '11' });
        if (!many) points.forEach((p, i) => {
          const s = side(p, points[(i + 1) % points.length]);
          if (s.length > 36 * k) handle(onWall(s, s.length / 2), { 'data-side': i, r: 5 * k, class: 'ed-handle ed-side' });
        });
        points.forEach((p, i) => handle(p, { 'data-vertex': i, r: (many ? 4 : 7) * k, class: 'ed-handle ed-vertex' + (i === spot ? ' on' : '') }));
        if (item.type === 'staircase') arrowsOf(item.stairs).forEach((arrow, n) => arrowOn(item, arrow).forEach((p, i) => handle(p, { 'data-arrow': n, 'data-step-point': i, class: 'ed-handle ed-path' })));
      } else for (const [cx, cy] of [[0, 0], [1, 0], [1, 1], [0, 1]]) handle([X(x + cx * w), Y(y + cy * h)], { 'data-corner': `${cx}${cy}` });
    }
    if (pen) {
      const points = pen.at ? [...pen.points, pen.at] : pen.points;
      add('polyline', { points: poly(points), fill: 'none', stroke: '#1a1512', 'stroke-width': 2.5 * k, 'stroke-dasharray': `${6 * k} ${4 * k}` });
      pen.points.forEach((p, i) => add('circle', { cx: p[0], cy: p[1], r: (i ? 4 : 8) * k, fill: i ? '#1a1512' : '#fff', stroke: '#1a1512', 'stroke-width': 2 * k }));
    }
    if (tool === 'select' && !pen) drawDone();
    if (ghost) {
      add('line', { x1: ghost[0][0], y1: ghost[0][1], x2: ghost[1][0], y2: ghost[1][1], stroke: '#1a1512', 'stroke-width': 3 * k, 'stroke-dasharray': `${6 * k} ${4 * k}` });
      plate(svg, [showLength(length(ghost[0], ghost[1]), ui.unit)], ghost[1][0], ghost[1][1] - 18 * k, 11 * k, '#1a1512');
    }
  }

  /** The tick beside an open mark that sets it, clear of its handles and inside the sheet. */
  function drawDone() {
    const boxes = [...svg.querySelectorAll('.ed-item.on')].map((g) => g.getBBox());
    if (!boxes.length) return;
    const [x0, y0] = [Math.min(...boxes.map((b) => b.x)), Math.min(...boxes.map((b) => b.y))];
    const [x1, y1] = [Math.max(...boxes.map((b) => b.x + b.width)), Math.max(...boxes.map((b) => b.y + b.height))];
    const [r, gap] = [14 * k, 20 * k];
    const fits = ([x, y]) => x > r && y > r && x < W - r && y < H - r;
    const [x, y] = [[x1 + gap, y0 - gap], [x0 - gap, y0 - gap], [x0 - gap, y1 + gap], [x1 + gap, y0 + 2 * gap], [x0 - gap, y0 + 2 * gap]].find(fits) || [x1 - 2 * gap, y0 + 2 * gap];
    const g = add('g', { 'data-done': 1, class: 'ed-done' });
    add('title', {}, g, 'Done');
    add('circle', { cx: x, cy: y, r, 'stroke-width': 2 * k }, g);
    add('polyline', { points: poly([[x - 6 * k, y], [x - 1.5 * k, y + 5 * k], [x + 6.5 * k, y - 5 * k]]), 'stroke-width': 3 * k }, g);
  }

  // ---- what a tap places, shown at the pointer before the tap ----

  /** Two corners of a block of the usual size round this point. */
  function usualBlock(making, p) {
    const [w, h] = USUAL_BLOCK[making].map((m) => Math.max(m * perMetre(), 12 * k) / 2);
    const [x, y] = [clamp(p[0], Math.min(w, W / 2), Math.max(W - w, W / 2)), clamp(p[1], Math.min(h, H / 2), Math.max(H - h, H / 2))];
    return [[x - w, y - h], [x + w, y + h]];
  }

  /** Both ends of a line of the usual length: on the wall close by, or else level at this point. */
  function usualLine(making, p) {
    const near = making === 'wall' || making === 'dim' ? null : wallAt(p, reach());
    if (!near && making === 'gap') return null;
    if (near) {
      const wide = making === 'gap' ? near.s.length : Math.min(USUAL[making] * perMetre(), near.s.length * 0.9);
      const start = clamp(near.t - wide / 2, 0, near.s.length - wide);
      return [onWall(near.s, start), onWall(near.s, start + wide)];
    }
    const half = (USUAL[making] * perMetre()) / 2;
    const x = clamp(p[0], Math.min(half, W / 2), Math.max(W - half, W / 2));
    return [[x - half, p[1]], [x + half, p[1]]];
  }

  /** The chosen shape goes along with the pointer until it is placed. */
  function carry(p) {
    svg.querySelector('.ed-ghost')?.remove();
    if (!p || tool === 'select' || tool === 'cut' || tool === 'trim' || (pen && pen.points.length)) return;
    const g = add('g', { class: 'ed-ghost' });
    const look = { stroke: '#1a1512', 'stroke-width': 2 * k, fill: '#1a151222' };
    if (BLOCKS.includes(tool)) {
      const [[x0, y0], [x1, y1]] = usualBlock(tool, p);
      if (tool === 'circle') add('ellipse', { cx: (x0 + x1) / 2, cy: (y0 + y1) / 2, rx: (x1 - x0) / 2, ry: (y1 - y0) / 2, ...look }, g);
      else add('rect', { x: x0, y: y0, width: x1 - x0, height: y1 - y0, ...look }, g);
      if (tool === 'stairs') for (let i = 1; i < 8; i += 1) add('line', { x1: x0, x2: x1, y1: y0 + ((y1 - y0) * i) / 8, y2: y0 + ((y1 - y0) * i) / 8, stroke: '#1a1512', 'stroke-width': k }, g);
    } else if (tool === 'text') plate(g, ['TEXT'], p[0], p[1], 16 * Math.max(1, k), colour || '#8e2fc4');
    else if (tool === 'shape') add('circle', { cx: p[0], cy: p[1], r: 6 * k, ...look, fill: '#fff' }, g);
    else {
      const [a, b] = usualLine(tool, p) || [[p[0] - 20 * k, p[1]], [p[0] + 20 * k, p[1]]];
      const kind = tool === 'entrance' ? 'door' : tool;
      const [[x1, y1], [x2, y2]] = [a, b].map((q) => [q[0] / W, q[1] / H]);
      drawLine({ id: '', kind, x1, y1, x2, y2, entrance: tool === 'entrance' }, g);
    }
  }

  // ---- making things ----

  /** A name no other space of the plan has: "Toilet", then "Toilet 2". */
  function freeName(name, except) {
    const taken = new Set(plan.layout.floors.flatMap((f) => f.rooms).filter((r) => r !== except).map((r) => r.name.toLowerCase()));
    if (!taken.has(name.toLowerCase())) return name;
    const base = name.replace(/\s+\d+$/, '');
    let n = 2;
    while (taken.has((base + ' ' + n).toLowerCase())) n += 1;
    return base + ' ' + n;
  }

  function newRoom(type, name) {
    const room = { id: newId('m'), name: freeName(name), type, color: colour || colours[type], question: '', box: null, x: 0, y: 0, w: 2, d: 2, doors: [], windows: [], floorTileId: null, wallTileId: null, floorOptions: [], wallOptions: [] };
    floor().rooms.push(room);
    return room;
  }

  function startStairs(room) {
    room.stairs = { flow: 'up', path: straightPath(room.w, room.d) };
  }

  /** One more arrow beside the ones already there, to be dragged into place. */
  function addArrow(room) {
    const [first, ...more] = arrowsOf(room.stairs);
    const [a, b] = [first.path[0], first.path[first.path.length - 1]];
    const level = Math.abs(b[0] - a[0]) > Math.abs(b[1] - a[1]);
    const middle = (level ? a[1] + b[1] : a[0] + b[0]) / 2;
    const taken = [middle, ...more.map(({ path }) => (path[0][level ? 1 : 0] + path[path.length - 1][level ? 1 : 0]) / 2)];
    // Where there is most space left across the stairs.
    const free = [0.15, 0.3, 0.5, 0.7, 0.85].sort((p, q) => Math.min(...taken.map((n) => Math.abs(n - q))) - Math.min(...taken.map((n) => Math.abs(n - p))))[0];
    room.stairs.more = [...more, { flow: first.flow, path: level ? [[a[0], free], [b[0], free]] : [[free, a[1]], [free, b[1]]] }];
  }

  function finishBlock(from, to) {
    remember();
    let [dx, dy] = [to[0] - from[0], to[1] - from[1]];
    if (tool === 'square' || tool === 'circle') {
      const size = Math.max(Math.abs(dx), Math.abs(dy));
      dx = size * (dx < 0 ? -1 : 1);
      dy = size * (dy < 0 ? -1 : 1);
    }
    const a = [clamp(Math.min(from[0], from[0] + dx), 0, W), clamp(Math.min(from[1], from[1] + dy), 0, H)];
    const b = [clamp(Math.max(from[0], from[0] + dx), 0, W), clamp(Math.max(from[1], from[1] + dy), 0, H)];
    const box = { x: a[0] / W, y: a[1] / H, w: (b[0] - a[0]) / W, h: (b[1] - a[1]) / H };
    if (tool === 'column') {
      const column = { id: newId('c'), shape: Math.abs(dx) / Math.abs(dy || 1) > 1.25 || Math.abs(dy) / Math.abs(dx || 1) > 1.25 ? 'rect' : 'square', box };
      measure(column);
      floor().columns.push(column);
      return { kind: 'column', id: column.id };
    }
    if (tool === 'item') {
      const piece = { id: newId('i'), type: 'counter', front: 'S', box };
      measure(piece);
      floor().items.push(piece);
      return { kind: 'item', id: piece.id };
    }
    const room = tool === 'stairs' ? newRoom('staircase', 'Stairs') : newRoom('other', 'New block');
    room.box = box;
    if (tool === 'circle') room.points = Array.from({ length: 28 }, (_, i) => [fine(0.5 + 0.5 * Math.cos((i / 28) * 2 * Math.PI)), fine(0.5 + 0.5 * Math.sin((i / 28) * 2 * Math.PI))]);
    measure(room);
    if (tool === 'stairs') startStairs(room);
    return { kind: 'room', id: room.id };
  }

  function finishLine(from, to, clicked) {
    const kind = tool === 'entrance' ? 'door' : tool;
    let [a, b] = [from, to];
    if (clicked) {
      const usual = usualLine(tool, from);
      if (!usual) { hint('Tap closer to a wall, or drag along it.'); return null; }
      [a, b] = usual;
    } else if (kind !== 'wall' && kind !== 'dim') {
      const near = wallAt([(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], reach(), side(a, b).dir);
      if (near) [a, b] = [a, b].map((p) => onWall(near.s, clamp(along(near.s, p).t, 0, near.s.length)));
    }
    if (Math.hypot(b[0] - a[0], b[1] - a[1]) < 2) return null;
    remember();
    const [p, q] = [share(a), share(b)];
    const line = { id: newId('l'), kind, x1: p[0], y1: p[1], x2: q[0], y2: q[1] };
    floor().lines.push(line);
    if (tool === 'entrance') onlyEntrance(line);
    return { kind: 'line', id: line.id };
  }

  function finishNote(from, to, clicked) {
    remember();
    const at = share(from);
    const note = { id: newId('n'), text: 'TEXT', color: colour || '#8e2fc4', size: 16, x: at[0], y: at[1], to: clicked ? null : share(to) };
    floor().notes.push(note);
    return { kind: 'note', id: note.id };
  }

  // ---- copies ----

  const LETTERS = { room: 'm', line: 'l', note: 'n', column: 'c', item: 'i' };
  /** A mark of its own, like this one; it is not placed yet. */
  function copyOf(kind, item) {
    const copy = { ...JSON.parse(JSON.stringify(item)), id: newId(LETTERS[kind]) };
    delete copy.entrance;
    if (kind === 'room') Object.assign(copy, { name: freeName(item.name), question: '' });
    floor()[LISTS[kind]].push(copy);
    return copy;
  }

  function duplicate() {
    const item = selected();
    if (!item) return;
    remember();
    const copy = copyOf(sel.kind, item);
    /** A step to the side, or back when there is no room for it. */
    const step = (values, by) => (Math.max(...values) + by <= 1 ? by : Math.min(...values) - by >= 0 ? -by : 0);
    if (copy.box) {
      const { x, y, w, h } = copy.box;
      copy.box = { ...copy.box, x: x + step([x, x + w], 0.03), y: y + step([y, y + h], 0.03) };
      measure(copy);
    } else if (sel.kind === 'note') {
      const [dx, dy] = [step([copy.x, copy.to ? copy.to[0] : copy.x], 0.05), step([copy.y, copy.to ? copy.to[1] : copy.y], 0.05)];
      Object.assign(copy, { x: fine(copy.x + dx), y: fine(copy.y + dy), to: copy.to && [fine(copy.to[0] + dx), fine(copy.to[1] + dy)] });
    } else {
      const [a, b] = [unit([copy.x1, copy.y1]), unit([copy.x2, copy.y2])];
      const s = side(a, b);
      // An opening goes further along its wall; a wall or a dimension goes beside itself.
      const seated = ['door', 'window', 'gap'].includes(copy.kind);
      const by = seated ? s.length + 0.25 * perMetre() : 28 * k;
      const way = seated ? s.dir : [-s.dir[1], s.dir[0]];
      const moved = (n) => [a, b].map((p) => [p[0] + way[0] * n, p[1] + way[1] * n]);
      const fits = (n) => moved(n).every((p) => p[0] >= 0 && p[0] <= W && p[1] >= 0 && p[1] <= H) && (!seated || wallAt(moved(n)[0], reach(), s.dir) && wallAt(moved(n)[1], reach(), s.dir));
      const [p, q] = moved([by, -by].find(fits) ?? by).map(share);
      Object.assign(copy, { x1: p[0], y1: p[1], x2: q[0], y2: q[1] });
    }
    select({ kind: sel.kind, id: copy.id });
    draw();
    panel(sel.kind === 'note' || sel.kind === 'room');
    hint('Copied. Drag the copy where you want it.');
  }

  // ---- more of the same, found by the AI ----

  const kindOf = (item) => (sel.kind === 'line' ? item.kind : sel.kind);
  const canMatch = (item) => !!onSimilar && ['room', 'column', 'item', 'door', 'window'].includes(kindOf(item));
  const matchButton = (item) => (canMatch(item) ? '<button type="button" class="chip ai" data-do="similar">Find all like this with AI</button>' : '');

  /** A close-up of one mark, for the AI to know what to look for. */
  function closeUp(box) {
    const image = sheet.querySelector('img');
    const [iw, ih] = [image.naturalWidth, image.naturalHeight];
    const room = Math.max(box.w * iw, box.h * ih) * 0.3 + 12;
    const [x, y] = [Math.max(0, box.x * iw - room), Math.max(0, box.y * ih - room)];
    const [w, h] = [Math.min(iw - x, box.w * iw + 2 * room), Math.min(ih - y, box.h * ih + 2 * room)];
    const canvas = document.createElement('canvas');
    const fit = Math.min(3, 640 / Math.max(w, h));
    canvas.width = Math.max(1, Math.round(w * fit));
    canvas.height = Math.max(1, Math.round(h * fit));
    canvas.getContext('2d').drawImage(image, x, y, w, h, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/jpeg', 0.85).split(',')[1];
  }

  /** The box round any mark; a door's takes in its swing. */
  function boxOf(item) {
    if (item.box) return item.box;
    const [x, y] = [Math.min(item.x1, item.x2), Math.min(item.y1, item.y2)];
    const spare = item.kind === 'door' ? Math.hypot(item.x2 - item.x1, (item.y2 - item.y1) / floor().aspect) : 0.006;
    const at = { x: clamp(x - spare * 0.5), y: clamp(y - spare * floor().aspect * 0.5) };
    return { ...at, w: Math.min(1 - at.x, Math.abs(item.x2 - item.x1) + spare), h: Math.min(1 - at.y, Math.abs(item.y2 - item.y1) + spare * floor().aspect) };
  }

  async function findSimilar(button) {
    const item = selected();
    const kind = sel.kind;
    const source = JSON.parse(JSON.stringify(item));
    const box = boxOf(item);
    const label = { room: () => item.name + ' (' + item.type + ')', column: () => item.shape + ' column', item: () => ITEMS.find(([id]) => id === item.type)[1], line: () => NAMES[item.kind] }[kind]();
    button.disabled = true;
    const wait = timing(button, 'AI is looking over the plan…', { key: 'similar' });
    hint('The AI is looking for everything like “' + label + '”.');
    let found;
    try {
      found = await onSimilar({ page: floor().page, kind: kindOf(item), label, box: Object.fromEntries(Object.entries(box).map(([key, n]) => [key, fine(n)])), sample: closeUp(box) });
      wait.stop();
    } catch (err) {
      wait.stop(false);
      if (!off.signal.aborted) { panel(); hint(err.message || 'The AI could not look this time. Please try again.'); }
      return;
    }
    if (off.signal.aborted) return;
    const before = snapshot();
    const near = (l, m) => far(unit([(l.x1 + l.x2) / 2, (l.y1 + l.y2) / 2]), unit([(m.x1 + m.x2) / 2, (m.y1 + m.y2) / 2])) < 0.5 * perMetre();
    const all = new Set(floor()[LISTS[kind]].filter((one) => one.id === source.id));
    let added = 0;
    for (const one of found) {
      const known = kind === 'line'
        ? [...floor().lines, ...readOpenings()].find((l) => l.kind === source.kind && near(l, one.line))
        : floor()[LISTS[kind]].find((m) => m.box && overlap(m.box, one.box) > 0.4);
      // Already marked: it only joins the selection.
      if (known) { all.add(adopt(known)); continue; }
      const copy = copyOf(kind, source);
      added += 1;
      if (kind === 'line') {
        const { flip, ...ends } = one.line;
        Object.assign(copy, ends);
        if (flip) copy.flip = true; else delete copy.flip;
      } else {
        copy.box = one.box;
        if (one.front && kind === 'item') copy.front = one.front;
        measure(copy);
      }
      all.add(copy);
    }
    if (snapshot() !== before) remember(before);
    const ids = [...all].map((one) => ({ kind, id: one.id }));
    setTool('select');
    if (ids.length > 1) { select(null); group = ids; }
    draw();
    panel();
    hint(ids.length > 1 ? ids.length + ' are selected, ' + added + ' of them newly marked. Shift-click one to leave it out.' : 'The AI found nothing else like this on the plan.');
  }

  // ---- cutting ----

  const corner = (room, points, except) => points.findIndex((p) => far(p, except) < 8 * k);
  const roomsBySize = () => (sel && sel.kind === 'room' ? [selected()] : floor().rooms.filter((r) => r.box).sort((a, b) => a.box.w * a.box.h - b.box.w * b.box.h));
  const wallLines = () => (sel && sel.kind === 'line' ? [selected()] : sel ? [] : floor().lines).filter((l) => l.kind === 'wall' || l.kind === 'gap');
  const endsOf = (l) => [unit([l.x1, l.y1]), unit([l.x2, l.y2])];

  /** Put these stretches in place of a line; the first keeps its identity. */
  function replaceLine(line, parts) {
    const lines = floor().lines;
    const made = parts.map(([a, b], i) => {
      const [p, q] = [share(a), share(b)];
      return { ...line, id: i ? newId('l') : line.id, x1: p[0], y1: p[1], x2: q[0], y2: q[1] };
    });
    lines.splice(lines.indexOf(line), 1, ...made);
    return made;
  }

  /** A space of the same kind with an outline of its own, for a piece cut off another. */
  function pieceOf(room, points) {
    const piece = { ...JSON.parse(JSON.stringify(room)), id: newId('m'), name: freeName(room.name), question: '', doors: [], windows: [] };
    floor().rooms.push(piece);
    setOutline(piece, points);
    return piece;
  }
  const areaIn = (points) => Math.abs(points.reduce((sum, [x, y], i) => { const [nx, ny] = points[(i + 1) % points.length]; return sum + x * ny - nx * y; }, 0)) / 2;

  /** Cut what is under this point: a wall into two walls, a side of a block into two sides. */
  function cutHere(p) {
    let best = null;
    for (const room of roomsBySize()) {
      const points = pointsOf(room);
      points.forEach((a, i) => {
        const s = side(a, points[(i + 1) % points.length]);
        const on = along(s, p);
        if (on.t < 0 || on.t > s.length || Math.abs(on.off) > 12 * k || (best && Math.abs(on.off) >= best.off - 0.01)) return;
        best = { room, points, i, off: Math.abs(on.off), at: onWall(s, on.t) };
      });
    }
    if (best && corner(best.room, best.points, best.at) >= 0) best = null;
    const spotOn = best ? best.at : p;
    // Every wall standing there is cut as well, so each half can be pulled away with its wall.
    const lines = (sel && sel.kind === 'line' ? [selected()] : floor().lines).filter((l) => {
      if (l.kind !== 'wall' && l.kind !== 'gap') return false;
      const s = side(...endsOf(l));
      const on = along(s, spotOn);
      return Math.abs(on.off) < 12 * k && on.t > 6 * k && on.t < s.length - 6 * k;
    });
    if (!best && !lines.length) { hint('Click on a wall or on the side of a block to cut it there.'); return; }
    remember();
    let last = null;
    for (const line of lines) {
      const s = side(...endsOf(line));
      const on = onWall(s, along(s, spotOn).t);
      last = replaceLine(line, [[s.a, on], [on, s.b]])[1];
    }
    if (best) {
      setOutline(best.room, [...best.points.slice(0, best.i + 1), best.at, ...best.points.slice(best.i + 1)]);
      select({ kind: 'room', id: best.room.id });
      spot = corner(best.room, pointsOf(best.room), best.at);
    } else select({ kind: 'line', id: last.id });
    setTool('select');
    panel();
    hint(best ? 'Cut here. Pull either half by its middle handle, or drag the new corner.' : 'The wall is now two walls.');
  }

  /** Cut a block in two along a line drawn across it; with no block there, the walls it crosses. */
  function cutAcross(a, b) {
    for (const room of roomsBySize()) {
      const pieces = cutInTwo(pointsOf(room), a, b).sort((p, q) => areaIn(q) - areaIn(p));
      if (pieces.length < 2) continue;
      remember();
      const others = pieces.slice(1).map((points) => pieceOf(room, points));
      setOutline(room, pieces[0]);
      select({ kind: 'room', id: others[0].id });
      setTool('select');
      panel();
      hint('Cut. The smaller piece is selected: press Delete to remove it, or give it a name.');
      return;
    }
    const across = side(a, b);
    const crossed = wallLines().flatMap((line) => {
      const s = side(...endsOf(line));
      const [p, q] = [along(across, s.a), along(across, s.b)];
      if ((p.off >= 0) === (q.off >= 0)) return [];
      const r = p.off / (p.off - q.off);
      const t = p.t + (q.t - p.t) * r;
      return t < 0 || t > across.length ? [] : [[line, s, onWall(s, s.length * r)]];
    });
    if (!crossed.length) { draw(); hint('Start outside the block and drag right across it, to the other side.'); return; }
    remember();
    for (const [line, s, at] of crossed) replaceLine(line, [[s.a, at], [at, s.b]]);
    setTool('select');
    panel();
    hint(crossed.length > 1 ? crossed.length + ' walls were cut.' : 'The wall is now two walls.');
  }

  /** Remove the part of a block, or of the walls, that lies in a box. */
  function trimBox(from, to) {
    const box = [Math.min(from[0], to[0]), Math.min(from[1], to[1]), Math.max(from[0], to[0]), Math.max(from[1], to[1])];
    let why = 'There is nothing to cut out there.';
    for (const room of roomsBySize()) {
      const points = pointsOf(room);
      const left = cutOut(points, box);
      if (!left) { why = 'Start the box outside the block, so that it takes in part of its edge.'; continue; }
      if (!left.pieces.length) { why = 'That is the whole block. Select it and press Delete to remove it.'; continue; }
      if (!left.edges.length) continue;
      remember();
      // Walls drawn along the part that goes are cut with it, and new ones close the gap.
      const sides = sidesOf(points);
      let walled = false;
      for (const line of floor().lines.filter((l) => l.kind !== 'dim')) {
        const [a, b] = endsOf(line);
        const s = side(a, b);
        const there = sides.some((e) => Math.abs(e.dir[0] * s.dir[0] + e.dir[1] * s.dir[1]) > 0.94 && [a, b].every((p) => Math.abs(along(e, p).off) < 0.25 * perMetre()));
        if (!there) continue;
        const parts = lineOutside(a, b, box);
        const kept = parts.reduce((n, [p, q]) => n + far(p, q), 0);
        if (kept > s.length - 1) continue;
        if (line.kind === 'wall') { walled = true; replaceLine(line, parts); } else if (kept < s.length / 2) replaceLine(line, []);
      }
      if (walled) for (const [a, b] of left.edges) { const [p, q] = [share(a), share(b)]; floor().lines.push({ id: newId('l'), kind: 'wall', x1: p[0], y1: p[1], x2: q[0], y2: q[1] }); }
      const pieces = left.pieces.sort((p, q) => areaIn(q) - areaIn(p));
      pieces.slice(1).forEach((rest) => pieceOf(room, rest));
      setOutline(room, pieces[0]);
      select({ kind: 'room', id: room.id });
      setTool('select');
      panel();
      hint('Cut out. Pull any corner or side to adjust it.');
      return;
    }
    const cut = wallLines().map((line) => [line, lineOutside(...endsOf(line), box)]).filter(([line, parts]) => parts.reduce((n, [p, q]) => n + far(p, q), 0) < far(...endsOf(line)) - 1);
    if (!cut.length) { draw(); hint(why); return; }
    remember();
    for (const [line, parts] of cut) replaceLine(line, parts);
    if (sel && !selected()) select(null);
    setTool('select');
    panel();
    hint('That stretch of wall is gone.');
  }

  function removeCorner(i) {
    const room = selected();
    const points = pointsOf(room);
    if (points.length < 4) { hint('A shape needs at least three corners.'); return; }
    remember();
    setOutline(room, points.filter((_, n) => n !== i));
    spot = null;
    draw();
    panel();
  }

  /** The walls as they stand, to be taken along while a side is pushed. */
  const holdWalls = () => floor().lines.filter((l) => l.kind !== 'dim').map((line) => ({ line, ends: endsOf(line) }));

  /** Walls, doors and windows on a pushed side go with it, and walls that meet it reach after it. */
  function carryWalls(held, pushes) {
    const near = 0.25 * perMetre();
    const shift = held.map(() => [[0, 0], [0, 0]]);
    let carried = false;
    for (const { s, by } of pushes) {
      const state = held.map(({ line, ends }) => {
        const dir = side(...ends).dir;
        const on = ends.map((p) => { const at = along(s, p); return Math.abs(at.off) < near && at.t > -near && at.t < s.length + near; });
        const runs = Math.abs(dir[0] * s.dir[0] + dir[1] * s.dir[1]) > 0.94;
        return { on, whole: runs && on[0] && on[1], meets: !runs && line.kind === 'wall' };
      });
      if (!state.some((one, i) => one.whole && held[i].line.kind === 'wall')) continue;
      carried = true;
      state.forEach(({ on, whole, meets }, i) => on.forEach((yes, e) => {
        if (!yes || !(whole || meets)) return;
        shift[i][e][0] -= s.dir[1] * by;
        shift[i][e][1] += s.dir[0] * by;
      }));
    }
    held.forEach(({ line, ends }, i) => {
      const [p, q] = ends.map((end, e) => share([end[0] + shift[i][e][0], end[1] + shift[i][e][1]]));
      Object.assign(line, { x1: p[0], y1: p[1], x2: q[0], y2: q[1] });
    });
    return carried;
  }

  function finishPen() {
    if (!pen) return;
    const { kind, points, room, arrow } = pen;
    pen = null;
    if (kind === 'shape' && points.length > 2) {
      remember();
      const made = newRoom('other', 'New block');
      setOutline(made, points);
      select({ kind: 'room', id: made.id });
    }
    if (kind === 'path' && points.length > 1) {
      const target = floor().rooms.find((r) => r.id === room);
      if (target) {
        remember();
        if (!target.stairs) startStairs(target);
        arrowsOf(target.stairs)[arrow].path = points.map((p) => within(target.box, p).map((n) => clamp(n)));
      }
    }
    setTool('select');
    panel(kind === 'shape');
  }

  // ---- pointer ----

  const at = (e) => {
    const rect = svg.getBoundingClientRect();
    return [clamp((e.clientX - rect.left) / rect.width) * W, clamp((e.clientY - rect.top) / rect.height) * H];
  };

  function press(e) {
    if (e.button) return;
    const from = at(e);
    e.preventDefault();
    if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
    if (pen) {
      const first = pen.points[0];
      if (pen.points.length > (pen.kind === 'shape' ? 2 : 99) && Math.hypot(from[0] - first[0], from[1] - first[1]) < 14 * k) { finishPen(); return; }
      const last = pen.points[pen.points.length - 1];
      const next = last ? straighten(last, from) : from;
      if (!last || Math.hypot(next[0] - last[0], next[1] - last[1]) > 3 * k) pen.points.push(next);
      pen.at = null;
      draw();
      hint();
      return;
    }
    if (e.target.closest('[data-done]')) { letGo(); return; }
    if (tool === 'select') {
      // The marks are drawn anew at every press, so the browser itself never sees a double-click on one.
      const twice = pressed && e.timeStamp - pressed.time < 400 && far(from, pressed.at) < 6 * k;
      // The first press of the two may just have set the block it is meant for.
      const one = twice && (sel || pressed.was);
      pressed = twice ? null : { time: e.timeStamp, at: from, was: sel };
      const room = one && one.kind === 'room' && floor().rooms.find((r) => r.id === one.id);
      if (room && sidesOf(pointsOf(room)).some((s) => { const on = along(s, from); return Math.abs(on.off) < 12 * k && on.t > -10 * k && on.t < s.length + 10 * k; })) {
        select(one);
        const i = pointsOf(room).findIndex((q) => far(from, q) < 10 * k);
        if (i >= 0) removeCorner(i); else cutHere(from);
        return undefined;
      }
      return grab(e, from);
    }
    if (tool === 'cut' || tool === 'trim') {
      const cutting = tool;
      follow(e, (to) => {
        ghost = cutting === 'cut' ? [from, to] : null;
        draw();
        if (cutting === 'trim') add('rect', { x: Math.min(from[0], to[0]), y: Math.min(from[1], to[1]), width: Math.abs(to[0] - from[0]), height: Math.abs(to[1] - from[1]), stroke: '#d23c3c', 'stroke-width': 2 * k, fill: '#d23c3c33', 'stroke-dasharray': `${6 * k} ${4 * k}` });
      }, (to, moved, lost) => {
        ghost = null;
        if (lost) { draw(); return; }
        if (cutting === 'trim') { if (moved) trimBox(from, to); else hint(); } else if (moved) cutAcross(from, to); else cutHere(from);
      });
      return;
    }
    const making = tool;
    follow(e, (to) => {
      ghost = LINE_TOOLS.includes(making) || making === 'text' ? [from, making === 'wall' || making === 'gap' ? straighten(from, to) : to] : null;
      draw();
      if (BLOCKS.includes(making)) {
        const size = Math.max(Math.abs(to[0] - from[0]), Math.abs(to[1] - from[1]));
        const even = making === 'square' || making === 'circle';
        const end = even ? [from[0] + size * Math.sign(to[0] - from[0] || 1), from[1] + size * Math.sign(to[1] - from[1] || 1)] : to;
        const shape = { stroke: '#1a1512', 'stroke-width': 2 * k, fill: '#1a151222', 'stroke-dasharray': `${6 * k} ${4 * k}` };
        if (making === 'circle') add('ellipse', { cx: (from[0] + end[0]) / 2, cy: (from[1] + end[1]) / 2, rx: size / 2, ry: size / 2, ...shape });
        else add('rect', { x: Math.min(from[0], end[0]), y: Math.min(from[1], end[1]), width: Math.abs(end[0] - from[0]), height: Math.abs(end[1] - from[1]), ...shape });
        plate(svg, [showLength(Math.abs(end[0] - from[0]) / perMetre(), ui.unit) + ' × ' + showLength(Math.abs(end[1] - from[1]) / perMetre(), ui.unit)], end[0], end[1] - 18 * k, 11 * k, '#1a1512');
      }
    }, (to, moved, lost) => {
      ghost = null;
      let made = null;
      if (lost) { draw(); return; }
      if (BLOCKS.includes(making)) {
        if (!moved) made = finishBlock(...usualBlock(making, from));
        else if (Math.abs(to[0] - from[0]) > 2 * k && Math.abs(to[1] - from[1]) > 2 * k) made = finishBlock(from, to);
        else hint(TOOLS.find(([id]) => id === making)[2]);
      } else if (making === 'text') made = finishNote(from, to, !moved);
      else made = finishLine(from, making === 'wall' || making === 'gap' ? straighten(from, to) : to, !moved);
      if (!made) { draw(); return; }
      select(made);
      // One pick of a tool is one mark: it stays open to be adjusted, and the next tap elsewhere sets it.
      setTool('select');
      panel(!['wall', 'gap', 'door', 'window', 'column'].includes(making));
    });
  }

  /** Run `move` while the pointer is down, then `done`; a shaky click is not a drag. `lost` is a press the browser took over. */
  function follow(pressed, move, done) {
    const gesture = new AbortController();
    let moved = false;
    const listen = { signal: AbortSignal.any([gesture.signal, off.signal]) };
    window.addEventListener('pointermove', (e) => {
      if (!moved && Math.hypot(e.clientX - pressed.clientX, e.clientY - pressed.clientY) < 4) return;
      moved = true;
      move(at(e));
    }, listen);
    window.addEventListener('pointerup', (e) => { gesture.abort(); done(at(e), moved); }, listen);
    window.addEventListener('pointercancel', (e) => { gesture.abort(); done(at(e), moved, true); }, listen);
  }

  /** Select what is under the pointer, and move or reshape it with the drag. */
  function grab(e, from) {
    const data = e.target.dataset;
    const before = snapshot();
    let item = null;
    let move = null;
    /** Only a mark that is already open moves: one that was set stays put until it is tapped. */
    let open = true;
    /** What is left to do once the drag is over. */
    let settle = () => {};
    if (e.target.classList.contains('ed-handle')) {
      item = selected();
      const start = JSON.parse(JSON.stringify(item));
      if (data.corner) {
        const [cx, cy] = data.corner.split('').map(Number);
        const fixed = [start.box.x + (1 - cx) * start.box.w, start.box.y + (1 - cy) * start.box.h];
        move = (to) => {
          const [px, py] = [start.box.x + cx * start.box.w + (to[0] - from[0]) / W, start.box.y + cy * start.box.h + (to[1] - from[1]) / H].map((n) => clamp(n));
          const w = Math.max(0.005, cx ? px - fixed[0] : fixed[0] - px);
          const h = Math.max(0.005, cy ? py - fixed[1] : fixed[1] - py);
          item.box = { x: cx ? fixed[0] : fixed[0] - w, y: cy ? fixed[1] : fixed[1] - h, w, h };
          measure(item);
        };
      } else if (data.vertex) {
        const points = pointsOf(start);
        const i = Number(data.vertex);
        const held = holdWalls();
        const sides = [side(points[(i - 1 + points.length) % points.length], points[i]), side(points[i], points[(i + 1) % points.length])];
        spot = i;
        if (ui.corners !== 'free' && isSquareCorner(points, i)) {
          move = (to) => {
            setOutline(item, pullCorner(points, i, to));
            carryWalls(held, sides.map((s) => ({ s, by: along(s, to).off })));
            spot = null;
          };
        } else move = (to) => setOutline(item, points.map((p, n) => (n === i ? to : p)));
      } else if (data.side) {
        const points = pointsOf(start);
        const i = Number(data.side);
        const j = (i + 1) % points.length;
        const s = side(points[i], points[j]);
        const held = holdWalls();
        let now = points;
        let carried = false;
        spot = null;
        move = (to) => {
          const by = along(s, to).off - along(s, from).off;
          now = pushSide(points, i, by);
          setOutline(item, now);
          carried = carryWalls(held, [{ s, by }]);
          settle = () => {
            if (!carried || Math.abs(by) < 2 * k) return;
            // Where the side was pulled away from the rest of its wall, a wall closes the step.
            for (const p of [points[i], points[j]]) {
              if (!now.some((q) => far(p, q) < 0.01)) continue;
              const [a, b] = [share(p), share([p[0] - s.dir[1] * by, p[1] + s.dir[0] * by])];
              floor().lines.push({ id: newId('l'), kind: 'wall', x1: a[0], y1: a[1], x2: b[0], y2: b[1] });
            }
          };
        };
      } else if (data.stepPoint) {
        move = (to) => { arrowsOf(item.stairs)[Number(data.arrow)].path[Number(data.stepPoint)] = within(item.box, to).map((n) => clamp(n)); };
      } else if (data.tip) move = (to) => { item.to = share(to); };
      else if (data.end) {
        move = (to) => {
          const [other, mine] = data.end === '1' ? [[start.x2, start.y2], ['x1', 'y1']] : [[start.x1, start.y1], ['x2', 'y2']];
          let p = straighten(unit(other), to);
          if (!['wall', 'dim'].includes(item.kind)) {
            const near = wallAt(p, reach(), side(unit(other), p).dir);
            if (near) p = onWall(near.s, clamp(near.t, 0, near.s.length));
          }
          [item[mine[0]], item[mine[1]]] = share(p);
        };
      }
    } else {
      const g = e.target.closest('.ed-item');
      if (g && e.shiftKey) { together(g); return; }
      open = !!g && g.classList.contains('on');
      if (!open && (sel || group.length)) { letGo(); return; }
      if (!g) return;
      if (g.dataset.line) {
        let line = floor().lines.find((l) => l.id === g.dataset.line);
        if (!line) line = adopt(readOpenings().find((l) => l.id === g.dataset.line));
        item = line;
        select({ kind: 'line', id: line.id });
        const start = { ...line };
        const s = side(unit([start.x1, start.y1]), unit([start.x2, start.y2]));
        const middle = onWall(s, s.length / 2);
        move = (to) => {
          let centre = [middle[0] + to[0] - from[0], middle[1] + to[1] - from[1]];
          let dir = s.dir;
          const near = ['wall', 'dim'].includes(line.kind) ? null : wallAt(centre, reach());
          if (near) {
            centre = onWall(near.s, clamp(near.t, Math.min(s.length, near.s.length) / 2, near.s.length - Math.min(s.length, near.s.length) / 2));
            dir = near.s.dir[0] * dir[0] + near.s.dir[1] * dir[1] < 0 ? near.s.dir.map((n) => -n) : near.s.dir;
          }
          const half = s.length / 2;
          centre = [clamp(centre[0], Math.abs(dir[0]) * half, W - Math.abs(dir[0]) * half), clamp(centre[1], Math.abs(dir[1]) * half, H - Math.abs(dir[1]) * half)];
          [line.x1, line.y1] = share([centre[0] - dir[0] * half, centre[1] - dir[1] * half]);
          [line.x2, line.y2] = share([centre[0] + dir[0] * half, centre[1] + dir[1] * half]);
        };
      } else if (g.dataset.note) {
        item = floor().notes.find((n) => n.id === g.dataset.note);
        select({ kind: 'note', id: item.id });
        const start = { ...item };
        move = (to) => { [item.x, item.y] = share([X(start.x) + to[0] - from[0], Y(start.y) + to[1] - from[1]]); };
      } else {
        const kind = g.dataset.column ? 'column' : g.dataset.piece ? 'item' : 'room';
        item = floor()[LISTS[kind]].find((r) => r.id === (g.dataset.column || g.dataset.piece || g.dataset.room));
        select({ kind, id: item.id });
        const box = { ...item.box };
        move = (to) => {
          item.box = { ...box, x: clamp(box.x + (to[0] - from[0]) / W, 0, 1 - box.w), y: clamp(box.y + (to[1] - from[1]) / H, 0, 1 - box.h) };
          measure(item);
        };
      }
    }
    draw();
    panel();
    const tapped = !e.target.classList.contains('ed-handle');
    follow(e, (to) => { if (open) { move(to); draw(); } }, (to, moved, lost) => {
      if (moved && open) settle();
      if (snapshot() !== before) remember(before);
      if (open && tapped && !moved && !lost) { letGo(); return; }
      draw();
      panel();
    });
  }

  /** Shift-click: take one more mark of the same kind into the selection, or leave it out. */
  function together(g) {
    const kind = Object.keys(LISTS).find((name) => g.dataset[name === 'item' ? 'piece' : name]);
    let id = g.dataset[kind === 'item' ? 'piece' : kind];
    if (kind === 'line' && !floor().lines.some((l) => l.id === id)) { remember(); id = adopt(readOpenings().find((l) => l.id === id)).id; }
    const now = group.length ? group : [sel].filter(Boolean);
    const same = now.filter((one) => one.kind === kind);
    const next = same.some((one) => one.id === id) ? same.filter((one) => one.id !== id) : [...same, { kind, id }];
    select(next.length === 1 ? next[0] : null);
    if (next.length > 1) group = next;
    draw();
    panel();
  }

  // ---- tools, hints and the panel beside the drawing ----

  function hint(message) {
    const standing = pen
      ? (pen.kind === 'shape' ? 'Click each corner. Click the first corner again, or press Finish, to close the shape.' : 'Click along the stairs, from the first step to the last. Then press Finish.')
      : TOOLS.find(([id]) => id === tool)[2];
    $('edHint').innerHTML = esc(message || standing) + (pen ? ' <button type="button" class="chip" data-pen="finish">Finish</button> <button type="button" class="chip" data-pen="cancel">Cancel</button>' : '');
  }

  function setTool(next) {
    tool = next;
    pen = next === 'shape' ? { kind: 'shape', points: [], at: null } : null;
    svg.classList.toggle('drawing', next !== 'select');
    // Taking up a new shape sets the one that was open; the cutting tools work on it.
    if (!['select', 'cut', 'trim'].includes(next) && (sel || group.length)) { select(null); panel(); }
    host.querySelectorAll('[data-tool]').forEach((b) => b.classList.toggle('selected', b.dataset.tool === next));
    hint();
    draw();
  }

  function setUnit() { $('edUnit').textContent = ui.unit === 'm' ? 'Metres' : 'Feet'; }

  const field = (label, input) => '<label class="field">' + label + input + '</label>';
  const chips = (key, list, chosen, arrow = 0) => '<div class="chip-row">' + list.map(([value, label]) => '<button type="button" class="chip ' + (value === chosen ? 'selected' : '') + '" data-set="' + key + '" data-arrow="' + arrow + '" data-value="' + value + '">' + label + '</button>').join('') + '</div>';

  function roomPanel(room) {
    // A staircase nobody drew an arrow in yet still asks which way it goes.
    const arrows = room.stairs ? arrowsOf(room.stairs) : [{}];
    const stairs = room.type === 'staircase' ? arrows.map((arrow, n) => '<div class="ed-arrow"><p class="mono q">STAIRS GO' + (arrows.length > 1 ? ' · ARROW ' + (n + 1) : '') + '</p>' + chips('flow', [['up', '↑ Up from here'], ['down', '↓ Down from here']], arrow.flow, n) +
      '<div class="chip-row"><button type="button" class="chip" data-do="reverse" data-arrow="' + n + '">Turn arrow round</button><button type="button" class="chip" data-do="path" data-arrow="' + n + '">Draw the walking line</button>' +
      (arrows.length > 1 ? '<button type="button" class="chip" data-do="dropArrow" data-arrow="' + n + '">Delete arrow</button>' : '') + '</div></div>').join('') +
      (arrows.length < MAX_ARROWS ? '<div class="chip-row"><button type="button" class="chip" data-do="addArrow">+ Add another arrow</button></div>' : '') +
      '<p class="mono q">IN THE MIDDLE OF THE STAIRS</p>' + chips('middle', [['hall', 'Hall / landing'], ['open', 'Nothing, open']], room.stairs && room.stairs.middle) +
      (room.stairs && room.stairs.middle ? '' : '<p class="ask">Choose what is between the stairs, so the 3D is built right.</p>') : '';
    const shape = '<p class="mono q">SHAPE: PULL A CORNER OR A SIDE</p>' + chips('corners', [['square', 'Keep corners square'], ['free', 'Move one corner freely']], ui.corners || 'square') +
      (spot !== null ? '<div class="chip-row"><button type="button" class="chip" data-do="corner">Remove this corner</button></div>' : '');
    return (room.question ? '<p class="ask"><b>AI asks:</b> ' + esc(room.question) + '</p>' : '') +
      field('Name', '<input data-edit="name" maxlength="80" value="' + esc(room.name) + '">') +
      field('What is it', '<select data-edit="type">' + types.map((t) => '<option' + (t === room.type ? ' selected' : '') + '>' + t + '</option>').join('') + '</select>') +
      field('Real width: corrects the scale of the whole floor', '<input data-edit="width" value="' + esc(showLength(room.w, ui.unit)) + '">') +
      '<p class="picked">' + esc(showLength(room.w, ui.unit) + ' × ' + showLength(room.d, ui.unit)) + '</p>' + stairs + shape +
      '<p class="mono q">WALLS AROUND IT</p>' + chips('walls', [['auto', 'Usual'], ['yes', 'Yes'], ['no', 'None']], room.walls === undefined ? 'auto' : room.walls ? 'yes' : 'no') +
      '<div class="row-actions">' + (room.question ? '<button type="button" class="chip" data-do="resolve">Answered ✓</button>' : '') + matchButton(room) + '<button type="button" class="chip" data-do="copy">Duplicate</button><button type="button" class="chip" data-do="remove">Delete block</button></div>';
  }

  function linePanel(line) {
    const long = length(unit([line.x1, line.y1]), unit([line.x2, line.y2]));
    return '<b>' + (line.entrance ? 'Main entrance' : NAMES[line.kind]) + '</b>' +
      (line.kind === 'dim' ? field('Length written on the plan: sets the scale of the whole floor', '<input data-edit="length" value="' + esc(showLength(long, ui.unit)) + '">') : '<p class="picked">' + esc(showLength(long, ui.unit)) + ' long</p>') +
      (['door', 'window', 'gap'].includes(line.kind) && !isSeated(line) ? '<p class="ask">This is not on a wall, so it will not show in 3D. Drag it onto one.</p>' : '') +
      (line.kind === 'door' ? '<label class="tick"><input type="checkbox" data-edit="entrance"' + (line.entrance ? ' checked' : '') + '> This is the main entrance</label><div class="chip-row"><button type="button" class="chip" data-do="hinge">Hinge on the other side</button><button type="button" class="chip" data-do="swing">Open the other way</button></div>' : '') +
      '<div class="row-actions">' + matchButton(line) + '<button type="button" class="chip" data-do="copy">Duplicate</button><button type="button" class="chip" data-do="remove">Delete</button></div>';
  }

  function notePanel(note) {
    return field('Text', '<textarea rows="2" maxlength="300" data-edit="text">' + esc(note.text) + '</textarea>') +
      '<p class="mono q">SIZE</p>' + chips('size', [['12', 'Small'], ['16', 'Medium'], ['24', 'Large']], String(note.size)) +
      '<div class="row-actions"><button type="button" class="chip" data-do="arrow">' + (note.to ? 'Remove arrow' : 'Add an arrow') + '</button><button type="button" class="chip" data-do="copy">Duplicate</button><button type="button" class="chip" data-do="remove">Delete text</button></div>';
  }

  function columnPanel(column) {
    return '<b>Column</b><p class="picked">' + esc(showLength(column.w, ui.unit) + ' × ' + showLength(column.d, ui.unit)) + '</p>' +
      chips('shape', [['square', 'Square'], ['rect', 'Rectangle'], ['circular', 'Round']], column.shape) +
      '<div class="row-actions">' + matchButton(column) + '<button type="button" class="chip" data-do="copy">Duplicate</button><button type="button" class="chip" data-do="remove">Delete column</button></div>';
  }

  function itemPanel(piece) {
    return field('What is it', '<select data-edit="piece">' + ITEMS.map(([id, label]) => '<option value="' + id + '"' + (id === piece.type ? ' selected' : '') + '>' + label + '</option>').join('') + '</select>') +
      '<p class="picked">' + esc(showLength(piece.w, ui.unit) + ' × ' + showLength(piece.d, ui.unit)) + '</p>' +
      '<p class="mono q">ITS FRONT FACES</p>' + chips('front', [['N', '↑'], ['E', '→'], ['S', '↓'], ['W', '←']], piece.front) +
      '<div class="row-actions">' + matchButton(piece) + '<button type="button" class="chip" data-do="copy">Duplicate</button><button type="button" class="chip" data-do="remove">Delete furniture</button></div>';
  }

  /** What can be done to everything selected at once. */
  function groupPanel() {
    const { kind } = group[0];
    const items = grouped();
    const same = (key) => (items.every((item) => item[key] === items[0][key]) ? items[0][key] : '');
    const pick = (key, list) => field('Make all of them', '<select data-edit="' + key + '"><option value="">' + (same('type') ? '' : 'Different kinds') + '</option>' + list.map(([id, label]) => '<option value="' + id + '"' + (id === same('type') ? ' selected' : '') + '>' + label + '</option>').join('') + '</select>');
    return '<b>' + items.length + ' selected</b><p class="picked">Shift-click a mark to add it or leave it out.</p>' +
      (kind === 'room' ? pick('allTypes', types.map((t) => [t, t])) : kind === 'item' ? pick('allTypes', ITEMS) : '') +
      (kind === 'column' ? chips('allShapes', [['square', 'Square'], ['rect', 'Rectangle'], ['circular', 'Round']], same('shape')) : '') +
      '<div class="row-actions"><button type="button" class="chip" data-do="remove">Delete all ' + items.length + '</button></div>';
  }

  function panel(write) {
    const f = floor();
    const item = selected();
    const body = group.length ? groupPanel() : item && { room: roomPanel, line: linePanel, note: notePanel, column: columnPanel, item: itemPanel }[sel.kind](item);
    $('side').innerHTML = (f.scaleSet === false ? '<p class="ask"><b>Set the scale first.</b> Choose Dimension, drag along any length written on the plan, and type it. Sizes are a guess until then.</p>' : '') +
      (f.entranceQuestion ? '<p class="ask"><b>AI asks:</b> ' + esc(f.entranceQuestion) + '</p>' : '') +
      (!body && f.unsure && f.unsure.length ? '<p class="ask"><b>AI is not sure about:</b><br>' + f.unsure.map(esc).join('<br>') + '</p>' : '') +
      (body ? '<div class="edit"><button type="button" class="ed-set" data-do="done">✓ Done</button>' + body + '</div>' : field('Name of this floor', '<input data-edit="floorName" maxlength="80" value="' + esc(f.name) + '">')) +
      '<div class="legend-list">' + f.rooms.slice().sort((a, b) => (b.question ? 1 : 0) - (a.question ? 1 : 0))
        .map((r) => '<button type="button" class="legend ' + (isOn('room', r.id) ? 'on' : '') + '" data-pick="' + esc(r.id) + '"><i style="background:' + r.color + '"></i>' + (r.question ? '? ' : '') + esc(r.name) + '<small>' + esc(showLength(r.w, ui.unit) + ' × ' + showLength(r.d, ui.unit)) + '</small></button>').join('') + '</div>';
    if ((item && item.color) || colour) $('edColour').value = (item && item.color) || colour;
    $('edUndo').disabled = !undo.length;
    $('edRedo').disabled = !redo.length;
    if (write) {
      const input = $('side').querySelector('[data-edit=name], [data-edit=text], [data-edit=length]');
      if (input) { input.focus({ preventScroll: true }); input.select(); }
    }
  }

  function rescale(metresNow, metresReal) {
    floor().scale = round(floor().scale * (metresReal / metresNow));
    floor().scaleSet = true;
    floor().rooms.forEach(measure);
    floor().columns.forEach(measure);
    floor().items.forEach(measure);
  }

  function changeType(room, type) {
    if (room.color === colours[room.type]) room.color = colours[type];
    room.type = type;
    room.question = '';
    if (type === 'staircase' && !room.stairs) startStairs(room);
  }

  /** Text shows on the plan while it is typed, and counts as one change once done. */
  function type(input) {
    typing = typing || { before: snapshot(), text: selected().text };
    selected().text = input.value;
    draw();
  }

  function edit(input) {
    const key = input.dataset.edit;
    const item = selected();
    if (key === 'text') {
      item.text = input.value.trim() || typing.text;
      remember(typing.before);
      typing = null;
      draw();
      panel();
      return;
    }
    if (key === 'allTypes') {
      if (!input.value) return;
      remember();
      grouped().forEach((one) => { if (group[0].kind === 'room') changeType(one, input.value); else one.type = input.value; });
      draw();
      panel();
      return;
    }
    if (key === 'width' || key === 'length') {
      const real = readLength(input.value, ui.unit);
      const now = key === 'width' ? item.box && item.box.w * floor().scale : length(unit([item.x1, item.y1]), unit([item.x2, item.y2]));
      if (!real || !now) { hint('Write a length like 14\'3", 4.25 m or 4250 mm.'); panel(); return; }
      remember();
      rescale(now, real);
    } else if (key === 'floorName') {
      remember();
      floor().name = input.value.trim() || floor().name;
    } else if (key === 'piece') {
      remember();
      item.type = input.value;
    } else if (key === 'entrance') {
      remember();
      if (input.checked) onlyEntrance(item); else delete item.entrance;
    } else {
      const value = input.value.trim();
      if (!value) { panel(); return; }
      remember();
      if (key === 'type') changeType(item, value);
      else item[key] = key === 'name' ? freeName(value, item) : value;
      const guess = key === 'name' && item.type === 'other' && WORDS.find(([words]) => words.test(value));
      if (guess) changeType(item, guess[1]);
    }
    draw();
    panel();
  }

  function act(button) {
    const item = selected();
    const { do: job, set, value } = button.dataset;
    const arrow = Number(button.dataset.arrow) || 0;
    if (job === 'remove') { removeSelected(); return; }
    if (job === 'copy') { duplicate(); return; }
    if (job === 'similar') { findSimilar(button); return; }
    if (job === 'corner') { removeCorner(spot); return; }
    if (set === 'corners') { ui.corners = value; panel(); return; }
    if (job === 'path') {
      tool = 'select';
      pen = { kind: 'path', room: item.id, arrow, points: [], at: null };
      svg.classList.add('drawing');
      hint();
      draw();
      return;
    }
    remember();
    if (job === 'resolve') item.question = '';
    if (item && item.type === 'staircase' && !item.stairs) startStairs(item);
    if (job === 'reverse') arrowsOf(item.stairs)[arrow].path.reverse();
    if (job === 'addArrow') addArrow(item);
    if (job === 'dropArrow') {
      const [first, ...more] = arrowsOf(item.stairs).filter((_, n) => n !== arrow);
      item.stairs = { ...item.stairs, flow: first.flow, path: first.path, more };
    }
    if (set === 'middle') item.stairs.middle = value;
    if (set === 'allShapes') grouped().forEach((column) => { column.shape = value; });
    if (job === 'swing') item.flip = !item.flip;
    // Swapping the ends moves the hinge; flipping as well keeps it opening to the same side.
    if (job === 'hinge') Object.assign(item, { x1: item.x2, y1: item.y2, x2: item.x1, y2: item.y1, flip: !item.flip });
    if (job === 'arrow') item.to = item.to ? null : share([X(item.x) + 90, Y(item.y) + 60]);
    if (set === 'flow') arrowsOf(item.stairs)[arrow].flow = value;
    if (set === 'walls') { if (value === 'auto') delete item.walls; else item.walls = value === 'yes'; }
    if (set === 'size') item.size = Number(value);
    if (set === 'shape') item.shape = value;
    if (set === 'front') item.front = value;
    draw();
    panel();
  }

  function setZoom(next) {
    zoom = clamp(next, 1, 5);
    sheet.style.width = zoom * 100 + '%';
    draw();
  }

  const listen = { signal: off.signal };
  svg.addEventListener('pointerdown', press, listen);
  svg.addEventListener('pointermove', (e) => {
    if (!pen || !pen.points.length) { if (!e.buttons && e.pointerType !== 'touch') carry(at(e)); return; }
    pen.at = straighten(pen.points[pen.points.length - 1], at(e));
    draw();
  }, listen);
  svg.addEventListener('pointerleave', () => carry(null), listen);
  // A button must not take the focus first: that would redraw the panel under
  // the click. What was being typed is kept, then the button does its work.
  host.addEventListener('mousedown', (e) => { if (e.target.closest('button')) e.preventDefault(); }, listen);
  host.addEventListener('click', (e) => {
    if (e.target.closest('button') && host.contains(document.activeElement)) document.activeElement.blur();
  }, { ...listen, capture: true });
  host.addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (!b) return;
    if (b.dataset.tool) {
      // The same picture again, or the arrow, puts the tool down.
      const next = b.dataset.tool === tool ? 'select' : b.dataset.tool;
      setTool(next);
      if (next === 'select' && (sel || group.length)) letGo();
      return;
    }
    if (b.dataset.do === 'done') { letGo(); return; }
    if (b.dataset.pen === 'finish') finishPen();
    if (b.dataset.pen === 'cancel') { setTool('select'); return; }
    if (b.dataset.pick) { setTool('select'); select({ kind: 'room', id: b.dataset.pick }); draw(); panel(); }
    if (b.dataset.do || b.dataset.set) act(b);
  }, listen);
  $('side').addEventListener('change', (e) => { if (e.target.dataset.edit) edit(e.target); }, listen);
  $('side').addEventListener('input', (e) => { if (e.target.dataset.edit === 'text') type(e.target); }, listen);
  $('edColour').addEventListener('change', (e) => {
    if (group.length && group[0].kind === 'room') {
      remember();
      grouped().forEach((one) => { one.color = e.target.value; });
      draw();
      return;
    }
    const item = selected();
    // With nothing selected it is the colour of what is drawn next.
    if (!item || !['room', 'note'].includes(sel.kind)) { colour = e.target.value; return; }
    remember();
    item.color = e.target.value;
    draw();
    panel();
  }, listen);
  $('edUndo').addEventListener('click', () => travel(undo, redo), listen);
  $('edRedo').addEventListener('click', () => travel(redo, undo), listen);
  $('edIn').addEventListener('click', () => setZoom(zoom * 1.4), listen);
  $('edOut').addEventListener('click', () => setZoom(zoom / 1.4), listen);
  $('edUnit').addEventListener('click', () => { ui.unit = ui.unit === 'm' ? 'ft' : 'm'; setUnit(); draw(); panel(); }, listen);
  $('edSave').addEventListener('click', () => onSave($('edSave')), listen);
  $('edClear').addEventListener('click', () => {
    if (!confirm('Remove every mark on this floor? Undo brings them back.')) return;
    remember();
    Object.assign(floor(), { rooms: [], columns: [], lines: [], notes: [], items: [], unsure: [], entranceQuestion: '' });
    select(null);
    draw();
    panel();
  }, listen);
  window.addEventListener('keydown', (e) => {
    const field = document.activeElement;
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(field && field.tagName)) {
      if (e.key !== 'Escape' || !$('side').contains(field)) return;
      // What was typed is kept, and the mark is set.
      field.blur();
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') { e.preventDefault(); if (e.shiftKey) travel(redo, undo); else travel(undo, redo); }
    else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'd') { if (selected()) { e.preventDefault(); duplicate(); } }
    else if (e.key === 'Delete' || e.key === 'Backspace') { if (selected() || group.length) { e.preventDefault(); removeSelected(); } }
    else if (e.key === 'Enter' && pen) finishPen();
    else if (e.key === 'Escape' || e.key === 'Enter') {
      const open = tool === 'select' && !pen && (sel || group.length);
      if (e.key === 'Escape') setTool('select');
      if (open) letGo();
    }
  }, listen);
  const resized = new ResizeObserver(draw);
  resized.observe(sheet);

  ui.unit = ui.unit || 'ft';
  setUnit();
  setTool('select');
  panel();
  return { dispose() { off.abort(); resized.disconnect(); } };
}
