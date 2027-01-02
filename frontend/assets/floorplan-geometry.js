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
