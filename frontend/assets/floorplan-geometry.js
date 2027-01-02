/**
 * Shapes shared by the floor plan editor and its 3D view, so a wall, door
 * or stair stands in 3D exactly where it was drawn.
 *
 * y runs down the drawing. Outlines go clockwise, so the inside of a space
 * is always on the right of each side.
 */
const SQUARE = [[0, 0], [1, 0], [1, 1], [0, 1]];
/** A plain rectangle's sides, in the order its outline is walked. */
export const SIDES = ['north', 'east', 'south', 'west'];

const cross = (points) => points.reduce((sum, [x, y], i) => {
  const [nx, ny] = points[(i + 1) % points.length];
  return sum + x * ny - nx * y;
}, 0);

/** A space's outline, each point 0..1 of its box. */
export function outline(room) {
  const points = room.points && room.points.length > 2 ? room.points : SQUARE;
  return cross(points) < 0 ? points.slice().reverse() : points;
}

/** Floor area in square metres. */
export const areaOf = (room) => (Math.abs(cross(outline(room))) / 2) * room.w * room.d;

/** The sides of a closed outline, each with its length and direction. */
export function sidesOf(points) {
  return points.map((a, i) => side(a, points[(i + 1) % points.length]))
    .map((s, i) => ({ ...s, name: points.length === 4 ? SIDES[i] : null }))
    .filter((s) => s.length > 1e-6);
}

export function side(a, b) {
  const length = Math.hypot(b[0] - a[0], b[1] - a[1]);
  return { a, b, length, dir: length ? [(b[0] - a[0]) / length, (b[1] - a[1]) / length] : [1, 0] };
}

/** How far along a side a point is, and how far off it. */
export function along(s, [x, y]) {
  const dx = x - s.a[0];
  const dy = y - s.a[1];
  return { t: dx * s.dir[0] + dy * s.dir[1], off: dy * s.dir[0] - dx * s.dir[1] };
}

/** The stretch of a side that a line drawn along it covers, or null. */
export function spanOn(s, from, to, reach) {
  const line = side(from, to);
  if (Math.abs(line.dir[0] * s.dir[0] + line.dir[1] * s.dir[1]) < 0.94) return null;
  const p = along(s, from);
  const q = along(s, to);
  if (Math.abs(p.off) > reach || Math.abs(q.off) > reach) return null;
  const start = Math.max(0, Math.min(p.t, q.t));
  const end = Math.min(s.length, Math.max(p.t, q.t));
  return end - start > Math.min(0.1, line.length / 2) ? [start, end] : null;
}

export function inside(points, x, y) {
  let hit = false;
  for (let i = 0, j = points.length - 1; i < points.length; j = i, i += 1) {
    const [xi, yi] = points[i];
    const [xj, yj] = points[j];
    if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) hit = !hit;
  }
  return hit;
}

/** The biggest rectangle inside a space: where furniture and people fit. */
export function innerRect(room) {
  if (!room.points) return { x: room.x, y: room.y, w: room.w, d: room.d };
  const N = 16;
  const points = outline(room);
  const heights = new Array(N).fill(0);
  let best = { area: 0, x: 0, y: 0, w: N, d: N };
  for (let row = 0; row < N; row += 1) {
    for (let col = 0; col < N; col += 1) heights[col] = inside(points, (col + 0.5) / N, (row + 0.5) / N) ? heights[col] + 1 : 0;
    for (let col = 0; col < N; col += 1) {
      let low = heights[col];
      for (let end = col; end < N && low; end += 1) {
        low = Math.min(low, heights[end]);
        const area = low * (end - col + 1) * (room.w / N) * (room.d / N);
        if (area > best.area) best = { area, x: col, y: row - low + 1, w: end - col + 1, d: low };
      }
    }
  }
  return { x: room.x + (best.x / N) * room.w, y: room.y + (best.y / N) * room.d, w: (best.w / N) * room.w, d: (best.d / N) * room.d };
}

