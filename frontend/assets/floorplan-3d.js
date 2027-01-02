/**
 * The 3D of a floor plan.
 *
 * Built in the browser from the layout's rectangles: floors and walls
 * carry the chosen tiles at their real size, and each kind of space
 * gets simple furniture so it reads as that room. Two views: the whole
 * floor as a cut-away model, and one space at a time.
 */
import * as THREE from './vendor/three/three.module.min.js';
import { OrbitControls } from './vendor/three/OrbitControls.js';
import { RoomEnvironment } from './vendor/three/RoomEnvironment.js';
import { RoundedBoxGeometry } from './vendor/three/RoundedBoxGeometry.js';
import { Reflector } from './vendor/three/Reflector.js';
import { GLTFExporter } from './vendor/three/exporters/GLTFExporter.js';
import { outline, sidesOf, side as sideBetween, spanOn, innerRect, inside } from './floorplan-geometry.js';

const WALL_HEIGHT = 2.8;
const CUT_HEIGHT = 1.1;
const THICK = 0.08;
const OUTDOOR = new Set(['balcony', 'parking', 'garden']);
const NO_WALLS = new Set(['furniture', 'sitting', 'lobby']);
const EYE = 1.55;
const OPEN_PLAN = new Set(['vanity']);
/** Metres: how far off a wall a line may be drawn and still belong to it. */
const REACH = 0.4;
const RISER = 0.17;
const COLUMN_SHAPES = ['square', 'rect', 'circular'];

const flat = (color, extra) => new THREE.MeshStandardMaterial({ color, roughness: 0.8, ...extra });
const M = {
  wall: flat('#efe9df'), cap: flat('#b9ad9a'), wood: flat('#8a6440'), dark: flat('#3b332c'),
  fabric: flat('#c9bba6'), white: flat('#f6f4ef', { roughness: 0.35 }), metal: flat('#9aa0a6', { metalness: 0.6, roughness: 0.35 }),
  glass: flat('#a9d3e6', { transparent: true, opacity: 0.35 }), green: flat('#5d7f4c'), accent: flat('#8a6a3b'),
  entrance: flat('#c9a227', { roughness: 0.3, metalness: 0.35 }), entranceMat: flat('#8a5a34', { roughness: 0.9 }),
  column: flat('#bdb6a6', { roughness: 0.55 }),
};

/** "600x1200", "600 X 1200 mm" -> metres. */
function tileSize(tile) {
  const m = String((tile && tile.size) || '').match(/(\d{2,4})\s*[x×*]\s*(\d{2,4})/i);
  return m ? [Number(m[1]) / 1000, Number(m[2]) / 1000] : [0.6, 0.6];
}

