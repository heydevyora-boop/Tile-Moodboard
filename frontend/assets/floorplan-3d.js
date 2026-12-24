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

const WALL_HEIGHT = 2.8;
const CUT_HEIGHT = 1.1;
const THICK = 0.08;
const OUTDOOR = new Set(['balcony', 'parking']);
const OPEN_PLAN = new Set(['vanity']);

const flat = (color, extra) => new THREE.MeshStandardMaterial({ color, roughness: 0.8, ...extra });
const M = {
  wall: flat('#efe9df'), cap: flat('#b9ad9a'), wood: flat('#8a6440'), dark: flat('#3b332c'),
  fabric: flat('#c9bba6'), white: flat('#f6f4ef', { roughness: 0.35 }), metal: flat('#9aa0a6', { metalness: 0.6, roughness: 0.35 }),
  glass: flat('#a9d3e6', { transparent: true, opacity: 0.35 }), green: flat('#5d7f4c'), accent: flat('#8a6a3b'),
};

/** "600x1200", "600 X 1200 mm" -> metres. */
function tileSize(tile) {
  const m = String((tile && tile.size) || '').match(/(\d{2,4})\s*[x×*]\s*(\d{2,4})/i);
  return m ? [Number(m[1]) / 1000, Number(m[2]) / 1000] : [0.6, 0.6];
}