/** A stair's walking line when none was drawn: straight, along its longer side. */
export const straightPath = (w, d) => (d >= w ? [[0.5, 1], [0.5, 0]] : [[0, 0.5], [1, 0.5]]);

// ---- the building as a whole, in metres ----

/** How far off a wall a line may be drawn and still belong to it. */
export const REACH = 0.4;
const turned = ([x, y]) => [-y, x];
const pointOn = (s, t) => [s.a[0] + s.dir[0] * t, s.a[1] + s.dir[1] * t];
const dot = (p, q) => p[0] * q[0] + p[1] * q[1];
const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n));

/** A line drawn on the plan, its ends in metres. */
export function metresOf(floor, line) {
  const scale = floor.scale || 1;
  const down = scale / (floor.aspect || 1);
  return [[line.x1 * scale, line.y1 * down], [line.x2 * scale, line.y2 * down]];
}

export const cornersOf = (room) => outline(room).map(([u, v]) => [room.x + u * room.w, room.y + v * room.d]);

/** A door or window kept on a room's side, as the line it would be if drawn: hinge first. */
export function readOpening(sides, o, perMetre = 1) {
  const s = sides.find((item) => item.name === o.wall);
  if (!s) return null;
  const wide = Math.min(o.width * perMetre, s.length * 0.9);
  // `at` is counted from the west or north end, whichever way the side is walked.
  const middle = (o.wall === 'south' || o.wall === 'west' ? 1 - o.at : o.at) * s.length;
  const from = clamp(middle - wide / 2, 0, s.length - wide);
  // Seen from outside, a left hinge is at the far end of the side.
  const left = o.hand === 'left';
  const ends = [pointOn(s, from), pointOn(s, from + wide)];
  if (left) ends.reverse();
  return { from: ends[0], to: ends[1], flip: left !== (o.swing === 'out') };
}

/** Every door, window and gap of a floor, wherever it was recorded. */
export function openingsOf(floor) {
  const drawn = (floor.lines || []).filter((l) => ['gap', 'door', 'window'].includes(l.kind)).map((l) => {
    const [from, to] = metresOf(floor, l);
    return { kind: l.kind, from, to, flip: !!l.flip, entrance: !!l.entrance, drawn: true };
  });
  const read = floor.rooms.filter((r) => !r.points).flatMap((room) => {
    const sides = sidesOf(cornersOf(room));
    return [['door', room.doors], ['window', room.windows]].flatMap(([kind, list]) => list.map((o) => {
      const line = readOpening(sides, o);
      return line && { kind, ...line, entrance: !!o.entrance };
    }));
  }).filter(Boolean);
  return [...drawn, ...read];
}

/** What is left of 0..length once these stretches are taken out. */
function remaining(length, taken) {
  let left = [[0, length]];
  for (const [from, to] of taken) {
    left = left.flatMap(([a, b]) => (to <= a || from >= b ? [[a, b]] : [[a, from], [to, b]].filter(([p, q]) => q - p > 1e-6)));
  }
  return left;
}

/**
 * The floor's walls as one connected network along their centre lines.
 *
 * Two rooms side by side share one wall, and a door or window fills a gap
 * between two pieces of the same wall, so the building stands as a whole
 * rather than as a box for each room.
 */