export function createViewer(host, { layout, tiles, textureUrl }) {
  // The drawing buffer is kept so a view can be saved for the photo render.
  const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  host.appendChild(renderer.domElement);

  // Colour grading: exposure is the renderer's own tone-mapping control;
  // contrast/saturation/brightness are a CSS filter on the canvas, cheap
  // and good enough for a studio preview without a post-process pipeline.
  const clamp01 = (n, lo, hi, fallback) => { const v = Number(n); return Number.isFinite(v) ? Math.min(hi, Math.max(lo, v)) : fallback; };
  const grading = { exposure: 0.95, contrast: 1, saturation: 1, brightness: 1 };
  function cssFilter() { return `contrast(${grading.contrast}) saturate(${grading.saturation}) brightness(${grading.brightness})`; }
  function applyGrading() {
    renderer.toneMappingExposure = grading.exposure;
    renderer.domElement.style.filter = cssFilter();
  }
  applyGrading();

  const scene = new THREE.Scene();
  // A real sky: blue overhead, pale at the horizon.
  const sky = document.createElement('canvas');
  sky.width = 4;
  sky.height = 256;
  const sg = sky.getContext('2d');
  const gradient = sg.createLinearGradient(0, 0, 0, 256);
  for (const [at, colour] of [[0, '#3f86d4'], [0.38, '#8fc3ee'], [0.5, '#eef6fb'], [0.52, '#cdd8c2'], [1, '#a9b794']]) gradient.addColorStop(at, colour);
  sg.fillStyle = gradient;
  sg.fillRect(0, 0, 4, 256);
  const skyTexture = new THREE.CanvasTexture(sky);
  skyTexture.colorSpace = THREE.SRGBColorSpace;
  skyTexture.mapping = THREE.EquirectangularReflectionMapping;
  scene.background = skyTexture;
  // Soft indoor reflections, which is what makes a polished tile read as one.
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
  const ground = new THREE.Mesh(new THREE.BufferGeometry(), new THREE.MeshStandardMaterial({ color: '#8fa870', roughness: 1 }));
  ground.rotation.x = -Math.PI / 2;
  ground.position.y = -0.14;
  ground.receiveShadow = true;
  scene.add(ground);
  const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 1000);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.maxPolarAngle = Math.PI / 2 - 0.05;
  controls.autoRotateSpeed = 1.2;

  scene.add(new THREE.HemisphereLight('#dceeff', '#b8a98c', 0.7));
  const sun = new THREE.DirectionalLight('#fff0d2', 2.2);
  sun.castShadow = true;
  sun.shadow.mapSize.set(4096, 4096);
  sun.shadow.bias = -0.0002;
  sun.shadow.radius = 4;
  scene.add(sun, sun.target);

  const materials = new Map();
  const loader = new THREE.TextureLoader();

  const images = new Map();
  const imageFor = (id) => {
    if (!images.has(id)) images.set(id, new Promise((resolve, reject) => loader.load(textureUrl(id), (t) => resolve(t.image), undefined, reject)));
    return images.get(id);
  };

  const isGlossy = (id) => !!(id && tiles[id] && /gloss|polish|shin/i.test(String(tiles[id].finish || '')));

  /** One material per tile and way of laying it; UVs are in metres. */
  function tileMaterial(id, room, fallback) {
    if (!id || !tiles[id]) return fallback;
    const spacer = room.spacer ?? 2;
    const grout = room.grout || '#b9b0a2';
    const pattern = room.pattern || 'straight';
    const key = [id, spacer, grout, pattern].join('|');
    if (materials.has(key)) return materials.get(key);
    const glossy = isGlossy(id);
    const material = flat('#d9d0c1', { roughness: glossy ? 0.08 : 0.5, metalness: 0, side: THREE.DoubleSide, envMapIntensity: glossy ? 0.9 : 0.35 });
    materials.set(key, material);
    imageFor(id).then((img) => {
      let [w, h] = tileSize(tiles[id]);
      // The catalog writes a size either way round; the picture decides.
      if ((img.width > img.height) !== (w > h) && img.width !== img.height) [w, h] = [h, w];
      const px = 1024 / Math.max(w, h);
      const rows = pattern === 'brick' ? 2 : 1;
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(2, Math.round(w * px));
      canvas.height = Math.max(2, Math.round(h * px)) * rows;
      const g = canvas.getContext('2d');
      const th = canvas.height / rows;
      const joint = spacer > 0 ? Math.max(1, (spacer / 1000) * px) : 0;
      const lay = (x, y) => {
        g.drawImage(img, x, y, canvas.width, th);
        if (!joint) return;
        g.strokeStyle = grout;
        g.lineWidth = joint;
        g.strokeRect(x, y, canvas.width, th);
      };
      lay(0, 0);
      if (rows === 2) {
        lay(-canvas.width / 2, th);
        lay(canvas.width / 2, th);
      }
      const texture = new THREE.CanvasTexture(canvas);
      texture.colorSpace = THREE.SRGBColorSpace;
      texture.wrapS = texture.wrapT = THREE.RepeatWrapping;
      texture.anisotropy = renderer.capabilities.getMaxAnisotropy();
      texture.repeat.set(1 / w, 1 / (h * rows));
      if (pattern === 'diagonal') texture.rotation = Math.PI / 4;
      material.map = texture;
      material.color.set('#ffffff');
      material.needsUpdate = true;
    }).catch(() => {});
    return material;
  }

  /** A rectangle whose UVs are its own size in metres. */
  function surface(width, height, material, u0 = 0, v0 = 0) {
    const geometry = new THREE.PlaneGeometry(width, height);
    const uv = geometry.attributes.uv;
    for (let i = 0; i < uv.count; i += 1) uv.setXY(i, u0 + uv.getX(i) * width, v0 + uv.getY(i) * height);
    const mesh = new THREE.Mesh(geometry, material);
    mesh.receiveShadow = true;
    return mesh;
  }

  function box(group, w, h, d, material, x, y, z) {
    // Softened edges on anything furniture-sized; walls stay crisp.
    const smallest = Math.min(w, h, d);
    const geometry = smallest > 0.09
      ? new RoundedBoxGeometry(w, h, d, 2, Math.min(0.05, smallest * 0.3))
      : new THREE.BoxGeometry(w, h, d);
    const mesh = new THREE.Mesh(geometry, material);
    mesh.position.set(x, y + h / 2, z);
    mesh.castShadow = mesh.receiveShadow = true;
    group.add(mesh);
    return mesh;
  }

  /** A shape on the floor from points in metres, its UVs in metres too. */
  function shapeOf(points, holes = []) {
    const trace = (target, list) => { target.setFromPoints(list.map(([x, z]) => new THREE.Vector2(x, -z))); return target; };
    const shape = trace(new THREE.Shape(), points);
    shape.holes = holes.map((hole) => trace(new THREE.Path(), hole));
    return shape;
  }

  /** A drawn line's ends, in metres. */
  function metres(line) {
    const floor = currentFloor();
    const scale = floor.scale || 1;
    return [[line.x1 * scale, (line.y1 / floor.aspect) * scale], [line.x2 * scale, (line.y2 / floor.aspect) * scale]];
  }

  /** What is cut out of one wall: openings read by the AI, and those drawn by hand. */
  function holesOn(wall, room) {
    const wanted = [];
    for (const line of currentFloor().lines || []) {
      if (!['gap', 'door', 'window'].includes(line.kind)) continue;
      const span = spanOn(wall, ...metres(line), REACH);
      if (span) wanted.push({ kind: line.kind, entrance: line.entrance, from: span[0], to: span[1] });
    }
    if (room && wall.name) {
      // `at` is counted from the west or north end, whichever way the side is walked.
      const backwards = wall.name === 'south' || wall.name === 'west';
      for (const [kind, list] of [['door', room.doors], ['window', room.windows]]) {
        for (const o of list.filter((item) => item.wall === wall.name)) {
          const width = Math.min(o.width, wall.length * 0.9);
          const from = Math.max(0, Math.min(wall.length - width, (backwards ? 1 - o.at : o.at) * wall.length - width / 2));
          wanted.push({ kind, entrance: o.entrance, from, to: from + width });
        }
      }
    }
    // Where there is no wall there is no door in it; otherwise the first one drawn keeps its place.
    const holes = [];
    const order = { gap: 0, door: 1, window: 2 };
    for (const hole of wanted.sort((a, b) => order[a.kind] - order[b.kind])) {
      for (const other of holes) {
        if (hole.to <= other.from || hole.from >= other.to) continue;
        if (other.from - hole.from > hole.to - other.to) hole.to = other.from; else hole.from = other.to;
      }
      if (hole.to - hole.from < (hole.kind === 'gap' ? 0.02 : 0.3)) continue;
      const [y0, y1] = { gap: [0, WALL_HEIGHT], door: [0, 2.1], window: [0.9, 2.1] }[hole.kind];
      holes.push({ ...hole, y0, y1, glass: hole.kind === 'window' });
    }
    return holes.sort((a, b) => a.from - b.from);
  }

  /** One wall, with its doors, windows and gaps cut out of it. */
  function buildWall(edge, material, room) {
    const { length } = edge;
    const wall = new THREE.Group();
    const holes = holesOn(edge, room);

    // `a` runs along the wall from its first end.
    const piece = (a0, a1, y0, y1) => {
      if (a1 - a0 < 0.01 || y1 - y0 < 0.01) return;
      const w = a1 - a0;
      const h = y1 - y0;
      const mid = (a0 + a1) / 2 - length / 2;
      box(wall, w, h, THICK, M.wall, mid, y0, -THICK / 2);
      const face = surface(w, h, material, a0, y0);
      face.position.set(mid, y0 + h / 2, 0.002);
      wall.add(face);
      if (!room) {
        // A wall standing on its own is seen from behind as well.
        const behind = surface(w, h, material, a0, y0);
        behind.rotation.y = Math.PI;
        behind.position.set(mid, y0 + h / 2, -THICK - 0.002);
        wall.add(behind);
      }
      if (y1 === WALL_HEIGHT) box(wall, w, 0.03, THICK + 0.01, M.cap, mid, WALL_HEIGHT, -THICK / 2);
    };

    let cursor = 0;
    for (const hole of holes) {
      piece(cursor, hole.from, 0, WALL_HEIGHT);
      piece(hole.from, hole.to, 0, hole.y0);
      piece(hole.from, hole.to, hole.y1, WALL_HEIGHT);
      if (hole.glass) box(wall, hole.to - hole.from, hole.y1 - hole.y0, 0.02, M.glass, (hole.from + hole.to) / 2 - length / 2, hole.y0, -THICK / 2);
      if (hole.entrance) {
        // The building's main entrance reads differently from any other door:
        // a bright frame, and a mat just inside so it also stands out from above.
        const doorW = hole.to - hole.from;
        const mid = (hole.from + hole.to) / 2 - length / 2;
        for (const side of [-1, 1]) box(wall, 0.05, hole.y1, THICK + 0.02, M.entrance, mid + side * (doorW / 2 + 0.02), 0, -THICK / 2);
        box(wall, doorW + 0.14, 0.05, THICK + 0.02, M.entrance, mid, hole.y1, -THICK / 2);
        const mat = surface(doorW + 0.3, 0.5, M.entranceMat);
        mat.rotation.x = -Math.PI / 2;
        mat.position.set(mid, 0.004, 0.3);
        wall.add(mat);
        // A soft light shaft and warm glow, walked-in view only: cheap
        // (one translucent mesh, no extra render pass) and it would only
        // clutter the flat dollhouse/top editing views.
        if (mode === 'walk') {
          const beamMat = new THREE.MeshBasicMaterial({
            color: '#fff3d6', transparent: true, opacity: 0.12,
            blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide,
          });
          const beam = new THREE.Mesh(new THREE.ConeGeometry(Math.max(doorW * 0.7, 0.5), hole.y1, 14, 1, true), beamMat);
          beam.position.set(mid, hole.y1 / 2, 0.6);
          wall.add(beam);
          const glow = new THREE.PointLight('#ffe8c2', 3, 6, 2);
          glow.position.set(mid, hole.y1 - 0.2, 0.5);
          wall.add(glow);
        }
      }
      cursor = hole.to;
    }
    piece(cursor, length, 0, WALL_HEIGHT);

    // Local +z faces into the room, which is on the right of each side.
    const [dx, dz] = edge.dir;
    wall.position.set((edge.a[0] + edge.b[0]) / 2, 0, (edge.a[1] + edge.b[1]) / 2);
    wall.rotation.y = Math.atan2(-dz, dx);
    wall.userData.outward = room ? new THREE.Vector3(dz, 0, -dx) : new THREE.Vector3();
    return wall;
  }

  /** Where a stair's walking line runs, in metres on the plan. */
  const pathOf = (room) => room.stairs.path.map(([u, v]) => [room.x + u * room.w, room.y + v * room.d]);

  /** Steps along the drawn walking line: rising for "up", into the floor for "down". */
  function buildStairs(room) {
    const group = new THREE.Group();
    const path = pathOf(room);
    const runs = path.slice(1).map((p, i) => sideBetween(path[i], p)).filter((r) => r.length > 0.05);
    const total = runs.reduce((n, r) => n + r.length, 0);
    if (!total) return { group, depth: 0 };
    const steps = Math.max(3, Math.min(Math.floor(WALL_HEIGHT / RISER), Math.round(total / 0.28)));
    const tread = total / steps;
    const down = room.stairs.flow === 'down';
    const straight = runs.length === 1;
    const across = Math.abs(runs[0].dir[0]) > 0.7 ? room.d : room.w;
    const width = straight ? Math.max(0.4, across - 0.1) : Math.max(0.6, Math.min(1.3, Math.min(room.w, room.d) * 0.3));
    for (let i = 0; i < steps; i += 1) {
      let t = (i + 0.5) * tread;
      let run = runs[0];
      for (const r of runs) { run = r; if (t <= r.length) break; if (r !== runs[runs.length - 1]) t -= r.length; }
      // The step at a turn is a square landing, so no corner is left open.
      const turn = !straight && ((t < tread && run !== runs[0]) || (run.length - t < tread && run !== runs[runs.length - 1]));
      const height = down ? (steps - i) * RISER : (i + 1) * RISER;
      const step = box(group, turn ? width : tread, height, width, M.wood, run.a[0] + run.dir[0] * t, down ? -steps * RISER - RISER : 0, run.a[1] + run.dir[1] * t);
      step.rotation.y = Math.atan2(-run.dir[1], run.dir[0]);
    }
    return { group, depth: down ? (steps + 1) * RISER : 0 };
  }

  function furnish(group, { type, w, d }) {
    const back = -d / 2;
    const fit = (size, available) => Math.min(size, Math.max(0.3, available - 0.3));
    const add = (bw, bh, bd, mat, x, z, y = 0) => box(group, bw, bh, bd, mat, x, y, z);
    const vanity = (x, z, width) => {
      add(width, 0.8, 0.5, M.wood, x, z);
      add(width + 0.04, 0.05, 0.54, M.white, x, z, 0.8);
      add(width * 0.45, 0.14, 0.34, M.white, x, z, 0.85);
      if (focusId) add(width * 0.8, 0.8, 0.03, M.glass, x, z - 0.23, 1.2);
    };
    const wc = (x, z) => {
      add(0.38, 0.4, 0.55, M.white, x, z);
      add(0.42, 0.45, 0.18, M.white, x, z - 0.3, 0.35);
    };
    const table = (tw, td, x, z) => {
      add(tw, 0.06, td, M.wood, x, z, 0.72);
      for (const sx of [-1, 1]) for (const sz of [-1, 1]) add(0.06, 0.72, 0.06, M.dark, x + sx * (tw / 2 - 0.08), z + sz * (td / 2 - 0.08));
    };

    const plant = (x, z) => {
      add(0.3, 0.4, 0.3, M.white, x, z);
      for (const [dx, dy, dz, r] of [[0, 0.62, 0, 0.24], [0.1, 0.85, 0.05, 0.17], [-0.1, 0.8, -0.06, 0.15]]) {
        const leaf = new THREE.Mesh(new THREE.IcosahedronGeometry(r, 1), M.green);
        leaf.position.set(x + dx, dy, z + dz);
        leaf.castShadow = true;
        group.add(leaf);
      }
    };
    if (['living', 'bedroom', 'dining', 'lobby', 'office'].includes(type) && w > 2.6 && d > 2.6) plant(w / 2 - 0.3, -d / 2 + 0.3);
    if (['living', 'bedroom'].includes(type) && w > 2.4 && d > 2.4) add(w * 0.6, 0.015, d * 0.45, M.fabric, 0, 0.1);

    if (type === 'furniture') {
      add(w, 0.75, d, M.wood, 0, 0);
      add(w + 0.02, 0.04, d + 0.02, M.white, 0, 0, 0.75);
    } else if (type === 'lift') {
      add(w * 0.8, 2.2, 0.06, M.metal, 0, back + 0.1);
      add(0.02, 2.2, 0.08, M.dark, 0, back + 0.11);
    } else if (type === 'lobby' || type === 'sitting') {
      for (const s of [-1, 1]) {
        add(0.75, 0.42, 0.75, M.fabric, s * Math.min(0.9, w / 4), 0);
        add(0.75, 0.4, 0.18, M.fabric, s * Math.min(0.9, w / 4), -0.3, 0.42);
      }
      table(0.55, 0.55, 0, Math.min(0.7, d / 4));
    } else if (type === 'office') {
      table(fit(1.4, w), 0.7, 0, 0);
      add(0.5, 0.45, 0.5, M.dark, 0, 0.7);
    } else if (type === 'pantry') {
      add(w - 0.1, 0.9, 0.5, M.wood, 0, back + 0.28);
      add(w - 0.1, 0.04, 0.54, M.white, 0, back + 0.29, 0.9);
    } else if (type === 'washing') {
      for (const s of [-1, 1]) add(0.6, 0.85, 0.6, M.white, s * Math.min(0.4, w / 4), back + 0.35);
    } else if (type === 'garden') {
      for (const [px, pz] of [[-0.3, -0.3], [0.3, -0.2], [-0.2, 0.3], [0.32, 0.32]]) plant(px * w, pz * d);
    } else if (type === 'bedroom') {
      const bw = fit(1.7, w);
      const bd = fit(2.05, d);
      add(bw, 0.35, bd, M.wood, 0, back + bd / 2 + 0.05);
      add(bw - 0.08, 0.2, bd - 0.1, M.fabric, 0, back + bd / 2 + 0.08, 0.35);
      add(bw, 1.05, 0.08, M.accent, 0, back + 0.08);
      for (const s of [-1, 1]) add(bw * 0.35, 0.12, 0.35, M.white, s * bw * 0.23, back + 0.35, 0.55);
      if (w > bw + 1.1) for (const s of [-1, 1]) add(0.45, 0.45, 0.4, M.wood, s * (bw / 2 + 0.3), back + 0.3);
    } else if (type === 'living') {
      const sw = fit(2.2, w);
      add(sw, 0.42, 0.85, M.fabric, 0, back + 0.55);
      add(sw, 0.45, 0.22, M.fabric, 0, back + 0.23, 0.42);
      for (const s of [-1, 1]) add(0.18, 0.62, 0.85, M.fabric, s * (sw / 2 - 0.09), back + 0.55);
      if (d > 2.4) table(fit(1.1, w), 0.6, 0, back + 1.6);
      if (d > 3) add(fit(1.8, w), 0.45, 0.4, M.wood, 0, d / 2 - 0.3);
    } else if (type === 'dining') {
      const tw = fit(1.6, w);
      const td = fit(0.95, d);
      table(tw, td, 0, 0);
      for (const sx of [-0.28, 0.28]) for (const s of [-1, 1]) {
        add(0.42, 0.45, 0.42, M.fabric, sx * tw, s * (td / 2 + 0.2));
        add(0.42, 0.45, 0.07, M.fabric, sx * tw, s * (td / 2 + 0.4), 0.45);
      }
    } else if (type === 'kitchen' || type === 'utility') {
      const run = w - 0.1;
      add(run, 0.86, 0.6, M.wood, 0, back + 0.33);
      add(run, 0.04, 0.64, M.dark, 0, back + 0.34, 0.86);
      if (focusId) add(run * 0.7, 0.7, 0.34, M.white, -run * 0.15, back + 0.2, 1.55);
      add(0.6, 0.02, 0.45, M.metal, -run * 0.2, back + 0.34, 0.9);
      add(0.5, 0.02, 0.4, M.metal, run * 0.25, back + 0.34, 0.9);
      if (w > 1.9 && d > 2.2) add(0.7, 1.8, 0.65, M.metal, w / 2 - 0.4, d / 2 - 0.4);
    } else if (type === 'bathroom' || type === 'powder') {
      vanity(-w / 2 + fit(0.9, w) / 2 + 0.1, back + 0.3, fit(0.9, w));
      wc(w / 2 - 0.35, d > 1.6 ? 0 : back + 0.45);
      if (type === 'bathroom' && d > 1.9 && w > 1.3) {
        add(0.02, 2, 0.9, M.glass, -w / 2 + 1, d / 2 - 0.45);
        add(0.25, 0.04, 0.25, M.metal, -w / 2 + 0.5, d / 2 - 0.45, 2.15);
      }
    } else if (type === 'vanity') {
      vanity(0, back + 0.3, fit(1.2, w));
    } else if (type === 'balcony') {
      for (const [x, z] of [[-w / 2 + 0.25, d / 2 - 0.25], [w / 2 - 0.25, d / 2 - 0.25]]) {
        add(0.28, 0.35, 0.28, M.dark, x, z);
        add(0.4, 0.45, 0.4, M.green, x, z, 0.35);
      }
    } else if (type === 'parking') {
      const along = d >= w;
      const car = new THREE.Group();
      const paint = flat('#7d2f2a', { metalness: 0.4, roughness: 0.35 });
      box(car, 1.75, 0.45, 4, paint, 0, 0.3, 0);
      box(car, 1.55, 0.45, 1.9, M.glass, 0, 0.75, -0.2);
      box(car, 1.5, 0.08, 1.4, paint, 0, 1.2, -0.25);
      for (const sx of [-0.55, 0.55]) box(car, 0.35, 0.12, 0.04, M.white, sx, 0.52, 2.01);
      const tyre = new THREE.CylinderGeometry(0.33, 0.33, 0.24, 20);
      for (const sx of [-0.85, 0.85]) {
        for (const sz of [-1.35, 1.35]) {
          const wheel = new THREE.Mesh(tyre.clone(), M.dark);
          wheel.rotation.z = Math.PI / 2;
          wheel.position.set(sx, 0.33, sz);
          wheel.castShadow = true;
          car.add(wheel);
        }
      }
      const span = along ? [w, d] : [d, w];
      car.scale.setScalar(Math.min(1, (span[0] - 0.4) / 1.9, (span[1] - 0.4) / 3.9));
      if (!along) car.rotation.y = Math.PI / 2;
      group.add(car);
    } else if (type === 'staircase') {
      const steps = 12;
      for (let i = 0; i < steps; i += 1) add(Math.max(0.4, w - 0.2), 0.16 * (i + 1), (d - 0.2) / steps, M.wood, 0, d / 2 - 0.1 - ((d - 0.2) / steps) * (i + 0.5));
    } else if (type === 'study') {
      table(fit(1.3, w), 0.6, 0, back + 0.4);
      add(0.45, 0.45, 0.45, M.fabric, 0, back + 1);
    } else if (type === 'pooja') {
      add(fit(0.9, w), 0.7, 0.4, M.wood, 0, back + 0.25);
      add(0.3, 0.45, 0.2, M.accent, 0, back + 0.2, 0.7);
    }
  }

  let floorIndex = Math.max(0, layout.floors.findIndex((f) => f.rooms.length));
  let focusId = null;
  let model = null;
  let walls = [];
  let flight = null;
  let mode = 'orbit';
  const look = { yaw: 0, pitch: -0.08 };
  let glide = null;

  const currentFloor = () => layout.floors[floorIndex] || layout.floors[0];
  const rooms = () => currentFloor().rooms;

  /** Does a column's plan footprint fall inside a room's? */
  function overlapsRoom(column, room) {
    return column.x < room.x + room.w && column.x + column.w > room.x
      && column.y < room.y + room.d && column.y + column.d > room.y;
  }

  /** Every column on the floor, as one GPU-instanced mesh per shape. */
  function buildColumns(floor, focusRoom) {
    const columns = (floor.columns || []).filter((c) => !focusRoom || overlapsRoom(c, focusRoom));
    if (!columns.length) return null;
    const group = new THREE.Group();
    const height = floor.wallHeight || WALL_HEIGHT;
    for (const shape of COLUMN_SHAPES) {
      const list = columns.filter((c) => c.shape === shape);
      if (!list.length) continue;
      const geometry = shape === 'circular' ? new THREE.CylinderGeometry(0.5, 0.5, 1, 20) : new THREE.BoxGeometry(1, 1, 1);
      const mesh = new THREE.InstancedMesh(geometry, M.column, list.length);
      mesh.castShadow = mesh.receiveShadow = true;
      const m = new THREE.Matrix4();
      list.forEach((c, i) => {
        const diameter = (c.w + c.d) / 2;
        const sx = shape === 'circular' ? diameter : c.w;
        const sz = shape === 'circular' ? diameter : c.d;
        m.makeScale(sx, height, sz);
        m.setPosition(c.x + c.w / 2, height / 2, c.y + c.d / 2);
        mesh.setMatrixAt(i, m);
      });
      mesh.instanceMatrix.needsUpdate = true;
      group.add(mesh);
    }
    return group;
  }

  function build() {
    if (model) {
      scene.remove(model);
      model.traverse((o) => { if (o.geometry) o.geometry.dispose(); if (o.isReflector) o.dispose(); });
    }
    model = new THREE.Group();
    walls = [];
    // The openings that stairs going down leave in the floor.
    const flights = new Map(rooms().filter((r) => r.type === 'staircase' && r.stairs && (!focusId || r.id === focusId)).map((r) => [r.id, buildStairs(r)]));
    const pits = rooms().filter((r) => flights.get(r.id)?.depth).map((r) => ({ id: r.id, points: outline(r).map(([u, v]) => [r.x + u * r.w, r.y + v * r.d]) }));
    for (const room of rooms()) {
      if (focusId && room.id !== focusId) continue;
      const points = outline(room).map(([u, v]) => [(u - 0.5) * room.w, (v - 0.5) * room.d]);
      const sides = sidesOf(points);
      const onPlan = (edge) => sideBetween(...[edge.a, edge.b].map(([x, z]) => [x + room.x + room.w / 2, z + room.y + room.d / 2]));
      const stairs = flights.get(room.id);
      const sunk = stairs && stairs.depth > 0;
      // A hall around such stairs is open over them too.
      const holes = pits.filter((pit) => pit.id !== room.id && pit.points.every(([x, z]) => inside(outline(room), (x - room.x) / room.w, (z - room.y) / room.d)))
        .map((pit) => pit.points.map(([x, z]) => [x - room.x - room.w / 2, z - room.y - room.d / 2]));
      const shaped = room.points || holes.length > 0;
      const group = new THREE.Group();
      group.position.set(room.x + room.w / 2, 0, room.y + room.d / 2);
      group.userData.roomId = room.id;

      const plain = room.type === 'garden' ? flat('#6f9a55') : flat(mode === 'top' && !room.floorTileId ? room.color : '#d9d0c1', { side: THREE.DoubleSide });
      const floorMaterial = tileMaterial(room.floorTileId, room, plain);
      let floor;
      if (shaped) {
        floor = new THREE.Mesh(new THREE.ShapeGeometry(shapeOf(points, holes)), floorMaterial);
        floor.receiveShadow = true;
      } else floor = surface(room.w, room.d, floorMaterial, room.x, room.y);
      floor.rotation.x = -Math.PI / 2;
      // Overlapping spaces (a vanity inside a passage) must not flicker.
      floor.position.y = OPEN_PLAN.has(room.type) ? 0.006 : 0.001;
      floor.userData.roomId = room.id;
      group.add(floor);
      if (sunk) {
        // Stairs going down: the floor opens, and the steps go into it.
        floor.position.y = -stairs.depth;
        for (const edge of sides) {
          const lining = surface(edge.length, stairs.depth, M.wall);
          lining.position.set((edge.a[0] + edge.b[0]) / 2, -stairs.depth / 2, (edge.a[1] + edge.b[1]) / 2);
          lining.rotation.y = Math.atan2(-edge.dir[1], edge.dir[0]);
          group.add(lining);
        }
      } else if (shaped) {
        const slab = new THREE.Mesh(new THREE.ExtrudeGeometry(shapeOf(points, holes), { depth: 0.12, bevelEnabled: false }), M.cap);
        slab.rotation.x = -Math.PI / 2;
        slab.position.y = -0.125;
        slab.castShadow = slab.receiveShadow = true;
        group.add(slab);
      } else box(group, room.w, 0.12, room.d, M.cap, 0, -0.125, 0);
      if (stairs) model.add(stairs.group);

      // A real mirror reflection, blended low over the tile so the pattern
      // still reads; only for the one focused room -- each reflector is an
      // extra render pass, too costly to run for every room at once.
      if (focusId === room.id && isGlossy(room.floorTileId)) {
        const reflector = new Reflector(room.points ? new THREE.ShapeGeometry(shapeOf(points)) : new THREE.PlaneGeometry(room.w, room.d), { textureWidth: 512, textureHeight: 512, color: '#9c9488' });
        reflector.material.transparent = true;
        reflector.material.opacity = 0.14;
        reflector.material.depthWrite = false;
        reflector.rotation.x = -Math.PI / 2;
        reflector.position.y = 0.003;
        group.add(reflector);
      }

      // The studio's own answer wins over what the kind of space suggests.
      const railed = OUTDOOR.has(room.type) && room.walls === undefined;
      const walled = room.walls ?? (!OUTDOOR.has(room.type) && !NO_WALLS.has(room.type) && !(room.type === 'other' && room.question) && (!OPEN_PLAN.has(room.type) || !!focusId));
      if (railed) {
        for (const edge of sides) {
          const turn = Math.atan2(-edge.dir[1], edge.dir[0]);
          const open = holesOn({ ...onPlan(edge), name: edge.name }, room).filter((h) => h.kind !== 'window');
          const place = (t) => [edge.a[0] + edge.dir[0] * t, edge.a[1] + edge.dir[1] * t];
          let cursor = 0;
          for (const stop of [...open, { from: edge.length, to: edge.length }]) {
            if (stop.from - cursor > 0.05) {
              const [x, z] = place((cursor + stop.from) / 2);
              box(group, stop.from - cursor, 0.05, 0.06, M.metal, x, 0.95, z).rotation.y = turn;
              // A round outline has many short sides; posts go on real corners only.
              if (sides.length <= 12) for (const t of [cursor, stop.from]) { const [px, pz] = place(t); box(group, 0.07, 1, 0.07, M.metal, px, 0, pz); }
            }
            cursor = stop.to;
          }
        }
      } else if (walled) {
        const material = tileMaterial(room.wallTileId, room, M.wall);
        for (const edge of sides) {
          const wall = buildWall({ ...onPlan(edge), name: edge.name }, material, room);
          walls.push(wall);
          model.add(wall);
        }
      }
      if (!stairs) {
        const fit = innerRect(room);
        const inner = new THREE.Group();
        inner.position.set(fit.x + fit.w / 2 - room.x - room.w / 2, 0, fit.y + fit.d / 2 - room.y - room.d / 2);
        furnish(inner, { type: room.type, w: fit.w, d: fit.d });
        group.add(inner);
      }
      // Seen only from inside: a ceiling would hide the dollhouse view.
      if (mode === 'walk' && !OUTDOOR.has(room.type)) {
        const white = flat('#f3efe7', { emissive: '#4a4438', side: THREE.DoubleSide });
        const ceiling = room.points ? new THREE.Mesh(new THREE.ShapeGeometry(shapeOf(points.map(([x, z]) => [x, -z]))), white) : surface(room.w, room.d, white);
        ceiling.rotation.x = Math.PI / 2;
        ceiling.position.y = WALL_HEIGHT;
        ceiling.receiveShadow = false;
        const lamp = new THREE.PointLight('#ffe2b8', Math.min(9, 2 + room.w * room.d * 0.25), 9, 1.8);
        lamp.position.set(0, WALL_HEIGHT - 0.35, 0);
        group.add(ceiling, lamp);
      }
      model.add(group);
    }
    const floor = currentFloor();
    const focusRoom = focusId ? rooms().find((r) => r.id === focusId) : null;
    const columns = buildColumns(floor, focusRoom);
    if (columns) model.add(columns);
    for (const line of (floor.lines || []).filter((l) => l.kind === 'wall')) {
      const [from, to] = metres(line);
      const edge = sideBetween(from, to);
      if (edge.length < 0.05) continue;
      if (focusRoom) {
        const near = (p) => inside(outline(focusRoom), (p[0] - focusRoom.x) / focusRoom.w, (p[1] - focusRoom.y) / focusRoom.d);
        if (!near([(from[0] + to[0]) / 2, (from[1] + to[1]) / 2])) continue;
      }
      const wall = buildWall(edge, M.wall, null);
      walls.push(wall);
      model.add(wall);
    }
    ground.geometry.dispose();
    ground.geometry = new THREE.ShapeGeometry(shapeOf([[-400, -400], [400, -400], [400, 400], [-400, 400]], pits.map((pit) => pit.points)));
    scene.add(model);
  }

  function frame(animate) {
    const bounds = new THREE.Box3();
    for (const room of rooms()) {
      if (focusId && room.id !== focusId) continue;
      bounds.expandByPoint(new THREE.Vector3(room.x, 0, room.y));
      bounds.expandByPoint(new THREE.Vector3(room.x + room.w, 1, room.y + room.d));
    }
    const center = bounds.getCenter(new THREE.Vector3());
    const size = bounds.getSize(new THREE.Vector3());
    const span = Math.max(size.x, size.z, focusId ? 4 : 2.5);
    const fitting = span * (camera.aspect < 1 ? 1.2 / camera.aspect : 1) * (focusId ? 1.6 : 1.35);
    const position = mode === 'top'
      ? center.clone().add(new THREE.Vector3(0, fitting * 1.35, 0.01))
      : center.clone().add(new THREE.Vector3(fitting * 0.25, fitting * (focusId ? 0.75 : 0.95), fitting * 0.8));

    sun.position.set(center.x + span * 0.6, span * 1.6 + 4, center.z + span * 0.4);
    sun.target.position.copy(center);
    Object.assign(sun.shadow.camera, { left: -span, right: span, top: span, bottom: -span, far: span * 5 + 20 });
    sun.shadow.camera.updateProjectionMatrix();

    if (!animate) {
      camera.position.copy(position);
      controls.target.copy(center);
      flight = null;
      return;
    }
    flight = { start: performance.now(), from: camera.position.clone(), to: position, targetFrom: controls.target.clone(), targetTo: center };
  }

  const resize = () => {
    const width = host.clientWidth || 800;
    const height = host.clientHeight || 500;
    renderer.setSize(width, height);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
  };
  const observer = new ResizeObserver(resize);
  observer.observe(host);
  resize();

  const toCamera = new THREE.Vector3();
  const at = new THREE.Vector3();
  function walkFrame() {
    if (glide) {
      const t = Math.min(1, (performance.now() - glide.start) / glide.ms);
      camera.position.lerpVectors(glide.from, glide.to, t * t * (3 - 2 * t));
      if (t === 1) glide = null;
    }
    camera.rotation.set(look.pitch, look.yaw, 0, 'YXZ');
    for (const wall of walls) wall.scale.y = 1;
    renderer.render(scene, camera);
  }

  function glideTo(x, z) {
    const to = new THREE.Vector3(x, EYE, z);
    glide = { start: performance.now(), from: camera.position.clone(), to, ms: Math.min(1800, 300 + camera.position.distanceTo(to) * 320) };
  }

  /** Stand just inside a space, facing across it. */
  function standIn(room, jump) {
    const fit = innerRect(room);
    const to = new THREE.Vector3(fit.x + fit.w / 2, EYE, fit.y + fit.d - Math.min(0.5, fit.d * 0.15));
    look.yaw = 0;
    look.pitch = -0.12;
    if (jump) { camera.position.copy(to); glide = null; } else glideTo(to.x, to.z);
  }

  renderer.setAnimationLoop(() => {
    if (mode === 'walk') return walkFrame();
    if (flight) {
      const t = Math.min(1, (performance.now() - flight.start) / 900);
      const e = t * t * (3 - 2 * t);
      camera.position.lerpVectors(flight.from, flight.to, e);
      controls.target.lerpVectors(flight.targetFrom, flight.targetTo, e);
      if (t === 1) flight = null;
    }
    controls.update();
    // Dollhouse cut: a wall between the camera and its room drops low.
    for (const wall of walls) {
      wall.getWorldPosition(at);
      toCamera.subVectors(camera.position, at);
      const inTheWay = toCamera.dot(wall.userData.outward) > 0;
      const height = mode === 'top' ? 0.12 : focusId ? (inTheWay ? 0.08 : 1) : (inTheWay ? 0.25 : CUT_HEIGHT / WALL_HEIGHT);
      wall.scale.y += (height - wall.scale.y) * 0.18;
    }
    renderer.render(scene, camera);
    return undefined;
  });

  build();
  frame(false);

  // A click (not a drag) opens a space; while walking it moves you there.
  let down = null;
  let last = null;
  let picked = () => {};
  renderer.domElement.addEventListener('pointerdown', (e) => { down = [e.clientX, e.clientY]; last = down; flight = null; });
  renderer.domElement.addEventListener('pointermove', (e) => {
    if (mode !== 'walk' || !last || !e.buttons) return;
    look.yaw += (e.clientX - last[0]) * 0.004;
    look.pitch = Math.max(-1.2, Math.min(1.2, look.pitch + (e.clientY - last[1]) * 0.004));
    last = [e.clientX, e.clientY];
  });
  renderer.domElement.addEventListener('wheel', (e) => {
    if (mode !== 'walk') return;
    e.preventDefault();
    const step = e.deltaY < 0 ? 0.45 : -0.45;
    glideTo(camera.position.x - Math.sin(look.yaw) * step, camera.position.z - Math.cos(look.yaw) * step);
  }, { passive: false });
  renderer.domElement.addEventListener('pointerup', (e) => {
    last = null;
    if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 6) return;
    if (focusId && mode !== 'walk') return;
    const rect = renderer.domElement.getBoundingClientRect();
    const ray = new THREE.Raycaster();
    ray.setFromCamera(new THREE.Vector2(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1), camera);
    const hits = ray.intersectObject(model, true);
    const hit = hits.find((h) => h.object.userData.roomId);
    if (mode === 'walk') {
      const point = hit ? hit.point : hits[0]?.point;
      if (point) glideTo(point.x, point.z);
      if (hit) picked(hit.object.userData.roomId);
    } else if (hit) picked(hit.object.userData.roomId);
  });

  const roomById = (id) => rooms().find((r) => r.id === id);

  function setMode(next) {
    mode = next;
    controls.enabled = mode !== 'walk';
    // Straight down for the plan: drag turns it, a full 360 degrees.
    controls.maxPolarAngle = mode === 'top' ? 0.001 : Math.PI / 2 - 0.05;
    controls.minPolarAngle = 0;
    camera.fov = mode === 'walk' ? 70 : 45;
    camera.updateProjectionMatrix();
  }

  return {
    showFloor(index) {
      floorIndex = index;
      focusId = null;
      build();
      if (mode === 'walk') standIn(rooms()[0], true); else frame(true);
    },
    showRoom(id) {
      if (mode === 'walk') {
        const room = id && roomById(id);
        if (room) standIn(room, false);
        return;
      }
      focusId = id;
      build();
      frame(true);
    },
    setMode(next) {
      const from = focusId;
      setMode(next);
      focusId = null;
      build();
      if (mode === 'walk') standIn(roomById(from) || rooms()[0], true); else frame(false);
    },
    refresh() { build(); },
    setAutoRotate(on) { controls.autoRotate = on; },
    onPick(fn) { picked = fn; },
    /** Any subset of { exposure, contrast, saturation, brightness }; unset ones keep their current value. */
    setColorGrading(next = {}) {
      grading.exposure = clamp01(next.exposure, 0.2, 2.5, grading.exposure);
      grading.contrast = clamp01(next.contrast, 0.5, 1.5, grading.contrast);
      grading.saturation = clamp01(next.saturation, 0, 2, grading.saturation);
      grading.brightness = clamp01(next.brightness, 0.5, 1.5, grading.brightness);
      applyGrading();
    },
    getColorGrading() { return { ...grading }; },
    /** The current floor's model as a binary glTF (.glb) ArrayBuffer. */
    exportGLB() {
      return new Promise((resolve, reject) => {
        new GLTFExporter().parse(model, resolve, reject, { binary: true });
      });
    },
    /** An eye-level picture of one space, as the photo render's starting point. */
    async snapshotRoom(id) {
      const before = { mode, focusId };
      setMode('walk');
      focusId = null;
      build();
      const room = roomById(id);
      standIn(room, true);
      // Tile pictures load on their own time.
      await Promise.allSettled([...images.values()]);
      await new Promise((resolve) => setTimeout(resolve, 250));
      walkFrame();
      const small = document.createElement('canvas');
      small.width = 1280;
      small.height = 720;
      const source = renderer.domElement;
      const scale = Math.max(1280 / source.width, 720 / source.height);
      const ctx2d = small.getContext('2d');
      // The canvas's own pixels never carry the CSS grading; apply it here too,
      // so a saved photo matches what the studio sees on screen.
      ctx2d.filter = cssFilter();
      ctx2d.drawImage(source, (1280 - source.width * scale) / 2, (720 - source.height * scale) / 2, source.width * scale, source.height * scale);
      const data = small.toDataURL('image/jpeg', 0.88).split(',')[1];
      setMode(before.mode);
      focusId = before.focusId;
      build();
      frame(false);
      return data;
    },
    dispose() { renderer.setAnimationLoop(null); observer.disconnect(); renderer.dispose(); renderer.domElement.remove(); },
  };
}