export function createViewer(host, { layout, tiles, textureUrl }) {
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  host.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color('#ece5d9');
  const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 1000);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.maxPolarAngle = Math.PI / 2 - 0.05;
  controls.autoRotateSpeed = 1.2;

  scene.add(new THREE.HemisphereLight('#ffffff', '#b8ab96', 1.9));
  const sun = new THREE.DirectionalLight('#fff3dc', 1.4);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  scene.add(sun, sun.target);

  const materials = new Map();
  const loader = new THREE.TextureLoader();

  /** One material per tile; UVs are in metres, so repeat = 1 / tile size. */
  function tileMaterial(id, fallback) {
    if (!id || !tiles[id]) return fallback;
    if (materials.has(id)) return materials.get(id);
    const material = flat('#d9d0c1', { roughness: 0.45, side: THREE.DoubleSide });
    materials.set(id, material);
    loader.load(textureUrl(id), (loaded) => {
      const img = loaded.image;
      const canvas = document.createElement('canvas');
      const scale = Math.min(1, 1024 / Math.max(img.width, img.height));
      canvas.width = Math.max(2, Math.round(img.width * scale));
      canvas.height = Math.max(2, Math.round(img.height * scale));
      const g = canvas.getContext('2d');
      g.drawImage(img, 0, 0, canvas.width, canvas.height);
      g.strokeStyle = 'rgba(90,80,68,.55)';
      g.lineWidth = Math.max(1.5, canvas.width / 300);
      g.strokeRect(0, 0, canvas.width, canvas.height);
      const texture = new THREE.CanvasTexture(canvas);
      texture.colorSpace = THREE.SRGBColorSpace;
      texture.wrapS = texture.wrapT = THREE.RepeatWrapping;
      texture.anisotropy = renderer.capabilities.getMaxAnisotropy();
      let [w, h] = tileSize(tiles[id]);
      // The catalog writes a size either way round; the picture decides.
      if ((img.width > img.height) !== (w > h) && img.width !== img.height) [w, h] = [h, w];
      texture.repeat.set(1 / w, 1 / h);
      material.map = texture;
      material.color.set('#ffffff');
      material.needsUpdate = true;
      loaded.dispose();
    });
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
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), material);
    mesh.position.set(x, y + h / 2, z);
    mesh.castShadow = mesh.receiveShadow = true;
    group.add(mesh);
    return mesh;
  }

  /** One side of a room, with its doors and windows cut out of it. */
  function buildWall(room, side, material) {
    const horizontal = side === 'north' || side === 'south';
    const length = horizontal ? room.w : room.d;
    const wall = new THREE.Group();
    const holes = [
      ...room.doors.filter((o) => o.wall === side).map((o) => ({ ...o, y0: 0, y1: 2.1 })),
      ...room.windows.filter((o) => o.wall === side).map((o) => ({ ...o, y0: 0.9, y1: 2.1, glass: true })),
    ].map((o) => {
      const width = Math.min(o.width, length * 0.9);
      const from = Math.max(0, Math.min(length - width, o.at * length - width / 2));
      return { ...o, from, to: from + width };
    }).sort((a, b) => a.from - b.from);

    // `a` runs along the wall from its west (or north) end.
    const piece = (a0, a1, y0, y1) => {
      if (a1 - a0 < 0.01 || y1 - y0 < 0.01) return;
      const w = a1 - a0;
      const h = y1 - y0;
      const mid = (a0 + a1) / 2 - length / 2;
      box(wall, w, h, THICK, M.wall, mid, y0, -THICK / 2);
      const face = surface(w, h, material, a0, y0);
      face.position.set(mid, y0 + h / 2, 0.002);
      wall.add(face);
      if (y1 === WALL_HEIGHT) box(wall, w, 0.03, THICK + 0.01, M.cap, mid, WALL_HEIGHT, -THICK / 2);
    };

    let cursor = 0;
    for (const hole of holes) {
      if (hole.from < cursor) continue;
      piece(cursor, hole.from, 0, WALL_HEIGHT);
      piece(hole.from, hole.to, 0, hole.y0);
      piece(hole.from, hole.to, hole.y1, WALL_HEIGHT);
      if (hole.glass) box(wall, hole.to - hole.from, hole.y1 - hole.y0, 0.02, M.glass, (hole.from + hole.to) / 2 - length / 2, hole.y0, -THICK / 2);
      cursor = hole.to;
    }
    piece(cursor, length, 0, WALL_HEIGHT);

    // Local +z faces into the room.
    const place = {
      north: [0, -room.d / 2, 0, 0, -1],
      south: [0, room.d / 2, Math.PI, 0, 1],
      west: [-room.w / 2, 0, Math.PI / 2, -1, 0],
      east: [room.w / 2, 0, -Math.PI / 2, 1, 0],
    }[side];
    wall.position.set(place[0], 0, place[1]);
    wall.rotation.y = place[2];
    wall.userData.outward = new THREE.Vector3(place[3], 0, place[4]);
    return wall;
  }

  function furnish(group, room) {
    const { w, d, type } = room;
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

    if (type === 'bedroom') {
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

  let floorIndex = 0;
  let focusId = null;
  let model = null;
  let walls = [];
  let flight = null;

  const rooms = () => (layout.floors[floorIndex] || layout.floors[0]).rooms;

  function build() {
    if (model) {
      scene.remove(model);
      model.traverse((o) => { if (o.geometry) o.geometry.dispose(); });
    }
    model = new THREE.Group();
    walls = [];
    for (const room of rooms()) {
      if (focusId && room.id !== focusId) continue;
      const group = new THREE.Group();
      group.position.set(room.x + room.w / 2, 0, room.y + room.d / 2);
      group.userData.roomId = room.id;

      const floor = surface(room.w, room.d, tileMaterial(room.floorTileId, flat('#d9d0c1', { side: THREE.DoubleSide })), room.x, room.y);
      floor.rotation.x = -Math.PI / 2;
      // Overlapping spaces (a vanity inside a passage) must not flicker.
      floor.position.y = OPEN_PLAN.has(room.type) ? 0.006 : 0.001;
      floor.userData.roomId = room.id;
      group.add(floor);
      box(group, room.w, 0.12, room.d, M.cap, 0, -0.125, 0);

      if (OUTDOOR.has(room.type)) {
        for (const [bw, bd, x, z] of [[room.w, 0.06, 0, -room.d / 2], [room.w, 0.06, 0, room.d / 2], [0.06, room.d, -room.w / 2, 0], [0.06, room.d, room.w / 2, 0]]) {
          box(group, bw, 0.05, bd, M.metal, x, 0.95, z);
        }
        for (const sx of [-1, 1]) for (const sz of [-1, 1]) box(group, 0.07, 1, 0.07, M.metal, sx * room.w / 2, 0, sz * room.d / 2);
      } else if (!OPEN_PLAN.has(room.type) || focusId) {
        const material = tileMaterial(room.wallTileId, M.wall);
        for (const side of ['north', 'south', 'east', 'west']) {
          const wall = buildWall(room, side, material);
          walls.push(wall);
          group.add(wall);
        }
      }
      furnish(group, room);
      model.add(group);
    }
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
    const position = center.clone().add(new THREE.Vector3(fitting * 0.25, fitting * (focusId ? 0.75 : 0.95), fitting * 0.8));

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
  renderer.setAnimationLoop(() => {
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
      const height = focusId ? (inTheWay ? 0.08 : 1) : (inTheWay ? 0.25 : CUT_HEIGHT / WALL_HEIGHT);
      wall.scale.y += (height - wall.scale.y) * 0.18;
    }
    renderer.render(scene, camera);
  });

  build();
  frame(false);

  // A click (not a drag) on a floor in the whole view opens that space.
  let down = null;
  let picked = () => {};
  renderer.domElement.addEventListener('pointerdown', (e) => { down = [e.clientX, e.clientY]; flight = null; });
  renderer.domElement.addEventListener('pointerup', (e) => {
    if (!down || focusId || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 6) return;
    const rect = renderer.domElement.getBoundingClientRect();
    const ray = new THREE.Raycaster();
    ray.setFromCamera(new THREE.Vector2(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1), camera);
    const hit = ray.intersectObject(model, true).find((h) => h.object.userData.roomId);
    if (hit) picked(hit.object.userData.roomId);
  });

  return {
    showFloor(index) { floorIndex = index; focusId = null; build(); frame(true); },
    showRoom(id) { focusId = id; build(); frame(true); },
    refresh() { build(); },
    setAutoRotate(on) { controls.autoRotate = on; },
    onPick(fn) { picked = fn; },
  };
}