export function wallNetwork(floor, isWalled, openings = openingsOf(floor)) {
  const thick = floor.wallThickness || 0.15;
  let walls = (floor.lines || []).filter((l) => l.kind === 'wall').map((l) => side(...metresOf(floor, l))).filter((s) => s.length > 0.05);
  // Biggest rooms first: their long walls are the ones the small ones lean on.
  for (const room of floor.rooms.filter(isWalled).sort((a, b) => b.w * b.d - a.w * a.d)) {
    for (const s of sidesOf(cornersOf(room))) {
      const beside = walls.map((w) => ({ w, span: spanOn(s, w.a, w.b, REACH) })).filter((x) => x.span);
      for (const [from, to] of remaining(s.length, beside.map((x) => x.span))) {
        if (to - from < 0.15) continue;
        const ends = [pointOn(s, from), pointOn(s, to)];
        if (beside.length) walls.push(side(...ends.map((p) => pointOn(beside[0].w, along(beside[0].w, p).t))));
        else walls.push(side(...ends.map((p) => [p[0] + (s.dir[1] * thick) / 2, p[1] - (s.dir[0] * thick) / 2])));
      }
    }
  }
  for (const o of openings) {
    if (o.kind === 'gap' || !o.drawn) continue;
    const own = side(o.from, o.to);
    const covered = walls.reduce((n, w) => { const span = spanOn(own, w.a, w.b, REACH); return span ? n + span[1] - span[0] : n; }, 0);
    if (own.length > 0.2 && covered < own.length * 0.6) walls.push(own);
  }

  // Pieces in one line that touch are one wall.
  for (let i = 0; i < walls.length; i += 1) {
    for (let j = i + 1; j < walls.length; j += 1) {
      const [w, other] = [walls[i], walls[j]];
      if (Math.abs(dot(w.dir, other.dir)) < 0.998) continue;
      const [p, q] = [along(w, other.a), along(w, other.b)];
      if (Math.abs(p.off) > 0.12 || Math.abs(q.off) > 0.12) continue;
      const [lo, hi] = [Math.min(p.t, q.t), Math.max(p.t, q.t)];
      if (lo > w.length + 0.1 || hi < -0.1) continue;
      walls[i] = side(pointOn(w, Math.min(0, lo)), pointOn(w, Math.max(w.length, hi)));
      walls.splice(j, 1);
      j = i;
    }
  }

  // Ends that nearly meet another wall do meet it, so corners close.
  const snapped = (w, end) => {
    let best = end;
    let nearest = 0.35;
    for (const o of walls) {
      const across = w.dir[0] * o.dir[1] - w.dir[1] * o.dir[0];
      if (o === w || Math.abs(across) < 0.35) continue;
      const t = ((o.a[0] - w.a[0]) * o.dir[1] - (o.a[1] - w.a[1]) * o.dir[0]) / across;
      const meet = pointOn(w, t);
      const on = along(o, meet).t;
      const far = Math.hypot(meet[0] - end[0], meet[1] - end[1]);
      if (far < nearest && on > -0.35 && on < o.length + 0.35) { nearest = far; best = meet; }
    }
    return best;
  };
  walls = walls.map((w) => side(snapped(w, w.a), snapped(w, w.b))).filter((w) => w.length > 0.05);
  return walls;
}

/** What is cut out of one wall, in order along it. `into` is the side a door opens to. */
export function holesOn(wall, openings) {
  const order = { gap: 0, door: 1, window: 2 };
  const holes = [];
  const wanted = openings.map((o) => ({ o, span: spanOn(wall, o.from, o.to, REACH) })).filter((x) => x.span)
    .sort((a, b) => order[a.o.kind] - order[b.o.kind] || Number(b.o.drawn || 0) - Number(a.o.drawn || 0));
  for (const { o, span } of wanted) {
    let [from, to] = span;
    for (const other of holes) {
      if (to <= other.from || from >= other.to) continue;
      if (other.from - from > to - other.to) to = other.from; else from = other.to;
    }
    if (to - from < (o.kind === 'gap' ? 0.02 : 0.3)) continue;
    const line = side(o.from, o.to);
    const swing = dot(turned(line.dir), turned(wall.dir)) * (o.flip ? -1 : 1);
    holes.push({ kind: o.kind, entrance: o.entrance, from, to, hingeFirst: dot(line.dir, wall.dir) > 0, into: swing > 0 ? 1 : -1 });
  }
  return holes.sort((a, b) => a.from - b.from);
}

