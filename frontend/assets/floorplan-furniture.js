/**
 * Furniture, fittings and materials of the floor plan's 3D.
 *
 * Each piece is made to the size it has on the drawing. Sizes inside a piece
 * are in feet, as the showroom fittings were designed; x runs along its
 * width, y up, and its front faces +z.
 */
import * as THREE from './vendor/three/three.module.min.js';
import { RoundedBoxGeometry } from './vendor/three/RoundedBoxGeometry.js';

const FOOT = 0.3048;

/** Repeatable random numbers: the same plan looks the same every time. */
export function dice(seed) {
  let n = seed;
  return () => {
    n = (n + 0x6d2b79f5) | 0;
    let t = Math.imul(n ^ (n >>> 15), 1 | n);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Smooth noise that repeats every `px` by `py` steps. */
function noiseField(width, height, px, py, octaves, random) {
  const out = new Float32Array(width * height);
  let weight = 0.5;
  for (let o = 0; o < octaves; o += 1, weight /= 2, px *= 2, py *= 2) {
    const grid = Float32Array.from({ length: px * py }, random);
    for (let y = 0; y < height; y += 1) {
      const gy = (y / height) * py;
      const j = Math.floor(gy);
      const fy = gy - j;
      const v = fy * fy * (3 - 2 * fy);
      for (let x = 0; x < width; x += 1) {
        const gx = (x / width) * px;
        const i = Math.floor(gx);
        const fx = gx - i;
        const u = fx * fx * (3 - 2 * fx);
        const at = (a, b) => grid[(b % py) * px + (a % px)];
        out[y * width + x] += weight * ((at(i, j) * (1 - u) + at(i + 1, j) * u) * (1 - v) + (at(i, j + 1) * (1 - u) + at(i + 1, j + 1) * u) * v);
      }
    }
  }
  return out;
}

const linear = ([r, g, b]) => new THREE.Color().setRGB(r, g, b, THREE.LinearSRGBColorSpace);

function canvasOf(width, height, paint) {
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const g = canvas.getContext('2d');
  const image = g.createImageData(width, height);
  paint(image.data);
  g.putImageData(image, 0, 0);
  return canvas;
}

/** A blue sky with clouds, for the backdrop and the daylight it gives. */
export function skyTexture() {
  const [width, height] = [1024, 512];
  const clouds = noiseField(width, height, 12, 10, 6, dice(11));
  const low = linear([0.55, 0.78, 0.95]);
  const high = linear([0.07, 0.27, 0.74]);
  const white = linear([1, 1, 1]);
  const colour = new THREE.Color();
  const canvas = canvasOf(width, height, (data) => {
    for (let y = 0; y < height; y += 1) {
      const up = Math.cos((y / height) * Math.PI);
      for (let x = 0; x < width; x += 1) {
        const at = y * width + x;
        colour.copy(low).lerp(high, Math.min(1, Math.max(0, up) / 0.45));
        const cover = Math.min(1, Math.max(0, (clouds[at] - 0.5) / 0.16)) * Math.min(1, Math.max(0, up) * 6);
        colour.lerp(white, cover * 0.9);
        if (up < 0) colour.setRGB(0.16, 0.3, 0.08, THREE.LinearSRGBColorSpace);
        const c = colour.clone().convertLinearToSRGB();
        data.set([c.r * 255, c.g * 255, c.b * 255, 255], at * 4);
      }
    }
  });
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.mapping = THREE.EquirectangularReflectionMapping;
  return texture;
}

export function createMaterials() {
  const mat = (colour, roughness = 0.6, metalness = 0, extra = {}) => new THREE.MeshStandardMaterial({ color: linear(colour), roughness, metalness, ...extra });
  const grain = noiseField(256, 512, 32, 4, 4, dice(5));
  /** Wood: the grain runs upright, and is laid in metres when pieces are merged. */
  const wood = (dark, light, roughness = 0.38) => {
    const [a, b] = [linear(dark), linear(light)];
    const colour = new THREE.Color();
    const canvas = canvasOf(256, 512, (data) => {
      for (let i = 0; i < grain.length; i += 1) {
        colour.copy(a).lerp(b, Math.min(1, Math.max(0, (grain[i] - 0.34) / 0.26))).convertLinearToSRGB();
        data.set([colour.r * 255, colour.g * 255, colour.b * 255, 255], i * 4);
      }
    });
    const map = new THREE.CanvasTexture(canvas);
    map.colorSpace = THREE.SRGBColorSpace;
    map.wrapS = map.wrapT = THREE.RepeatWrapping;
    map.anisotropy = 8;
    const material = new THREE.MeshStandardMaterial({ map, roughness });
    material.userData.grain = true;
    return material;
  };
  return {
    wall: mat([0.84, 0.8, 0.73], 0.9), floor: mat([0.74, 0.69, 0.6], 0.3),
    wood: wood([0.16, 0.075, 0.03], [0.33, 0.17, 0.07]), dark: wood([0.05, 0.025, 0.012], [0.12, 0.06, 0.03]), slat: wood([0.15, 0.055, 0.018], [0.3, 0.13, 0.045], 0.55),
    back: mat([0.015, 0.01, 0.006], 1),
    laminates: [
      [[0.28, 0.14, 0.05], [0.45, 0.25, 0.1]], [[0.55, 0.38, 0.2], [0.7, 0.52, 0.3]], [[0.07, 0.035, 0.02], [0.15, 0.08, 0.04]], [[0.62, 0.55, 0.45], [0.75, 0.68, 0.57]],
      [[0.22, 0.06, 0.035], [0.36, 0.12, 0.06]], [[0.22, 0.24, 0.26], [0.32, 0.35, 0.37]], [[0.75, 0.72, 0.65], [0.84, 0.81, 0.74]], [[0.06, 0.13, 0.08], [0.1, 0.2, 0.13]],
    ].map(([a, b]) => wood(a, b)),
    linen: mat([0.8, 0.76, 0.66], 1), teal: mat([0.02, 0.17, 0.15], 0.9), coral: mat([0.55, 0.17, 0.07], 0.9),
    white: mat([0.88, 0.87, 0.83], 0.12), brass: mat([0.5, 0.32, 0.1], 0.3, 1), metal: mat([0.25, 0.26, 0.28], 0.3, 1),
    mirror: mat([0.85, 0.87, 0.88], 0.06, 1), glass: mat([0.75, 0.88, 0.92], 0.02, 0, { transparent: true, opacity: 0.16, depthWrite: false }),
    leaf: mat([0.05, 0.17, 0.02], 0.8), glow: mat([1, 0.78, 0.48], 0.5, 0, { emissive: linear([1, 0.78, 0.48]), emissiveIntensity: 6 }),
    grass: mat([0.075, 0.19, 0.03], 1, 0, { envMapIntensity: 0.5 }), paving: mat([0.36, 0.35, 0.33], 0.85), paint: mat([0.3, 0.035, 0.025], 0.3, 0.5), rubber: mat([0.02, 0.02, 0.02], 0.9),
    column: mat([0.5, 0.47, 0.42], 0.6), tree: mat([1, 1, 1], 0.95, 0, { envMapIntensity: 0.6 }), lining: mat([0.84, 0.8, 0.73], 0.9, 0, { side: THREE.DoubleSide }),
    gold: mat([0.72, 0.46, 0.12], 0.28, 0.9), mat: mat([0.2, 0.09, 0.04], 1),
  };
}

/** Everything that can stand on a plan, by the name the reading gives it. */
export function createFurniture(M) {
  const random = dice(4);
  const LAM = M.laminates;

  const place = (group, mesh, x, y, z) => {
    mesh.position.set(x, y, z);
    mesh.castShadow = mesh.receiveShadow = true;
    group.add(mesh);
    return mesh;
  };
  /** A box by its middle; only soft things and big edges are worth rounding. */
  const box = (g, m, x, z, y, w, d, h, bevel = 0, tilt = 0) => {
    const size = [w, h, d].map((n) => Math.max(n, 0.01));
    const soft = Math.min(bevel, Math.min(...size) * 0.45);
    const mesh = place(g, new THREE.Mesh(soft > 0.05 ? new RoundedBoxGeometry(...size, 3, soft) : new THREE.BoxGeometry(...size), m), x, y, z);
    mesh.rotation.x = tilt;
    return mesh;
  };
  const cyl = (g, m, x, z, y, dia, h) => place(g, new THREE.Mesh(new THREE.CylinderGeometry(dia / 2, dia / 2, h, 24), m), x, y, z);
  const leaf = (g, h, x, z) => { const part = new THREE.Group(); part.position.set(x, 0, z); part.rotation.y = h; g.add(part); return part; };
  const each = (...values) => values.flatMap((a) => values.map((b) => [a, b]));

  const MAKE = {
    /** Panels that slide out of a cabinet: the cabinet on one half, a panel drawn out over the other. */
    slider_cassette(g, w, d) {
      const half = w / 2;
      for (const x of [-half + 0.07, -0.07]) for (const z of [-d / 2 + 0.07, d / 2 - 0.07]) box(g, M.metal, x, z, 4.15, 0.14, 0.14, 8.3);
      for (const y of [0.15, 8.3]) box(g, M.dark, -w / 4, 0, y, half, d, 0.18);
      const n = Math.max(5, Math.round(d * 2.6));
      const out = 1 + Math.floor(random() * (n - 2));
      for (let i = 0; i < n; i += 1) {
        const z = -d / 2 + 0.25 + (i * (d - 0.5)) / (n - 1);
        const x = -w / 4 + (i === out ? half * 0.8 : 0);
        box(g, LAM[(i * 3 + out) % 8], x, z, 4.2, half - 0.3, 0.12, 7.8);
        box(g, M.brass, x + half / 2 - 0.3, z, 4, 0.1, 0.2, 1.1);
      }
    },
    /** Tall panels hung like the pages of a book. */
    book_cassette(g, w, d) {
      box(g, M.dark, 0, -d / 2 + 0.15, 4.3, w, 0.3, 8.6);
      for (const y of [0.25, 8.6]) box(g, M.wood, 0, -d * 0.22, y, w, d * 0.55, 0.5);
      const n = Math.max(3, Math.round(w / 1.15));
      for (let i = 0; i < n; i += 1) {
        const page = leaf(g, i < n / 2 ? 0.2 : -0.2, -w / 2 + 0.6 + (i * (w - 1.2)) / (n - 1), -d / 2 + 0.35);
        box(page, LAM[i % 8], 0, d * 0.31, 4.4, 0.1, d * 0.62, 7.6);
        box(page, M.metal, 0, d * 0.63, 4.4, 0.14, 0.08, 7.7);
      }
    },
    low_cassette(g, w, d) {
      box(g, M.wood, 0, 0, 1.3, w, d, 2.6);
      box(g, M.white, 0, 0, 2.66, w + 0.08, d + 0.08, 0.12);
      const n = Math.max(2, Math.round(w / 1.3));
      for (let i = 0; i < n; i += 1) {
        const x = -w / 2 + ((i + 0.5) * w) / n;
        box(g, LAM[i % 8], x, 0, 2.95, w / n - 0.2, d * 0.7, 0.08, 0, 0.3);
        box(g, LAM[(i + 3) % 8], x, d / 2 + 0.03, 1.35, w / n - 0.2, 0.05, 1.9);
      }
    },
    sofa(g, w, d) {
      box(g, M.linen, 0, 0, 0.8, w, d, 1, 0.3);
      box(g, M.linen, 0, -d / 2 + 0.35, 1.6, w, 0.7, 1.7, 0.3);
      for (const s of [-1, 1]) {
        box(g, M.linen, s * (w / 2 - 0.3), 0, 1.1, 0.6, d, 1.5, 0.25);
        box(g, s < 0 ? M.teal : M.coral, s * w * 0.22, -d / 2 + 0.85, 1.9, Math.min(1.1, w * 0.25), 0.4, 1, 0.18);
      }
      for (const [s, t] of each(-1, 1)) cyl(g, M.dark, s * (w / 2 - 0.3), t * (d / 2 - 0.3), 0.15, 0.16, 0.3);
    },
    chair(g, w, d) {
      box(g, M.linen, 0, 0, 1.45, w, d, 0.45, 0.15);
      box(g, M.teal, 0, -d / 2 + 0.18, 2.4, w, 0.35, 1.9, 0.15);
      for (const [s, t] of each(-1, 1)) cyl(g, M.dark, s * (w / 2 - 0.18), t * (d / 2 - 0.18), 0.65, 0.13, 1.3);
    },
    table(g, w, d) {
      const big = Math.min(w, d) > 2.8;
      if (big) {
        // Large enough to sit round: a real table top on legs.
        box(g, M.wood, 0, 0, 2.45, w, d, 0.16, 0.06);
        for (const [s, t] of each(-1, 1)) box(g, M.dark, s * (w / 2 - 0.3), t * (d / 2 - 0.3), 1.2, 0.2, 0.2, 2.4);
        return;
      }
      cyl(g, M.wood, 0, 0, 1.6, 1, 0.15).scale.set(w, 1, d);
      cyl(g, M.brass, 0, 0, 0.8, 0.24, 1.55);
      cyl(g, M.brass, 0, 0, 0.05, Math.min(w, d) * 0.6, 0.08);
      cyl(g, M.teal, 0, 0, 1.95, 0.3, 0.5);
    },
    desk(g, w, d) {
      box(g, M.wood, 0, d / 2 - 0.1, 1.2, w, 0.2, 2.4);
      for (const s of [-1, 1]) box(g, M.wood, s * (w / 2 - 0.1), 0, 1.2, 0.2, d, 2.4);
      box(g, M.white, 0, 0, 2.5, w + 0.2, d + 0.1, 0.18);
      box(g, M.dark, w * 0.15, 0, 3.2, Math.min(1.6, w * 0.5), 0.08, 1);
    },
    counter(g, w, d) {
      box(g, M.wood, 0, 0, 1.2, w, d, 2.4);
      box(g, M.white, 0, 0, 2.47, w, d + 0.1, 0.14);
    },
    shelf(g, w, d) {
      const h = 7.5;
      for (const x of [-w / 2, 0, w / 2]) box(g, M.dark, x, 0, h / 2, 0.15, d, h);
      for (let y = 1; y < h; y += 1.6) {
        box(g, M.wood, 0, 0, y, w, d, 0.12);
        for (let x = -w / 2 + 0.8; x < w / 2 - 0.5; x += 1.2) {
          const t = 0.3 + random() * 0.7;
          box(g, LAM[Math.floor(random() * 8)], x, 0, y + t / 2 + 0.06, 0.7, d * 0.6, t);
        }
      }
    },
    plant(g, w) {
      const size = Math.min(w, 2.4);
      cyl(g, M.coral, 0, 0, 0.7, size * 0.6, 1.4);
      for (let i = 0; i < 30; i += 1) {
        const frond = place(g, new THREE.Mesh(new THREE.IcosahedronGeometry(0.5, 1), M.leaf), (random() - 0.5) * size * 0.6, 1.8 + random() * 2.4, (random() - 0.5) * size * 0.6);
        frond.scale.set(size * 0.8, size * 0.16, size * 0.4);
        frond.rotation.set(random() - 0.5, random() * 6, random() - 0.5);
      }
    },
    basin(g, w, d) {
      box(g, M.wood, 0, 0, 1.1, w, d, 2.2);
      box(g, M.white, 0, 0, 2.28, w, d, 0.15);
      cyl(g, M.white, 0, 0, 2.55, Math.min(1.1, w * 0.8, d * 0.8), 0.4);
      cyl(g, M.brass, 0, -d / 2 + 0.2, 2.75, 0.1, 0.8);
      box(g, M.mirror, 0, -d / 2 + 0.05, 4.8, w * 0.8, 0.08, 2.6);
    },
    wc(g, w, d) {
      box(g, M.white, 0, -d / 2 + 0.3, 1.9, w * 0.9, 0.55, 1.6, 0.15);
      cyl(g, M.white, 0, 0.15, 0.65, w * 0.8, 1.3).scale.z = Math.max(0.8, Math.min(1.5, (d * 0.7) / (w * 0.8)));
    },
    bed(g, w, d) {
      box(g, M.wood, 0, 0, 0.6, w, d, 1.2);
      box(g, M.linen, 0, 0.1, 1.55, w - 0.2, d - 0.4, 0.7, 0.25);
      box(g, M.wood, 0, -d / 2 + 0.15, 2.2, w, 0.3, 3.4);
      for (const s of [-1, 1]) box(g, M.white, s * w * 0.23, -d / 2 + 1, 2.1, w * 0.38, 1.1, 0.45, 0.2);
      box(g, M.teal, 0, d * 0.28, 1.93, w - 0.1, d * 0.22, 0.06);
    },
    wardrobe(g, w, d) {
      box(g, M.wood, 0, 0, 3.8, w, d, 7.6);
      const n = Math.max(2, Math.round(w / 2));
      for (let i = 0; i < n; i += 1) {
        const x = -w / 2 + ((i + 0.5) * w) / n;
        box(g, M.dark, x + w / n / 2, d / 2, 3.8, 0.04, 0.03, 7.4);
        box(g, M.brass, x + 0.2, d / 2 + 0.04, 3.8, 0.08, 0.08, 1.4);
      }
    },
    kitchen(g, w, d) {
      MAKE.counter(g, w, d);
      box(g, M.wood, 0, -d / 2 + 0.6, 6, w, 1.2, 2.4);
      cyl(g, M.metal, -w / 4, 0, 2.58, Math.min(1.4, d * 0.6), 0.08);
      box(g, M.metal, w / 4, 0, 2.55, Math.min(2, w * 0.3), d * 0.55, 0.04);
    },
    lift(g, w, d) {
      box(g, M.metal, 0, 0, 4, w, d, 8);
      box(g, M.dark, 0, d / 2 + 0.02, 3.7, 0.06, 0.04, 7.4);
    },
    car(g, w, d) {
      // Longer side first, whichever way it is parked.
      const along = d >= w;
      const [wide, long] = along ? [w, d] : [d, w];
      const body = new THREE.Group();
      if (!along) body.rotation.y = Math.PI / 2;
      g.add(body);
      box(body, M.paint, 0, 0, 1.7, wide, long, 1.5, 0.4);
      box(body, M.metal, 0, -long * 0.04, 3, wide * 0.86, long * 0.5, 1.4, 0.5);
      box(body, M.paint, 0, -long * 0.04, 3.75, wide * 0.78, long * 0.36, 0.14, 0.06);
      for (const s of [-1, 1]) box(body, M.white, s * wide * 0.33, long / 2 - 0.02, 1.9, wide * 0.18, 0.08, 0.3);
      for (const [s, t] of each(-1, 1)) {
        const wheel = cyl(body, M.rubber, s * (wide / 2 - 0.25), t * long * 0.31, 1, 2.1, 0.6);
        wheel.rotation.z = Math.PI / 2;
      }
    },
  };

  const TURN = { S: 0, E: Math.PI / 2, N: Math.PI, W: -Math.PI / 2 };
  return {
    types: Object.keys(MAKE),
    /** One piece filling the rectangle `w` by `d` metres on the plan, its front facing N, E, S or W. */
    make(type, w, d, front = 'S') {
      const piece = new THREE.Group();
      const sideways = front === 'E' || front === 'W';
      const [across, deep] = sideways ? [d, w] : [w, d];
      (MAKE[type] || MAKE.counter)(piece, Math.max(0.3, across / FOOT), Math.max(0.3, deep / FOOT));
      piece.scale.setScalar(FOOT);
      piece.rotation.y = TURN[front] ?? 0;
      return piece;
    },
  };
}

/** Many still pieces as one mesh per material, so a full showroom stays light to draw. */
export function merged(root) {
  root.updateMatrixWorld(true);
  const inverse = root.matrixWorld.clone().invert();
  const byMaterial = new Map();
  root.traverse((o) => {
    if (!o.isMesh) return;
    if (!byMaterial.has(o.material)) byMaterial.set(o.material, []);
    byMaterial.get(o.material).push(o);
  });
  const out = new THREE.Group();
  const matrix = new THREE.Matrix4();
  const turn = new THREE.Matrix3();
  const v = new THREE.Vector3();
  const n = new THREE.Vector3();
  for (const [material, meshes] of byMaterial) {
    const count = meshes.reduce((sum, m) => sum + (m.geometry.index ? m.geometry.index.count : m.geometry.attributes.position.count), 0);
    const position = new Float32Array(count * 3);
    const normal = new Float32Array(count * 3);
    const uv = new Float32Array(count * 2);
    let at = 0;
    for (const mesh of meshes) {
      const { position: p, normal: q, uv: t } = mesh.geometry.attributes;
      const index = mesh.geometry.index;
      matrix.multiplyMatrices(inverse, mesh.matrixWorld);
      turn.getNormalMatrix(matrix);
      const size = index ? index.count : p.count;
      for (let k = 0; k < size; k += 1, at += 1) {
        const i = index ? index.getX(k) : k;
        v.fromBufferAttribute(p, i).applyMatrix4(matrix).toArray(position, at * 3);
        n.fromBufferAttribute(q, i).applyMatrix3(turn).normalize().toArray(normal, at * 3);
        if (material.userData.grain) {
          // Grain in metres, upright on anything standing.
          const [ax, ay, az] = [Math.abs(n.x), Math.abs(n.y), Math.abs(n.z)];
          uv[at * 2] = (ay > ax && ay > az ? v.x : ax > az ? v.z : v.x) / 0.6;
          uv[at * 2 + 1] = (ay > ax && ay > az ? v.z : v.y) / 2.2;
        } else if (t) { uv[at * 2] = t.getX(i); uv[at * 2 + 1] = t.getY(i); }
      }
      mesh.geometry.dispose();
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(position, 3));
    geometry.setAttribute('normal', new THREE.BufferAttribute(normal, 3));
    geometry.setAttribute('uv', new THREE.BufferAttribute(uv, 2));
    const mesh = new THREE.Mesh(geometry, material);
    mesh.castShadow = !material.transparent;
    mesh.receiveShadow = true;
    out.add(mesh);
  }
  return out;
}