/** The floor as a grid of small squares: which of them are indoors. */
export function floorGrid(walls, rooms, thick) {
  const cell = 0.1;
  const points = [...walls.flatMap((w) => [w.a, w.b]), ...rooms.flatMap(cornersOf)];
  if (!points.length) return null;
  const pad = 0.5;
  const x0 = Math.min(...points.map((p) => p[0])) - pad;
  const z0 = Math.min(...points.map((p) => p[1])) - pad;
  const nx = Math.min(1500, Math.ceil((Math.max(...points.map((p) => p[0])) + pad - x0) / cell));
  const nz = Math.min(1500, Math.ceil((Math.max(...points.map((p) => p[1])) + pad - z0) / cell));
  const wall = new Uint8Array(nx * nz);
  const reach = thick / 2 + cell * 0.6;
  for (const w of walls) {
    const [i0, i1] = [w.a[0], w.b[0]].sort((a, b) => a - b).map((x) => (x - x0) / cell);
    const [j0, j1] = [w.a[1], w.b[1]].sort((a, b) => a - b).map((z) => (z - z0) / cell);
    const m = reach / cell + 1;
    for (let j = Math.max(0, Math.floor(j0 - m)); j < Math.min(nz, j1 + m); j += 1) {
      for (let i = Math.max(0, Math.floor(i0 - m)); i < Math.min(nx, i1 + m); i += 1) {
        const at = along(w, [x0 + (i + 0.5) * cell, z0 + (j + 0.5) * cell]);
        if (Math.abs(at.off) <= reach && at.t > -reach && at.t < w.length + reach) wall[j * nx + i] = 1;
      }
    }
  }
  // Walk in from outside; whatever cannot be reached is indoors.
  const outside = new Uint8Array(nx * nz);
  const queue = [0];
  outside[0] = 1;
  while (queue.length) {
    const c = queue.pop();
    const i = c % nx;
    for (const n of [i > 0 ? c - 1 : -1, i < nx - 1 ? c + 1 : -1, c - nx, c + nx]) {
      if (n >= 0 && n < nx * nz && !outside[n] && !wall[n]) { outside[n] = 1; queue.push(n); }
    }
  }
  const indoors = outside.map((v) => (v ? 0 : 1));
  const grid = { cell, x0, z0, nx, nz, indoors, wall };
  for (const room of rooms) fill(grid, cornersOf(room), indoors, 1);
  return grid;
}

/** Mark the squares inside an outline. */
export function fill(grid, points, target, value) {
  const { cell, x0, z0, nx, nz } = grid;
  const xs = points.map((p) => p[0]);
  const zs = points.map((p) => p[1]);
  for (let j = Math.max(0, Math.floor((Math.min(...zs) - z0) / cell)); j < Math.min(nz, (Math.max(...zs) - z0) / cell); j += 1) {
    for (let i = Math.max(0, Math.floor((Math.min(...xs) - x0) / cell)); i < Math.min(nx, (Math.max(...xs) - x0) / cell); i += 1) {
      if (inside(points, x0 + (i + 0.5) * cell, z0 + (j + 0.5) * cell)) target[j * nx + i] = value;
    }
  }
}

/** The marked squares as a few big rectangles: [x, z, width, depth]. */
export function rectsOf(grid, marked) {
  const { cell, x0, z0, nx, nz } = grid;
  const out = [];
  let open = new Map();
  for (let j = 0; j <= nz; j += 1) {
    const next = new Map();
    for (let i = 0; j < nz && i < nx; i += 1) {
      if (!marked[j * nx + i]) continue;
      const start = i;
      while (i < nx && marked[j * nx + i]) i += 1;
      const key = `${start}:${i}`;
      next.set(key, open.get(key) ?? j);
      open.delete(key);
    }
    for (const [key, from] of open) {
      const [a, b] = key.split(':').map(Number);
      out.push([x0 + a * cell, z0 + from * cell, (b - a) * cell, (j - from) * cell]);
    }
    open = next;
  }
  return out;
}

/**
 * A walk from the entrance through the rooms, nearest next, keeping to the
 * middle of the aisles and out of walls and furniture.
 */
export function walkRoute({ walls, openings, blocks, start, stops, bounds }) {
  const cell = 0.15;
  const [x0, z0, x1, z1] = bounds;
  const nx = Math.ceil((x1 - x0) / cell) + 1;
  const nz = Math.ceil((z1 - z0) / cell) + 1;
  if (nx * nz > 250000) return [];
  const at = (c) => [x0 + (c % nx) * cell, z0 + Math.floor(c / nx) * cell];
  const solid = walls.flatMap((w) => remaining(w.length, holesOn(w, openings).filter((h) => h.kind !== 'window').map((h) => [h.from, h.to]))
    .map(([a, b]) => side(pointOn(w, a), pointOn(w, b))));
  const cost = new Float32Array(nx * nz);
  for (let c = 0; c < cost.length; c += 1) {
    const p = at(c);
    let near = 3;
    for (const s of solid) {
      const on = along(s, p);
      const t = clamp(on.t, 0, s.length);
      near = Math.min(near, Math.hypot(on.t - t, on.off) - 0.1);
    }
    for (const [x, z, w, d] of blocks) near = Math.min(near, Math.hypot(Math.max(x - p[0], 0, p[0] - x - w), Math.max(z - p[1], 0, p[1] - z - d)));
    cost[c] = near < 0.22 ? 0 : 1 + Math.max(0, 0.76 - near) * 6.5;
  }
  const nearest = (p) => {
    let best = -1;
    let far = Infinity;
    for (let c = 0; c < cost.length; c += 1) {
      if (!cost[c]) continue;
      const q = at(c);
      const d = Math.hypot(q[0] - p[0], q[1] - p[1]);
      if (d < far) { far = d; best = c; }
    }
    return far < 2 ? best : -1;
  };
  /** Cheapest way from one square to every other. */
  const spread = (from) => {
    const dist = new Float64Array(cost.length).fill(Infinity);
    const came = new Int32Array(cost.length).fill(-1);
    const heap = [[0, from]];
    dist[from] = 0;
    while (heap.length) {
      const [d, c] = heap[0];
      const last = heap.pop();
      if (heap.length) {
        heap[0] = last;
        for (let i = 0; ;) {
          const l = 2 * i + 1;
          const small = l + 1 < heap.length && heap[l + 1][0] < heap[l][0] ? l + 1 : l;
          if (small >= heap.length || heap[small][0] >= heap[i][0]) break;
          [heap[i], heap[small]] = [heap[small], heap[i]];
          i = small;
        }
      }
      if (d > dist[c]) continue;
      const i = c % nx;
      const j = (c - i) / nx;
      for (let dj = -1; dj <= 1; dj += 1) {
        for (let di = -1; di <= 1; di += 1) {
          if ((!di && !dj) || i + di < 0 || i + di >= nx || j + dj < 0 || j + dj >= nz) continue;
          const n = c + di + dj * nx;
          const way = d + cost[n] * Math.hypot(di, dj);
          if (!cost[n] || way >= dist[n]) continue;
          dist[n] = way;
          came[n] = c;
          heap.push([way, n]);
          for (let k = heap.length - 1; k > 0;) {
            const up = (k - 1) >> 1;
            if (heap[up][0] <= heap[k][0]) break;
            [heap[up], heap[k]] = [heap[k], heap[up]];
            k = up;
          }
        }
      }
    }
    return { dist, came };
  };
  let here = nearest(start);
  const left = new Set(stops.map(nearest).filter((c) => c >= 0 && c !== here));
  if (here < 0) return [];
  const route = [here];
  while (left.size) {
    const { dist, came } = spread(here);
    const next = [...left].reduce((a, b) => (dist[b] < dist[a] ? b : a));
    // Cut off by walls or furniture: it is seen from above, not walked to.
    if (dist[next] === Infinity) break;
    const leg = [];
    for (let c = next; c !== here; c = came[c]) leg.push(c);
    route.push(...leg.reverse());
    left.delete(next);
    here = next;
  }
  let path = route.map(at);
  for (let round = 0; round < 40; round += 1) {
    path = path.map((p, i) => (i && i < path.length - 1 ? [0, 1].map((n) => (path[i - 1][n] + p[n] * 2 + path[i + 1][n]) / 4) : p));
  }
  return path;
}
