/**
 * The 3D of a floor plan.
 *
 * Built in the browser from the layout: one connected set of walls with real
 * doors and windows in it, the chosen tiles at their real size, the furniture
 * the drawing shows, and the building standing outdoors in daylight. It is
 * seen as a model from above, one space at a time, or walked through under
 * its ceiling.
 */
import * as THREE from './vendor/three/three.module.min.js';
import { OrbitControls } from './vendor/three/OrbitControls.js';
import { RoundedBoxGeometry } from './vendor/three/RoundedBoxGeometry.js';
import { Reflector } from './vendor/three/Reflector.js';
import { GLTFExporter } from './vendor/three/exporters/GLTFExporter.js';
import { EffectComposer } from './vendor/three/postprocessing/EffectComposer.js';
import { RenderPass } from './vendor/three/postprocessing/RenderPass.js';
import { FullScreenQuad } from './vendor/three/postprocessing/Pass.js';
import { GTAOPass } from './vendor/three/postprocessing/GTAOPass.js';
import { OutputPass } from './vendor/three/postprocessing/OutputPass.js';
import {
  REACH, along, arrowsOf, cornersOf, fill, floorGrid, holesOn, innerRect, inside, openingsOf, outline, rectsOf, side as sideBetween,
  sidesOf, spanOn, straightPath, walkRoute, wallNetwork,
} from './floorplan-geometry.js';
import { timing } from './floorplan-loading.js';
import { createFurniture, createMaterials, dice, merged, skyTexture } from './floorplan-furniture.js';

const OUTDOOR = new Set(['balcony', 'parking', 'garden']);
const NO_WALLS = new Set(['furniture', 'sitting', 'lobby']);
const OPEN_PLAN = new Set(['vanity']);
const NO_VISIT = new Set(['staircase', 'lift', 'furniture', 'balcony', 'parking', 'garden', 'utility', 'washing']);
const EYE = 1.6;
const RISER = 0.17;
const DOOR_HEIGHT = 2.1;
const SUN_FROM = new THREE.Vector3(-0.609, 0.574, 0.548);
const COLUMN_SHAPES = ['square', 'rect', 'circular'];
/** Metres a second on the guided walk. */
const PACE = 1.8;
/** A 32 mm lens from above and an 18 mm one indoors, as the kit films it. */
const ABOVE_FOV = 35;
const WALK_FOV = 59;

// The film look the walkthrough kit renders with: AgX, medium high contrast, turned about mid grey.
THREE.ShaderChunk.tonemapping_pars_fragment = THREE.ShaderChunk.tonemapping_pars_fragment.replace(
  'color = agxDefaultContrastApprox( color );',
  `color = agxDefaultContrastApprox( clamp( ( color - 0.606 ) * 1.2 + 0.606, 0.0, 1.0 ) );
	color = max( vec3( 0.0 ), mix( vec3( dot( color, vec3( 0.2126, 0.7152, 0.0722 ) ) ), color, 1.28 ) );`,
);
/** How far the eye opens outdoors and under the ceiling. */
const DAY = 1.05;
const LAMPS = 1.2;

const flat = (color, extra) => new THREE.MeshStandardMaterial({ color, roughness: 0.8, ...extra });
let shared = null;
/** Materials and furniture are the same for every plan, and made once. */
const kit = () => {
  if (!shared) { const M = createMaterials(); shared = { M, furniture: createFurniture(M), sky: skyTexture() }; }
  return shared;
};

/** "600x1200", "600 X 1200 mm" -> metres. */
function tileSize(tile) {
  const m = String((tile && tile.size) || '').match(/(\d{2,4})\s*[x×*]\s*(\d{2,4})/i);
  return m ? [Number(m[1]) / 1000, Number(m[2]) / 1000] : [0.6, 0.6];
}

/** A polished floor: clear at a glancing look, faint straight down, and never as sharp as a mirror. */
const POLISHED = {
  name: 'PolishedFloor',
  uniforms: { color: { value: null }, tDiffuse: { value: null }, textureMatrix: { value: null } },
  vertexShader: `
    uniform mat4 textureMatrix;
    varying vec4 vUv;
    varying vec3 vWorld;
    void main() {
      vUv = textureMatrix * vec4(position, 1.0);
      vWorld = (modelMatrix * vec4(position, 1.0)).xyz;
      gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
    }`,
  fragmentShader: `
    uniform vec3 color;
    uniform sampler2D tDiffuse;
    varying vec4 vUv;
    varying vec3 vWorld;
    void main() {
      vec2 at = vUv.xy / vUv.w;
      vec3 sum = vec3(0.0);
      for (int i = -2; i <= 2; i++) for (int j = -2; j <= 2; j++) sum += min(texture2D(tDiffuse, at + vec2(float(i), float(j)) * 0.0022).rgb, vec3(4.0));
      float glancing = 1.0 - clamp(normalize(cameraPosition - vWorld).y, 0.0, 1.0);
      gl_FragColor = vec4(sum / 25.0 * color, 0.05 + 0.5 * pow(glancing, 4.0));
      #include <tonemapping_fragment>
      #include <colorspace_fragment>
    }`,
};

/**
 * Sunlight hanging in the air of a room. A shaft is a slanted box in its own
 * measure: across and up the window from -1 to 1, then metres along the sun.
 * What the eye looks through of it is added up, thinner to the edges and the floor.
 */
const SHAFT = new THREE.ShaderMaterial({
  uniforms: { measure: { value: new THREE.Matrix4() }, reach: { value: 1 }, whole: { value: 1 } },
  // The shading pass draws everything again by `position`; that is left at zero, so there it is not.
  vertexShader: 'attribute vec3 place; varying vec3 at; void main() { at = place; gl_Position = projectionMatrix * modelViewMatrix * vec4(place, 1.0); }',
  fragmentShader: `
    uniform mat4 measure; uniform float reach; uniform float whole; varying vec3 at;
    void main() {
      vec3 to = (measure * vec4(at, 1.0)).xyz;
      vec3 eye = (measure * vec4(cameraPosition, 1.0)).xyz;
      vec3 way = to - eye;
      way += vec3(equal(way, vec3(0.0))) * 1e-5;
      vec3 a = (vec3(-1.0, -1.0, 0.0) - eye) / way;
      vec3 b = (vec3(1.0, 1.0, reach) - eye) / way;
      vec3 near = min(a, b);
      float from = clamp(max(near.x, max(near.y, near.z)), 0.0, 1.0);
      float light = 0.0;
      for (int i = 0; i < 16; i++) {
        vec3 p = eye + way * mix(from, 1.0, (float(i) + 0.5) / 16.0);
        vec2 edge = 1.0 - smoothstep(vec2(0.35), vec2(1.0), abs(p.xy));
        light += edge.x * edge.y * clamp(1.0 - p.z / whole, 0.0, 1.0);
      }
      light *= distance(cameraPosition, at) * (1.0 - from) / 16.0;
      gl_FragColor = vec4(vec3(1.0, 0.86, 0.64) * 0.45 * (1.0 - exp(-light * 1.2)), 1.0);
    }`,
  blending: THREE.AdditiveBlending, transparent: true, depthWrite: false, side: THREE.BackSide,
});

export function createViewer(host, { layout, tiles, textureUrl, onMissing = () => {} }) {
  const { M, furniture, sky } = kit();
  // The drawing buffer is kept so a view can be saved for the photo render.
  const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
  renderer.toneMapping = THREE.AgXToneMapping;
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  // Nothing here moves by itself, so shadows are drawn again only after a change.
  renderer.shadowMap.autoUpdate = false;
  host.appendChild(renderer.domElement);

  // Colour grading: exposure is the renderer's own tone-mapping control;
  // contrast/saturation/brightness are a CSS filter on the canvas.
  const clamp01 = (n, lo, hi, fallback) => { const v = Number(n); return Number.isFinite(v) ? Math.min(hi, Math.max(lo, v)) : fallback; };
  const grading = { exposure: 1, contrast: 1, saturation: 1, brightness: 1 };
  let eye = DAY;
  function cssFilter() { return `contrast(${grading.contrast}) saturate(${grading.saturation}) brightness(${grading.brightness})`; }
  function applyGrading() {
    stale = true;
    renderer.toneMappingExposure = grading.exposure * eye;
    renderer.domElement.style.filter = cssFilter();
  }

  const scene = new THREE.Scene();
  scene.background = sky;
  const pmrem = new THREE.PMREMGenerator(renderer);
  const tone = (r, g, b, side = THREE.BackSide) => new THREE.MeshBasicMaterial({ color: new THREE.Color().setRGB(r, g, b, THREE.LinearSRGBColorSpace), side });
  /** Open-air light, near white: the blue of the sky itself would tint every wall in shade. */
  const daylight = (() => {
    const around = new THREE.Scene();
    around.add(new THREE.Mesh(new THREE.SphereGeometry(10, 24, 12, 0, Math.PI * 2, 0, Math.PI / 2), tone(0.66, 0.76, 0.95)));
    around.add(new THREE.Mesh(new THREE.SphereGeometry(10, 24, 12, 0, Math.PI * 2, Math.PI / 2, Math.PI / 2), tone(0.3, 0.32, 0.25)));
    return pmrem.fromScene(around, 0.03).texture;
  })();
  /** What light bounces around indoors: pale walls and floor under a timber ceiling. */
  const lamplight = (() => {
    const around = new THREE.Scene();
    const walls = tone(0.48, 0.45, 0.41);
    around.add(new THREE.Mesh(new THREE.BoxGeometry(12, 4, 12), [walls, walls, tone(0.2, 0.11, 0.06), tone(0.44, 0.41, 0.37), walls, walls]));
    for (let i = 0; i < 9; i += 1) {
      const lamp = new THREE.Mesh(new THREE.CircleGeometry(0.35, 16), new THREE.MeshBasicMaterial({ color: new THREE.Color(14, 11, 8) }));
      lamp.position.set((i % 3 - 1) * 3.4, 1.95, (Math.floor(i / 3) - 1) * 3.4);
      lamp.rotation.x = Math.PI / 2;
      around.add(lamp);
    }
    return pmrem.fromScene(around, 0.03).texture;
  })();
  const ground = new THREE.Mesh(new THREE.BufferGeometry(), M.grass);
  ground.rotation.x = -Math.PI / 2;
  ground.position.y = -0.14;
  ground.receiveShadow = true;
  const trees = new THREE.Group();
  scene.add(ground, trees);
  const camera = new THREE.PerspectiveCamera(ABOVE_FOV, 1, 0.1, 600);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.autoRotateSpeed = 1.2;
  controls.minDistance = 1.5;

  const skylight = new THREE.HemisphereLight('#eef4ff', '#b8a98c', 0.25);
  const sun = new THREE.DirectionalLight(new THREE.Color().setRGB(1, 0.94, 0.83, THREE.LinearSRGBColorSpace), 5);
  sun.castShadow = true;
  sun.shadow.mapSize.set(4096, 4096);
  sun.shadow.bias = -0.0003;
  sun.shadow.normalBias = 0.02;
  sun.shadow.radius = 4;
  scene.add(skylight, sun, sun.target);

  // Soft shade where things meet, which is what makes them stand on the floor.
  const composer = new EffectComposer(renderer, new THREE.WebGLRenderTarget(1, 1, { type: THREE.HalfFloatType, samples: 4 }));
  const shade = new GTAOPass(scene, camera, 1, 1);
  shade.updateGtaoMaterial({ radius: 0.4, distanceExponent: 1.2, thickness: 0.5, scale: 1, samples: 16, screenSpaceRadius: false });
  shade.updatePdMaterial({ lumaPhi: 10, depthPhi: 2, normalPhi: 3, radius: 8, radiusExponent: 1, rings: 2, samples: 16 });
  composer.addPass(new RenderPass(scene, camera));
  composer.addPass(shade);
  composer.addPass(new OutputPass());
  let fine = true;
  /** Something other than the camera changed, so the picture has to be drawn again. */
  let stale = true;
  const seen = new THREE.Matrix4();
  const pace = { last: 0, time: 0, count: 0 };
  /** A still picture is left alone: it costs a phone's battery nothing. */
  function changed() {
    camera.updateMatrixWorld();
    const moved = !seen.equals(camera.matrixWorld);
    if (!moved && !stale) { pace.last = 0; return false; }
    seen.copy(camera.matrixWorld);
    stale = false;
    return true;
  }
  /** A machine that cannot keep up gets the plain picture, then a coarser one. */
  function keepUp() {
    const now = performance.now();
    if (pace.last && !document.hidden) { pace.time += now - pace.last; pace.count += 1; }
    pace.last = now;
    if (pace.count < 30 && (pace.time < 1200 || pace.count < 3)) return;
    const average = pace.time / pace.count;
    pace.time = pace.count = 0;
    if (average < 45) return;
    const ratio = renderer.getPixelRatio();
    if (fine) { fine = false; if (polished) polished.visible = false; stale = true; } else if (ratio > 0.6) { renderer.setPixelRatio(ratio > 1 ? 1 : 0.6); resize(); }
  }
  function redrawShadows() { renderer.shadowMap.needsUpdate = true; stale = true; }

  // Once the camera rests, the same view is drawn again and again with the sun and
  // the lamps each time a little beside themselves, and all of it averaged: shadows
  // grow soft with distance and edges smooth, as in a rendered picture.
  const SOFT = 32;
  const sum = new THREE.WebGLRenderTarget(1, 1, { type: THREE.HalfFloatType, depthBuffer: false });
  const paint = (extra) => new FullScreenQuad(new THREE.ShaderMaterial({
    uniforms: { picture: { value: null }, part: { value: 1 } },
    vertexShader: 'varying vec2 at; void main() { at = uv; gl_Position = vec4( position.xy, 0.0, 1.0 ); }',
    fragmentShader: 'uniform sampler2D picture; uniform float part; varying vec2 at; void main() { gl_FragColor = vec4( texture2D( picture, at ).rgb, part ); }',
    depthTest: false, depthWrite: false, ...extra,
  }));
  const adding = paint({ transparent: true });
  const showing = paint({});
  let soft = SOFT;
  let softAt = 0;
  /** Evenly spread numbers, 0..1, however many are taken. */
  const spread = (i, base) => { let [f, n] = [1, 0]; for (let k = i + 1; k > 0; k = Math.floor(k / base)) { f /= base; n += f * (k % base); } return n; };
  function soften() {
    const now = performance.now();
    // A machine this slow keeps the picture it has.
    if (soft && now - softAt > 250) { soft = SOFT; return; }
    softAt = now;
    const { width, height } = renderer.domElement;
    if (sum.width !== width || sum.height !== height) sum.setSize(width, height);
    const around = Math.PI * 2 * spread(soft, 3);
    const out = Math.sqrt(spread(soft, 2));
    const [dx, dy] = [Math.cos(around) * out, Math.sin(around) * out];
    const lights = [sun, ...(indoors.visible ? lamps : [])].map((light) => [light, light.position.clone()]);
    const wide = sun.position.distanceTo(sun.target.position) * 0.03;
    sun.position.add(new THREE.Vector3(dx * 0.67, 0, dx * 0.74).multiplyScalar(wide)).setY(sun.position.y + dy * wide);
    for (const [lamp] of lights.slice(1)) lamp.position.add(new THREE.Vector3(dx * 0.16, 0, dy * 0.16));
    renderer.shadowMap.needsUpdate = true;
    camera.setViewOffset(width, height, spread(soft, 5) - 0.5, spread(soft, 7) - 0.5, width, height);
    composer.renderToScreen = false;
    composer.render();
    composer.renderToScreen = true;
    camera.clearViewOffset();
    for (const [light, place] of lights) light.position.copy(place);
    adding.material.uniforms.picture.value = composer.readBuffer.texture;
    adding.material.uniforms.part.value = 1 / (soft + 1);
    renderer.autoClear = false;
    renderer.setRenderTarget(sum);
    adding.render(renderer);
    renderer.setRenderTarget(null);
    showing.material.uniforms.picture.value = sum.texture;
    showing.render(renderer);
    renderer.autoClear = true;
    soft += 1;
  }
  /** On the guided walk each frame keeps a trace of the one before, as film does; nothing else is ever blurred. */
  const TRACE = 26;
  let blurAt = 0;
  function blurred() {
    const now = performance.now();
    const { width, height } = renderer.domElement;
    const fresh = sum.width !== width || sum.height !== height || now - blurAt > 250;
    if (fresh) sum.setSize(width, height);
    composer.renderToScreen = false;
    composer.render();
    composer.renderToScreen = true;
    adding.material.uniforms.picture.value = composer.readBuffer.texture;
    adding.material.uniforms.part.value = fresh ? 1 : 1 - Math.exp((blurAt - now) / TRACE);
    blurAt = now;
    renderer.autoClear = false;
    renderer.setRenderTarget(sum);
    adding.render(renderer);
    renderer.setRenderTarget(null);
    showing.material.uniforms.picture.value = sum.texture;
    showing.render(renderer);
    renderer.autoClear = true;
  }
  applyGrading();
  const signs = new THREE.Scene();
  function draw() {
    if (changed()) {
      // The averaging left the shadows of its last round behind.
      if (soft) renderer.shadowMap.needsUpdate = true;
      soft = 0;
      keepUp();
      if (fine && tour) blurred(); else if (fine) composer.render(); else renderer.render(scene, camera);
    } else if (fine && soft < SOFT) soften();
    else return;
    if (!signs.children.length || indoors.visible || tour) return;
    // Lettering goes over the finished picture, clear of its shading.
    renderer.autoClear = false;
    renderer.render(signs, camera);
    renderer.autoClear = true;
  }

  const materials = new Map();
  const loader = new THREE.TextureLoader();

  // How long the tile pictures are taking, in the corner of the view.
  const wait = { count: 0, done: 0, clock: null, note: document.createElement('div') };
  wait.note.style.cssText = 'position:absolute;left:12px;top:12px;z-index:2;padding:8px 13px;border-radius:99px;background:rgba(26,21,18,.82);color:#fff;font-size:12px;pointer-events:none';
  const waitWords = () => `Loading tile pictures, ${wait.done} of ${wait.count} ready…`;
  function waitFor(picture) {
    if (!wait.clock) {
      Object.assign(wait, { count: 0, done: 0 });
      host.appendChild(wait.note);
      wait.clock = timing(wait.note, '', { key: 'pictures' });
    }
    wait.count += 1;
    wait.clock.say(waitWords());
    picture.catch(() => {}).then(() => {
      wait.done += 1;
      if (!wait.clock) return;
      if (wait.done < wait.count) { wait.clock.say(waitWords()); return; }
      wait.clock.stop();
      wait.clock = null;
      wait.note.remove();
    });
  }

  const images = new Map();
  const imageFor = (id) => {
    if (!images.has(id)) {
      const load = (url) => new Promise((resolve, reject) => loader.load(url, (t) => resolve(t.image), undefined, reject));
      // Once more after a moment: a cold server drops the odd picture.
      images.set(id, load(textureUrl(id)).catch(() => new Promise((resolve) => setTimeout(resolve, 1500)).then(() => load(textureUrl(id) + '?again'))));
      waitFor(images.get(id));
    }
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
      stale = true;
    }).catch(() => { images.delete(id); materials.delete(key); onMissing(tiles[id]); });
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
    const geometry = smallest > 0.09 && !material.userData.crisp
      ? new RoundedBoxGeometry(w, h, d, 2, Math.min(0.05, smallest * 0.3))
      : new THREE.BoxGeometry(w, h, d);
    const mesh = new THREE.Mesh(geometry, material);
    mesh.position.set(x, y + h / 2, z);
    mesh.castShadow = mesh.receiveShadow = true;
    group.add(mesh);
    return mesh;
  }

  /** A box with sharp edges: anything built in. */
  function block(group, w, h, d, material, x, y, z) {
    if (w < 0.005 || h < 0.005 || d < 0.005) return null;
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), material);
    mesh.position.set(x, y + h / 2, z);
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

  /** Flat rectangles [x, z, w, d] as one surface, to be laid down like the other floors. */
  function sheet(rects) {
    const position = [];
    const uv = [];
    for (const [x, z, w, d] of rects) {
      for (const [a, b] of [[0, 1], [1, 1], [1, 0], [0, 1], [1, 0], [0, 0]]) {
        position.push(x + a * w, -(z + b * d), 0);
        uv.push(x + a * w, -(z + b * d));
      }
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.Float32BufferAttribute(position, 3));
    geometry.setAttribute('normal', new THREE.Float32BufferAttribute(position.map((_, i) => (i % 3 === 2 ? 1 : 0)), 3));
    geometry.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2));
    return geometry;
  }

  /** The studio's own answer wins over what the kind of space suggests. */
  const railed = (room) => OUTDOOR.has(room.type) && room.walls === undefined;
  const walled = (room) => room.walls ?? (!OUTDOOR.has(room.type) && !NO_WALLS.has(room.type) && !(room.type === 'other' && room.question) && !OPEN_PLAN.has(room.type));

  /** A door standing open in its frame: hinged where the drawing hinges it, swung the way it swings. */
  function hangDoor(wall, hole, thick, top) {
    const frameOf = hole.entrance ? M.gold : M.dark;
    const post = 0.05;
    const width = hole.to - hole.from;
    const mid = (hole.from + hole.to) / 2;
    for (const x of [hole.from + post / 2, hole.to - post / 2]) block(wall, post, top, thick + 0.04, frameOf, x, 0, 0);
    block(wall, width, post, thick + 0.04, frameOf, mid, top - post, 0);
    const double = width > 1.3;
    const leaf = (width - post * 2) / (double ? 2 : 1) - 0.005;
    for (const atStart of double ? [true, false] : [hole.hingeFirst]) {
      const pivot = new THREE.Group();
      pivot.position.set(atStart ? hole.from + post : hole.to - post, 0, hole.into * (thick / 2));
      pivot.rotation.y = (atStart ? -1 : 1) * hole.into * 1.45;
      const way = atStart ? 1 : -1;
      block(pivot, leaf, top - post - 0.02, 0.04, M.wood, (way * leaf) / 2, 0.01, 0);
      // Two sunk panels and a handle on each face.
      for (const face of [-1, 1]) {
        for (const [y, h] of [[0.18, top * 0.36], [top * 0.5, top * 0.38]]) block(pivot, leaf * 0.68, h, 0.008, M.slat, (way * leaf) / 2, y, face * 0.022);
        block(pivot, 0.03, 0.2, 0.05, M.brass, way * (leaf - 0.07), 0.95, face * 0.045);
      }
      wall.add(pivot);
    }
    if (hole.entrance) {
      // The way in reads differently from any other door, from above too.
      const mat = surface(width + 0.3, 0.6, M.mat);
      mat.rotation.x = -Math.PI / 2;
      mat.position.set(mid, 0.012, hole.into * (thick / 2 + 0.4));
      wall.add(mat);
    }
  }

  function glaze(wall, hole, thick, y0, y1) {
    const width = hole.to - hole.from;
    const mid = (hole.from + hole.to) / 2;
    block(wall, width, y1 - y0, 0.012, M.glass, mid, y0, 0);
    for (const y of [y0, y1 - 0.05]) block(wall, width, 0.05, 0.07, M.dark, mid, y, 0);
    const panes = Math.max(1, Math.round(width / 0.9));
    for (let i = 0; i <= panes; i += 1) block(wall, 0.045, y1 - y0, 0.07, M.dark, hole.from + 0.022 + ((width - 0.045) * i) / panes, y0, 0);
    if (y0 > 0.3) block(wall, width + 0.1, 0.03, thick + 0.1, M.white, mid, y0 - 0.03, 0);
  }

  /** One wall of the building, its openings cut out and filled, and each side tiled as its room asks. */
  function buildWall(edge, openings, facing, { thick, height }) {
    const wall = new THREE.Group();
    const { length } = edge;
    const top = Math.min(DOOR_HEIGHT, height - 0.2);
    const tiled = facing.map((room) => ({ material: tileMaterial(room.wallTileId, room, null), sides: sidesOf(cornersOf(room)) }))
      .filter((f) => f.material)
      .flatMap(({ material, sides }) => sides.map((s) => ({ material, span: spanOn(edge, s.a, s.b, REACH), face: s.dir[0] * edge.dir[0] + s.dir[1] * edge.dir[1] > 0 ? 1 : -1 })))
      .filter((f) => f.span);

    const piece = (from, to, y0, y1) => {
      if (to - from < 0.01 || y1 - y0 < 0.01) return;
      // Walls run past their corners by half their thickness, so no corner is notched.
      const a = from === 0 ? -thick / 2 : from;
      const b = to === length ? length + thick / 2 : to;
      block(wall, b - a, y1 - y0, thick, M.wall, (a + b) / 2, y0, 0);
      for (const face of [-1, 1]) {
        const covered = tiled.filter((f) => f.face === face && f.span[1] > from && f.span[0] < to);
        for (const { material, span } of covered) {
          const [p, q] = [Math.max(from, span[0]), Math.min(to, span[1])];
          // A hair of overlap, or the wall shows through where two pieces meet.
          const tile = surface(q - p + 0.004, y1 - y0 + 0.004, material, p - 0.002, y0 - 0.002);
          tile.position.set((p + q) / 2, (y0 + y1) / 2, face * (thick / 2 + 0.004));
          if (face < 0) tile.rotation.y = Math.PI;
          wall.add(tile);
        }
        if (y0 === 0 && !covered.length) block(wall, to - from, 0.11, 0.018, M.wood, (from + to) / 2, 0, face * (thick / 2 + 0.008));
      }
    };

    let cursor = 0;
    for (const hole of holesOn(edge, openings)) {
      piece(cursor, hole.from, 0, height);
      cursor = hole.to;
      if (hole.kind === 'gap') continue;
      piece(hole.from, hole.to, top, height);
      if (hole.kind === 'door') { hangDoor(wall, hole, thick, top); continue; }
      // A shopfront comes down almost to the floor; an ordinary window does not.
      const sill = hole.to - hole.from > 1.8 ? 0.2 : 0.9;
      piece(hole.from, hole.to, 0, sill);
      glaze(wall, hole, thick, sill, top);
    }
    piece(cursor, length, 0, height);

    const still = merged(wall);
    still.position.set(edge.a[0], 0, edge.a[1]);
    still.rotation.y = Math.atan2(-edge.dir[1], edge.dir[0]);
    return still;
  }

  /** Where a stair's walking line runs, in metres on the plan. */
  const stairsOf = (room) => room.stairs || { flow: 'up', path: straightPath(room.w, room.d), guessed: true };
  const pathOf = (room, arrow) => arrow.path.map(([u, v]) => [room.x + u * room.w, room.y + v * room.d]);

  /** UP or DOWN, standing over the first step, so the way a stair goes is never in doubt. */
  function stairSign(text, x, z) {
    const canvas = document.createElement('canvas');
    canvas.width = 256;
    canvas.height = 96;
    const g = canvas.getContext('2d');
    g.fillStyle = 'rgba(36,28,20,0.86)';
    g.beginPath();
    g.roundRect(4, 4, 248, 88, 44);
    g.fill();
    g.fillStyle = '#f4e3bd';
    g.font = '600 46px system-ui, sans-serif';
    g.textAlign = 'center';
    g.textBaseline = 'middle';
    g.fillText(text, 128, 51);
    const map = new THREE.CanvasTexture(canvas);
    map.colorSpace = THREE.SRGBColorSpace;
    const sign = new THREE.Sprite(new THREE.SpriteMaterial({ map, depthTest: false, toneMapped: false }));
    sign.scale.set(1.15, 0.43, 1);
    sign.position.set(x, 1.5, z);
    return sign;
  }

  /**
   * The flights of a staircase, one for each arrow drawn in it: rising for
   * "up", into the floor for "down". A hall in the middle is floor to stand
   * on between them, or a landing half way along a single straight flight.
   */
  function buildStairs(room, height) {
    const stairs = stairsOf(room);
    const flights = arrowsOf(stairs).map((arrow) => {
      const path = pathOf(room, arrow);
      const runs = path.slice(1).map((p, i) => sideBetween(path[i], p)).filter((r) => r.length > 0.05);
      return { path, runs, total: runs.reduce((n, r) => n + r.length, 0), down: arrow.flow === 'down', straight: runs.length === 1 };
    }).filter((f) => f.total);
    const group = new THREE.Group();
    if (!flights.length) return { group, depth: 0, rises: false };
    const landing = stairs.middle === 'hall' && flights.length === 1 && flights[0].straight;
    for (const f of flights) {
      f.flat = landing ? Math.min(1.3, f.total * 0.3) : 0;
      f.steps = Math.max(3, Math.min(Math.floor(height / RISER), Math.round((f.total - f.flat) / 0.28)));
      f.width = flightWidth(room, f, flights, stairs.middle);
    }
    const depth = Math.max(0, ...flights.filter((f) => f.down).map((f) => (f.steps + 1) * RISER));
    for (const f of flights) {
      layFlight(group, f, depth);
      if (!stairs.guessed) signs.add(stairSign(f.down ? 'DOWN ↓' : 'UP ↑', f.path[0][0], f.path[0][1]));
    }
    let hall = null;
    if (stairs.middle === 'hall' && !landing && depth) {
      const free = (x, z) => !flights.some((f) => f.runs.some((run) => { const on = along(run, [x, z]); return Math.abs(on.off) < f.width / 2 && on.t > -0.1 && on.t < run.length + 0.1; }));
      const fit = innerRect(room, free);
      if (fit.w > 0.4 && fit.d > 0.4) hall = fit;
    }
    return { group: merged(group), depth, hall, rises: flights.some((f) => !f.down) };
  }

  /** How wide a flight can be: the whole stairwell for one straight flight, or its share beside others. */
  function flightWidth(room, flight, flights, middle) {
    const run = flight.runs[0];
    const level = Math.abs(run.dir[0]) > 0.7;
    const across = level ? room.d : room.w;
    if (!flight.straight) return Math.max(0.6, Math.min(1.5, Math.min(room.w, room.d) * 0.34));
    if (flights.length === 1) return Math.max(0.4, across - 0.1);
    const at = level ? run.a[1] - room.y : run.a[0] - room.x;
    let half = Math.min(at, across - at);
    for (const other of flights) for (const r of other === flight ? [] : other.runs) {
      if (Math.abs(r.dir[0] * run.dir[0] + r.dir[1] * run.dir[1]) < 0.9) continue;
      const off = Math.abs(along(run, r.a).off);
      if (off > 0.1) half = Math.min(half, off / 2);
    }
    // What is said to be between the flights needs room between them.
    return Math.max(0.5, Math.min(2 * half - 0.06, middle ? across / (flights.length + 1) : Infinity));
  }

  function layFlight(group, { path, runs, total, steps, down, straight, flat: level, width }, depth) {
    const tread = (total - level) / steps;
    const before = level ? Math.ceil(steps / 2) : steps;
    const middle = path.reduce((sum, p) => [sum[0] + p[0] / path.length, sum[1] + p[1] / path.length], [0, 0]);
    const base = -depth;
    const rail = [];
    const surfaceOf = (i) => (down ? -1 : 1) * (i + 1) * RISER;
    const slab = (at, dir, long, top) => {
      const step = new THREE.Group();
      step.position.set(at[0], 0, at[1]);
      step.rotation.y = Math.atan2(-dir[1], dir[0]);
      block(step, long, top - 0.035 - base, width, M.white, 0, base, 0);
      // A timber tread with a brass edge on the side you step up from.
      block(step, long + 0.02, 0.035, width, M.wood, 0, top - 0.035, 0);
      block(step, 0.03, 0.006, width, M.brass, (down ? 1 : -1) * (long / 2 - 0.02), top, 0);
      group.add(step);
    };
    for (let i = 0; i < steps; i += 1) {
      let t = (i + 0.5) * tread + (i >= before ? level : 0);
      let run = runs[0];
      for (const r of runs) { run = r; if (t <= r.length) break; if (r !== runs[runs.length - 1]) t -= r.length; }
      // The step at a turn is a square landing, so no corner is left open.
      const turn = !straight && ((t < tread && run !== runs[0]) || (run.length - t < tread && run !== runs[runs.length - 1]));
      const at = [run.a[0] + run.dir[0] * t, run.a[1] + run.dir[1] * t];
      slab(at, run.dir, turn ? width : tread, surfaceOf(i));
      if (!straight && !turn) {
        // The open side of a turning stair is the one towards its middle.
        const inner = Math.sign((middle[0] - at[0]) * -run.dir[1] + (middle[1] - at[1]) * run.dir[0]) || 1;
        const off = inner * (width / 2 - 0.05);
        rail.push({ run, p: new THREE.Vector3(at[0] - run.dir[1] * off, surfaceOf(i), at[1] + run.dir[0] * off) });
      }
    }
    if (level) {
      const t = before * tread + level / 2;
      slab([runs[0].a[0] + runs[0].dir[0] * t, runs[0].a[1] + runs[0].dir[1] * t], runs[0].dir, level, surfaceOf(before - 1));
    }
    rail.forEach(({ run, p }, i) => {
      block(group, 0.025, 0.9, 0.025, M.metal, p.x, p.y, p.z);
      const next = rail[i + 1];
      if (!next || next.run !== run) return;
      const bar = new THREE.Mesh(new THREE.BoxGeometry(0.05, 0.05, p.distanceTo(next.p) + 0.03), M.wood);
      bar.position.copy(p).add(next.p).multiplyScalar(0.5).setY((p.y + next.p.y) / 2 + 0.92);
      bar.lookAt(next.p.x, next.p.y + 0.92, next.p.z);
      group.add(bar);
    });
  }

  /** What a kind of space usually holds, its back wall at -z: [type, x, z, width, depth, front]. */
  function usual(type, w, d) {
    const back = -d / 2;
    const fit = (size, room) => Math.min(size, Math.max(0.3, room - 0.3));
    const out = [];
    const put = (kind, x, z, pw, pd, front = 'S') => out.push([kind, x, z, pw, pd, front]);
    const corner = () => { if (w > 2.6 && d > 2.6) put('plant', w / 2 - 0.35, back + 0.35, 0.5, 0.5); };
    if (type === 'bedroom') {
      const bed = fit(1.8, w);
      const long = fit(2.05, d);
      put('bed', 0, back + long / 2 + 0.05, bed, long);
      if (w > bed + 1.2) for (const s of [-1, 1]) put('counter', s * (bed / 2 + 0.32), back + 0.27, 0.45, 0.42);
      if (d > 3.3) put('wardrobe', 0, d / 2 - 0.35, fit(2, w), 0.6, 'N');
    } else if (type === 'living') {
      const sofa = fit(2.3, w);
      put('sofa', 0, back + 0.55, sofa, 0.9);
      if (d > 2.4) put('table', 0, back + 1.65, Math.min(0.9, w * 0.3), 0.7);
      if (d > 3) put('counter', 0, d / 2 - 0.28, fit(1.9, w), 0.42, 'N');
      if (w > 3.6 && d > 3) put('chair', -w / 2 + 0.6, back + 1.9, 0.7, 0.7, 'E');
      corner();
    } else if (type === 'dining') {
      const [tw, td] = [fit(1.7, w - 0.6), fit(0.95, d - 1)];
      put('table', 0, 0, Math.max(0.9, tw), Math.max(0.9, td));
      for (const s of [-1, 1]) for (const x of [-0.27, 0.27]) put('chair', x * tw, s * (Math.max(0.9, td) / 2 + 0.22), 0.45, 0.45, s < 0 ? 'S' : 'N');
      corner();
    } else if (type === 'kitchen' || type === 'pantry') {
      put('kitchen', 0, back + 0.33, w - 0.1, 0.62);
      if (w > 2.6 && d > 3.4) put('counter', 0, back + 1.9, w * 0.5, 0.7);
    } else if (type === 'bathroom' || type === 'powder') {
      const basin = fit(0.8, w * 0.6);
      put('basin', -w / 2 + basin / 2 + 0.08, back + 0.28, basin, 0.48);
      put('wc', w / 2 - 0.32, back + 0.4, 0.42, 0.68);
    } else if (type === 'vanity') put('basin', 0, back + 0.28, fit(1.2, w), 0.5);
    else if (type === 'washing' || type === 'utility') put('counter', 0, back + 0.33, fit(1.3, w), 0.6);
    else if (type === 'office' || type === 'study') {
      put('desk', 0, type === 'office' ? 0 : back + 0.95, fit(1.5, w), 0.7, 'S');
      put('chair', 0, (type === 'office' ? 0 : back + 0.95) - 0.55, 0.55, 0.55, 'S');
      if (type === 'office') corner();
    } else if (type === 'lobby' || type === 'sitting') {
      const sofa = fit(1.9, w);
      put('sofa', 0, back + 0.5, sofa, 0.85);
      if (d > 2) put('table', 0, back + 1.5, 0.6, 0.6);
      if (d > 3) for (const s of [-1, 1]) put('chair', s * Math.min(0.6, w / 4), back + 2.45, 0.65, 0.65, 'N');
      corner();
    } else if (type === 'pooja') put('counter', 0, back + 0.25, fit(0.9, w), 0.4);
    else if (type === 'garden') for (const [x, z] of [[-0.3, -0.3], [0.3, -0.2], [-0.2, 0.3], [0.32, 0.32]]) put('plant', x * w, z * d, 0.7, 0.7);
    else if (type === 'balcony') for (const s of [-1, 1]) put('plant', s * (w / 2 - 0.3), d / 2 - 0.3, 0.45, 0.45);
    else if (type === 'parking') put('car', 0, 0, ...(d >= w ? [Math.min(1.85, w - 0.3), Math.min(4.3, d - 0.3)] : [Math.min(4.3, w - 0.3), Math.min(1.85, d - 0.3)]));
    return out;
  }

  /** Every piece of furniture on the floor: [type, x, z, width, depth, front], x and z its north-west corner. */
  function furnishing(floor, openings) {
    const drawn = (floor.items || []).map((i) => [i.type, i.x, i.y, i.w, i.d, i.front]);
    const pieces = [];
    for (const room of floor.rooms) {
      const fit = innerRect(room);
      /** How much of each side of the space is taken up by doors and windows. */
      const taken = sidesOf([[fit.x, fit.y], [fit.x + fit.w, fit.y], [fit.x + fit.w, fit.y + fit.d], [fit.x, fit.y + fit.d]]).map((s) => openings
        .reduce((n, o) => { const span = spanOn(s, o.from, o.to, REACH); return span ? n + (span[1] - span[0]) * (o.kind === 'window' ? 0.3 : 1) : n; }, 0));
      const OPPOSITE = ['S', 'W', 'N', 'E'];
      if (room.type === 'furniture') {
        // Older readings kept each block of furniture as a space of its own.
        const kind = [[/slid/i, 'slider_cassette'], [/book/i, 'book_cassette'], [/low|sample|cassette|display/i, 'low_cassette'], [/shel|rack/i, 'shelf'], [/sofa|seat/i, 'sofa'], [/desk|recep/i, 'desk'], [/table/i, 'table']].find(([word]) => word.test(room.name));
        pieces.push([kind ? kind[1] : 'counter', fit.x, fit.y, fit.w, fit.d, fit.w >= fit.d ? 'S' : 'E']);
        continue;
      }
      if (room.type === 'lift') {
        // The doors of a lift face its opening.
        const open = taken.indexOf(Math.max(...taken));
        pieces.push(['lift', fit.x + 0.12, fit.y + 0.12, fit.w - 0.24, fit.d - 0.24, ['N', 'E', 'S', 'W'][taken[open] > 0 ? open : 2]]);
        continue;
      }
      // What the drawing shows is what stands there; only a bare plan is furnished by kind.
      if (drawn.length || room.type === 'staircase') continue;
      const back = taken.indexOf(Math.min(...taken));
      const turned = back % 2 === 1;
      const turn = [(x, z) => [x, z], (x, z) => [-z, x], (x, z) => [-x, -z], (x, z) => [z, -x]][back];
      for (const [kind, x, z, w, d, front] of usual(room.type, turned ? fit.d : fit.w, turned ? fit.w : fit.d)) {
        const [px, pz] = turn(x, z);
        const [pw, pd] = turned ? [d, w] : [w, d];
        pieces.push([kind, fit.x + fit.w / 2 + px - pw / 2, fit.y + fit.d / 2 + pz - pd / 2, pw, pd, OPPOSITE[(OPPOSITE.indexOf(front) + back) % 4]]);
      }
    }
    return [...drawn, ...pieces];
  }

  let floorIndex = Math.max(0, layout.floors.findIndex((f) => f.rooms.length));
  let focusId = null;
  let model = null;
  /** Ceiling and lamps: there only once you are inside. */
  let indoors = null;
  let polished = null;
  let lamps = [];
  let walls = [];
  let plan = null;
  let treesFor = -1;
  let flight = null;
  let mode = 'orbit';
  const look = { yaw: 0, pitch: -0.08 };
  let glide = null;
  let tour = null;

  const currentFloor = () => layout.floors[floorIndex] || layout.floors[0];
  const rooms = () => currentFloor().rooms;

  /** Does a column's plan footprint fall inside a room's? */
  function overlapsRoom(column, room) {
    return column.x < room.x + room.w && column.x + column.w > room.x
      && column.y < room.y + room.d && column.y + column.d > room.y;
  }

  /** Every column on the floor, as one GPU-instanced mesh per shape. */
  function buildColumns(floor, focusRoom, height) {
    const columns = (floor.columns || []).filter((c) => !focusRoom || overlapsRoom(c, focusRoom));
    if (!columns.length) return null;
    const group = new THREE.Group();
    for (const shape of COLUMN_SHAPES) {
      const list = columns.filter((c) => c.shape === shape);
      if (!list.length) continue;
      const geometry = shape === 'circular' ? new THREE.CylinderGeometry(0.5, 0.5, 1, 28) : new THREE.BoxGeometry(1, 1, 1);
      const mesh = new THREE.InstancedMesh(geometry, M.column, list.length);
      mesh.castShadow = mesh.receiveShadow = true;
      const m = new THREE.Matrix4();
      list.forEach((c, i) => {
        const diameter = (c.w + c.d) / 2;
        // A hair taller than the walls, so one standing in a wall still shows.
        const h = height + 0.03;
        m.makeScale(shape === 'circular' ? diameter : c.w, h, shape === 'circular' ? diameter : c.d);
        m.setPosition(c.x + c.w / 2, h / 2, c.y + c.d / 2);
        mesh.setMatrixAt(i, m);
      });
      mesh.instanceMatrix.needsUpdate = true;
      group.add(mesh);
    }
    return group;
  }

  /** A slatted timber ceiling with lamps let into it. */
  function buildCeiling(rects, grid, roofed, height) {
    const group = new THREE.Group();
    const timber = new THREE.Group();
    const pitch = 0.19;
    for (const [x, z, w, d] of rects) {
      block(timber, w, 0.06, d, M.back, x + w / 2, height, z + d / 2);
      for (let i = Math.ceil(x / pitch); i * pitch < x + w - 0.02; i += 1) block(timber, 0.12, 0.07, d, M.slat, i * pitch + 0.03, height - 0.1, z + d / 2);
    }
    group.add(merged(timber));
    const open = (x, z) => {
      const c = Math.floor((z - grid.z0) / grid.cell) * grid.nx + Math.floor((x - grid.x0) / grid.cell);
      return roofed[c] && !grid.wall[c];
    };
    const spots = [];
    const step = 2.4;
    for (let z = grid.z0 + 1.4; z < grid.z0 + grid.nz * grid.cell; z += step) {
      for (let x = grid.x0 + 1.4; x < grid.x0 + grid.nx * grid.cell; x += step) if (open(x, z)) spots.push([x, z]);
    }
    // Small rooms the spacing missed still get a lamp of their own.
    for (const room of rooms()) {
      const fit = innerRect(room);
      const c = [fit.x + fit.w / 2, fit.y + fit.d / 2];
      if (!spots.some(([x, z]) => inside(cornersOf(room), x, z)) && open(...c)) spots.push(c);
    }
    if (!spots.length) return group;
    const discs = new THREE.InstancedMesh(new THREE.CylinderGeometry(0.085, 0.085, 0.02, 20), M.glow, spots.length);
    spots.forEach(([x, z], i) => discs.setMatrixAt(i, new THREE.Matrix4().makeTranslation(x, height - 0.112, z)));
    group.add(discs);
    // Every lamp is seen, but only as many give light as the machine can work out.
    const lit = Math.min(renderer.capabilities.maxVaryings >= 30 ? 8 : 4, spots.length);
    for (let i = 0; i < lit; i += 1) {
      const [x, z] = spots[Math.floor(((i + 0.5) * spots.length) / lit)];
      // Wide and soft-edged, and it throws shadows: that is what stands the furniture on the floor.
      const lamp = new THREE.SpotLight(new THREE.Color().setRGB(1, 0.86, 0.68, THREE.LinearSRGBColorSpace), 2.9 * (spots.length / lit), 0, 1.42, 1, 1.9);
      lamp.position.set(x, height - 0.16, z);
      lamp.target.position.set(x, 0, z);
      lamp.castShadow = true;
      lamp.shadow.mapSize.set(1024, 1024);
      lamp.shadow.bias = -0.0006;
      lamp.shadow.normalBias = 0.025;
      lamp.shadow.camera.near = 0.08;
      group.add(lamp, lamp.target);
      lamps.push(lamp);
    }
    return group;
  }

  /** Trees around the building, clear of it and of the way in. */
  function plantTrees(bounds) {
    trees.traverse((o) => { if (o.isInstancedMesh) { o.geometry.dispose(); o.dispose(); } });
    trees.clear();
    const random = dice(21);
    const [x0, z0, x1, z1] = bounds;
    // The tour comes down to the entrance through here.
    const door = entranceWay(plan);
    const [mx, mz] = [(x0 + x1) / 2, (z0 + z1) / 2];
    const open = (x, z, r) => !door || Math.abs(along(sideBetween([mx, mz], door.outside), [x, z]).off) > r + 3 || along(sideBetween([mx, mz], door.outside), [x, z]).t < 0;
    const spots = [];
    for (let i = 0; i < 3000 && spots.length < 380; i += 1) {
      const x = (x0 + x1) / 2 + (random() - 0.5) * 150;
      const z = (z0 + z1) / 2 + (random() - 0.5) * 150;
      const off = Math.hypot(Math.max(x0 - x, 0, x - x1), Math.max(z0 - z, 0, z - z1));
      const r = 1.3 + random() * 2;
      if (off > r + 2.2 && open(x, z, r) && !spots.some((s) => Math.hypot(s[0] - x, s[1] - z) < (s[2] + r) * 0.75)) spots.push([x, z, r, random()]);
    }
    const crown = new THREE.InstancedMesh(new THREE.IcosahedronGeometry(1, 2), M.tree, spots.length);
    const m = new THREE.Matrix4();
    const colour = new THREE.Color();
    spots.forEach(([x, z, r, n], i) => {
      crown.setMatrixAt(i, m.makeScale(r, r, r).setPosition(x, r * 0.95, z));
      crown.setColorAt(i, colour.setRGB(0.04 + n * 0.12, 0.16 + n * 0.14, 0.02 + n * 0.02, THREE.LinearSRGBColorSpace));
    });
    crown.castShadow = crown.receiveShadow = true;
    trees.add(crown);
  }

  function build() {
    if (model) {
      scene.remove(model);
      model.traverse((o) => {
        if (o.geometry) o.geometry.dispose();
        if (o.isReflector || o.isInstancedMesh || o.isLight) o.dispose();
      });
    }
    for (const sign of signs.children) { sign.material.map.dispose(); sign.material.dispose(); }
    signs.clear();
    model = new THREE.Group();
    indoors = new THREE.Group();
    indoors.userData.indoors = true;
    polished = null;
    walls = [];
    lamps = [];
    const floor = currentFloor();
    const focusRoom = focusId ? rooms().find((r) => r.id === focusId) : null;
    const height = floor.wallHeight || 2.8;
    const thick = floor.wallThickness || 0.15;
    const shown = focusRoom ? [focusRoom] : rooms();

    const openings = openingsOf(floor);
    const network = wallNetwork(floor, walled, openings);
    const grid = floorGrid(network, rooms(), thick);
    plan = { openings, network, grid, pieces: furnishing(floor, openings) };

    // The openings that stairs going down leave in the floor.
    const flights = new Map(shown.filter((r) => r.type === 'staircase').map((r) => [r.id, buildStairs(r, height)]));
    const pits = shown.filter((r) => flights.get(r.id)?.depth).map((r) => ({ id: r.id, points: cornersOf(r) }));
    for (const room of shown) {
      const points = outline(room).map(([u, v]) => [(u - 0.5) * room.w, (v - 0.5) * room.d]);
      const sides = sidesOf(points);
      const stairs = flights.get(room.id);
      const sunk = stairs && stairs.depth > 0;
      // A hall around such stairs is open over them too.
      const holes = pits.filter((pit) => pit.id !== room.id && pit.points.every(([x, z]) => inside(outline(room), (x - room.x) / room.w, (z - room.y) / room.d)))
        .map((pit) => pit.points.map(([x, z]) => [x - room.x - room.w / 2, z - room.y - room.d / 2]));
      const shaped = room.points || holes.length > 0;
      const group = new THREE.Group();
      group.position.set(room.x + room.w / 2, 0, room.y + room.d / 2);

      const bare = { garden: M.grass, parking: M.paving }[room.type] || M.floor;
      const plain = mode === 'top' ? flat(room.color, { side: THREE.DoubleSide }) : bare;
      const floorMaterial = tileMaterial(room.floorTileId, room, plain);
      let base;
      if (shaped) {
        base = new THREE.Mesh(new THREE.ShapeGeometry(shapeOf(points, holes)), floorMaterial);
        base.receiveShadow = true;
      } else base = surface(room.w, room.d, floorMaterial, room.x, room.y);
      base.rotation.x = -Math.PI / 2;
      // Overlapping spaces (a vanity inside a passage) must not flicker.
      base.position.y = OPEN_PLAN.has(room.type) || room.type === 'furniture' ? 0.008 : 0.004;
      base.userData.roomId = room.id;
      group.add(base);
      if (sunk) {
        // Stairs going down: the floor opens, and the steps go into it.
        base.position.y = -stairs.depth;
        for (const edge of sides) {
          const lining = surface(edge.length, stairs.depth, M.lining);
          lining.position.set((edge.a[0] + edge.b[0]) / 2, -stairs.depth / 2, (edge.a[1] + edge.b[1]) / 2);
          lining.rotation.y = Math.atan2(-edge.dir[1], edge.dir[0]);
          group.add(lining);
        }
      } else if (focusRoom || railed(room)) {
        const slab = new THREE.Mesh(new THREE.ExtrudeGeometry(shapeOf(points, holes), { depth: 0.12, bevelEnabled: false }), M.wall);
        slab.rotation.x = -Math.PI / 2;
        slab.position.y = -0.125;
        slab.castShadow = slab.receiveShadow = true;
        group.add(slab);
      }
      if (stairs) model.add(stairs.group);
      if (stairs && stairs.hall) {
        const { x, y, w, d } = stairs.hall;
        const top = surface(w, d, floorMaterial, x, y);
        top.rotation.x = -Math.PI / 2;
        top.position.set(x + w / 2, 0.004, y + d / 2);
        top.userData.roomId = room.id;
        model.add(top);
        block(model, w, stairs.depth, d, M.wall, x + w / 2, -stairs.depth, y + d / 2);
      }

      if (railed(room) && room.type === 'balcony') {
        for (const edge of sidesOf(cornersOf(room))) {
          const turn = Math.atan2(-edge.dir[1], edge.dir[0]);
          // No railing where there is a wall already, nor across a way through.
          const shut = [...network.map((w) => spanOn(edge, w.a, w.b, REACH)).filter(Boolean).map(([from, to]) => ({ from, to })), ...holesOn(edge, openings).filter((h) => h.kind !== 'window'), { from: edge.length, to: edge.length }]
            .sort((a, b) => a.from - b.from);
          const place = (t) => [edge.a[0] + edge.dir[0] * t, edge.a[1] + edge.dir[1] * t];
          let cursor = 0;
          for (const stop of shut) {
            if (stop.from - cursor > 0.15) {
              const [x, z] = place((cursor + stop.from) / 2);
              const wide = stop.from - cursor;
              box(model, wide, 0.05, 0.06, M.metal, x, 0.98, z).rotation.y = turn;
              const pane = block(model, wide, 0.85, 0.012, M.glass, x, 0.08, z);
              pane.rotation.y = turn;
              // A round outline has many short sides; posts go on real corners only.
              if (sides.length <= 12) for (const t of [cursor, stop.from]) { const [px, pz] = place(t); box(model, 0.05, 1, 0.05, M.metal, px, 0, pz); }
            }
            cursor = Math.max(cursor, stop.to);
          }
        }
      }
      model.add(group);
    }

    // The walls: the whole building's, or only the ones around the space in focus.
    const around = focusRoom && sidesOf(cornersOf(focusRoom));
    const middle = focusRoom && [focusRoom.x + focusRoom.w / 2, focusRoom.y + focusRoom.d / 2];
    const within = (w) => {
      if (!focusRoom) return [w];
      const point = (t) => [w.a[0] + w.dir[0] * t, w.a[1] + w.dir[1] * t];
      const parts = around.map((s) => spanOn(w, s.a, s.b, REACH)).filter(Boolean).map(([from, to]) => sideBetween(point(from), point(to)));
      if (parts.length) return parts;
      const [x, z] = point(w.length / 2);
      return inside(cornersOf(focusRoom), x, z) ? [w] : [];
    };
    const facing = shown.filter((r) => r.wallTileId);
    const isIn = (x, z) => grid.indoors[Math.floor((z - grid.z0) / grid.cell) * grid.nx + Math.floor((x - grid.x0) / grid.cell)];
    for (const edge of network.flatMap(within)) {
      const wall = buildWall(edge, openings, facing, { thick, height });
      const [cx, cz] = [(edge.a[0] + edge.b[0]) / 2, (edge.a[1] + edge.b[1]) / 2];
      const normal = [-edge.dir[1], edge.dir[0]];
      // Which way is out, so a wall in front of the view can drop out of it.
      let out = 0;
      if (focusRoom) out = (cx - middle[0]) * normal[0] + (cz - middle[1]) * normal[1] > 0 ? 1 : -1;
      else {
        const off = thick / 2 + 0.3;
        const [front, back] = [1, -1].map((s) => isIn(cx + normal[0] * off * s, cz + normal[1] * off * s));
        if (!front !== !back) out = front ? -1 : 1;
      }
      wall.userData.outward = new THREE.Vector3(normal[0] * out, 0, normal[1] * out);
      wall.userData.middle = new THREE.Vector3(cx, 0, cz);
      walls.push(wall);
      model.add(wall);
    }

    const columns = buildColumns(floor, focusRoom, height);
    if (columns) model.add(columns);

    const standing = new THREE.Group();
    for (const [type, x, z, w, d, front] of plan.pieces) {
      if (focusRoom && !inside(cornersOf(focusRoom), x + w / 2, z + d / 2)) continue;
      const piece = furniture.make(type, w, d, front);
      piece.position.set(x + w / 2, 0, z + d / 2);
      standing.add(piece);
    }
    model.add(merged(standing));

    if (!focusRoom && grid) {
      // One floor under the whole building, so nothing between two spaces is left open.
      const laid = Uint8Array.from(grid.indoors);
      for (const pit of pits) fill(grid, pit.points, laid, 0);
      for (const room of rooms().filter(railed)) fill(grid, cornersOf(room), laid, 0);
      const rects = rectsOf(grid, laid);
      const base = new THREE.Mesh(sheet(rects), M.floor);
      base.rotation.x = -Math.PI / 2;
      base.receiveShadow = true;
      model.add(base);
      const slab = new THREE.Group();
      for (const [x, z, w, d] of rects) block(slab, w, 0.12, d, M.wall, x + w / 2, -0.125, z + d / 2);
      model.add(merged(slab));

      if (mode !== 'top') {
        const roofed = Uint8Array.from(grid.indoors);
        for (const room of rooms()) if (railed(room) || flights.get(room.id)?.rises) fill(grid, cornersOf(room), roofed, 0);
        indoors.add(buildCeiling(rectsOf(grid, roofed), grid, roofed, height));
        // A stair going up rises through the ceiling into a shaft of its own.
        for (const room of rooms().filter((r) => flights.get(r.id)?.rises)) {
          const shaft = new THREE.Group();
          for (const s of sidesOf(cornersOf(room))) {
            const lining = block(shaft, s.length + 0.1, 2.3, 0.08, M.wall, (s.a[0] + s.b[0]) / 2, height, (s.a[1] + s.b[1]) / 2);
            lining.rotation.y = Math.atan2(-s.dir[1], s.dir[0]);
          }
          block(shaft, room.w + 0.2, 0.08, room.d + 0.2, M.wall, room.x + room.w / 2, height + 2.3, room.y + room.d / 2);
          indoors.add(merged(shaft));
        }
        // The polish of the floor: everywhere but under a matt tile.
        const matt = rooms().filter((r) => r.floorTileId && tiles[r.floorTileId] && !isGlossy(r.floorTileId));
        for (const room of matt) fill(grid, cornersOf(room), laid, 0);
        addPolish(sheet(rectsOf(grid, laid)), indoors);
        addShafts(plan, height);
      }
    } else if (focusRoom && !flights.get(focusRoom.id)?.depth && isGlossy(focusRoom.floorTileId)) {
      addPolish(new THREE.ShapeGeometry(shapeOf(cornersOf(focusRoom))), model);
    }

    ground.geometry.dispose();
    ground.geometry = new THREE.ShapeGeometry(shapeOf([[-400, -400], [400, -400], [400, 400], [-400, 400]], pits.map((pit) => pit.points)));
    model.add(indoors);
    scene.add(model);
    if (treesFor !== floorIndex && grid) plantTrees([grid.x0, grid.z0, grid.x0 + grid.nx * grid.cell, grid.z0 + grid.nz * grid.cell]);
    treesFor = floorIndex;
    goInside(mode === 'walk');
  }

  /** Light shafts: the sun coming in through every window it reaches, down to the floor. */
  function addShafts({ openings, grid }, height) {
    const at = (x, z) => Math.floor((z - grid.z0) / grid.cell) * grid.nx + Math.floor((x - grid.x0) / grid.cell);
    const sunward = SUN_FROM.clone().normalize().negate();
    const top = Math.min(DOOR_HEIGHT, height - 0.2);
    for (const o of openings) {
      if (o.kind !== 'window') continue;
      const s = sideBetween(o.from, o.to);
      const mid = [(o.from[0] + o.to[0]) / 2, (o.from[1] + o.to[1]) / 2];
      const near = [mid[0] + sunward.x * 0.5, mid[1] + sunward.z * 0.5];
      const behind = [mid[0] - sunward.x * 0.7, mid[1] - sunward.z * 0.7];
      // Only from outdoors in, and not where the sun only grazes the glass.
      if (!grid.indoors[at(...near)] || grid.indoors[at(...behind)] || Math.abs(sunward.x * -s.dir[1] + sunward.z * s.dir[0]) < 0.15) continue;
      const sill = s.length > 1.8 ? 0.2 : 0.9;
      // As far as the floor, or the first wall in its way.
      let reach = top / -sunward.y;
      for (let t = 0.6; t < reach; t += 0.1) if (grid.wall[at(mid[0] + sunward.x * t, mid[1] + sunward.z * t)]) reach = t;
      const [half, tall] = [s.length / 2, (top - sill) / 2];
      const centre = new THREE.Vector3(mid[0], sill + tall, mid[1]);
      const ring = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([u, v]) => {
        const start = centre.clone().add(new THREE.Vector3(s.dir[0] * half * u, tall * v, s.dir[1] * half * u));
        // A little above the floor, or the floor would hide it.
        return [start, start.clone().addScaledVector(sunward, Math.min(reach, (start.y - 0.02) / -sunward.y))];
      });
      const corners = [...ring.map((r) => r[0]), ...ring.map((r) => r[1])];
      const faces = [0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7];
      for (let i = 0; i < 4; i += 1) { const j = (i + 1) % 4; faces.push(i, j, j + 4, i, j + 4, i + 4); }
      // Seen from within as well, so its far sides are the ones drawn: they must face outwards.
      const normal = new THREE.Vector3(s.dir[0], 0, s.dir[1]).cross(new THREE.Vector3(0, 1, 0));
      if (normal.dot(sunward) < 0) for (let i = 0; i < faces.length; i += 3) [faces[i + 1], faces[i + 2]] = [faces[i + 2], faces[i + 1]];
      const geometry = new THREE.BufferGeometry().setIndex(faces);
      geometry.setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(24), 3));
      geometry.setAttribute('place', new THREE.Float32BufferAttribute(corners.flatMap((c) => c.toArray()), 3));
      const measure = new THREE.Matrix4().makeBasis(new THREE.Vector3(s.dir[0] * half, 0, s.dir[1] * half), new THREE.Vector3(0, tall, 0), sunward).setPosition(centre).invert();
      const shaft = new THREE.Mesh(geometry, SHAFT);
      shaft.frustumCulled = false;
      shaft.onBeforeRender = () => {
        Object.assign(SHAFT.uniforms.measure, { value: measure });
        SHAFT.uniforms.reach.value = reach;
        SHAFT.uniforms.whole.value = top / -sunward.y;
        SHAFT.uniformsNeedUpdate = true;
      };
      indoors.add(shaft);
    }
  }

  function addPolish(geometry, parent) {
    polished = new Reflector(geometry, { textureWidth: 1024, textureHeight: 1024, color: '#ffffff', shader: POLISHED });
    polished.material.transparent = true;
    polished.material.depthWrite = false;
    polished.rotation.x = -Math.PI / 2;
    polished.position.y = 0.011;
    polished.visible = fine;
    const reflect = polished.onBeforeRender;
    // Once a frame is enough: the shading pass draws the scene again.
    polished.onBeforeRender = (r, s, c) => { if (!s.overrideMaterial) reflect(r, s, c); };
    parent.add(polished);
  }

  /** Under the ceiling by lamplight, or out in the daylight without one. */
  function goInside(yes) {
    indoors.visible = yes;
    scene.environment = yes ? lamplight : daylight;
    skylight.intensity = yes ? 0.1 : 0.25;
    eye = yes ? LAMPS : DAY;
    renderer.toneMappingExposure = grading.exposure * eye;
    redrawShadows();
  }

  function extent() {
    const bounds = new THREE.Box3();
    for (const room of rooms()) {
      if (focusId && room.id !== focusId) continue;
      bounds.expandByPoint(new THREE.Vector3(room.x, 0, room.y));
      bounds.expandByPoint(new THREE.Vector3(room.x + room.w, 1, room.y + room.d));
    }
    if (!focusId) for (const w of plan.network) for (const [x, z] of [w.a, w.b]) bounds.expandByPoint(new THREE.Vector3(x, 0, z));
    const center = bounds.getCenter(new THREE.Vector3());
    const size = bounds.getSize(new THREE.Vector3());
    return { center, size, span: Math.max(size.x, size.z, focusId ? 4 : 2.5) };
  }

  function frame(animate) {
    const { center, span } = extent();
    const fitting = (span + 2) * Math.max(1, 1.5 / camera.aspect) * (focusId ? 1.15 : 1.05);
    const position = mode === 'top'
      ? center.clone().add(new THREE.Vector3(0, fitting * 1.75, 0.01))
      : center.clone().add(new THREE.Vector3(fitting * -0.82, fitting * 1.2, fitting * 0.72));

    // Low from the south-west, for long shadows.
    sun.position.copy(center).addScaledVector(SUN_FROM, span * 1.8 + 8);
    sun.target.position.copy(center);
    const reach = span * 0.9 + 6;
    Object.assign(sun.shadow.camera, { left: -reach, right: reach, top: reach, bottom: -reach, far: span * 5 + 30 });
    sun.shadow.camera.updateProjectionMatrix();
    redrawShadows();
    controls.maxDistance = fitting * 5;

    if (!animate) {
      camera.position.copy(position);
      controls.target.copy(center);
      flight = null;
      return;
    }
    flight = { start: performance.now(), from: camera.position.clone(), to: position, targetFrom: controls.target.clone(), targetTo: center };
  }

  function resize() {
    const width = host.clientWidth || 800;
    const height = host.clientHeight || 500;
    renderer.setSize(width, height);
    composer.setPixelRatio(renderer.getPixelRatio());
    composer.setSize(width, height);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    stale = true;
  }
  const observer = new ResizeObserver(resize);
  observer.observe(host);
  resize();

  const toCamera = new THREE.Vector3();
  function raiseWalls() {
    for (const wall of walls) {
      if (wall.scale.y === 1) continue;
      wall.scale.y = 1;
      redrawShadows();
    }
  }

  function walkFrame() {
    if (glide) {
      const t = Math.min(1, (performance.now() - glide.start) / glide.ms);
      camera.position.lerpVectors(glide.from, glide.to, t * t * (3 - 2 * t));
      if (t === 1) glide = null;
    }
    camera.rotation.set(look.pitch, look.yaw, 0, 'YXZ');
    raiseWalls();
    draw();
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

  // ---- the guided walk: round the building, in at the entrance, through the rooms ----

  /** The main entrance, with a place to stand just inside and one outside. */
  function entranceWay({ openings, grid }) {
    const isIn = (p) => grid.indoors[Math.floor((p[1] - grid.z0) / grid.cell) * grid.nx + Math.floor((p[0] - grid.x0) / grid.cell)];
    // Or else any door that leads outdoors.
    return openings.filter((o) => o.kind !== 'window').map((o) => {
      const s = sideBetween(o.from, o.to);
      const mid = [(o.from[0] + o.to[0]) / 2, (o.from[1] + o.to[1]) / 2];
      const step = (n) => [mid[0] - s.dir[1] * n, mid[1] + s.dir[0] * n];
      const out = !isIn(step(0.6)) ? 1 : !isIn(step(-0.6)) ? -1 : 0;
      return { o, out, wide: s.length, inside: step(-0.9 * out), outside: step(3.5 * out) };
    }).filter((w) => w.out).sort((a, b) => Number(b.o.entrance) - Number(a.o.entrance) || Number(b.o.kind === 'door') - Number(a.o.kind === 'door') || b.wide - a.wide)[0];
  }

  function planTour() {
    const { openings, network, grid, pieces } = plan;
    const { center, span } = extent();
    const way = entranceWay(plan);
    const visit = rooms().filter((r) => !NO_VISIT.has(r.type)).map((r) => { const f = innerRect(r); return [f.x + f.w / 2, f.y + f.d / 2]; });
    const route = walkRoute({
      walls: network, openings, blocks: pieces.map(([, x, z, w, d]) => [x, z, w, d]),
      start: way ? way.inside : visit[0] || [center.x, center.z], stops: visit,
      bounds: [grid.x0, grid.z0, grid.x0 + grid.nx * grid.cell, grid.z0 + grid.nz * grid.cell],
    });
    if (!route.length) return null;
    const path = [...(way ? [way.outside] : []), ...route].map(([x, z]) => new THREE.Vector3(x, EYE, z));
    const far = [0];
    for (let i = 1; i < path.length; i += 1) far.push(far[i - 1] + path[i].distanceTo(path[i - 1]));
    const pointAt = (d) => {
      let i = 1;
      while (i < path.length - 1 && far[i] < d) i += 1;
      if (path.length < 2) return path[0].clone();
      return path[i - 1].clone().lerp(path[i], Math.min(1, Math.max(0, (d - far[i - 1]) / (far[i] - far[i - 1] || 1))));
    };
    const first = path[0];
    const towards = Math.atan2(first.x - center.x, first.z - center.z);
    const wide = span * Math.max(1, 1.5 / camera.aspect);
    const above = (turn) => new THREE.Vector3(center.x + Math.sin(towards + turn) * wide * 1.08, wide * 1.2, center.z + Math.cos(towards + turn) * wide * 1.08);
    return { start: performance.now(), center, above, pointAt, length: far[far.length - 1], doorstep: way ? 3.5 : 0, aim: null };
  }

  const CIRCLE = 5500;
  const DESCEND = 3500;
  const SWEEP = 1.6;
  /** Looking at what is coming, a little way and a longer way ahead at once, turns the head gently. */
  const ahead = (walked) => [1.8, 3, 4.6, 6.4].reduce((sum, d) => sum.addScaledVector(tour.pointAt(Math.min(tour.length, walked + d)), 0.25), new THREE.Vector3()).setY(EYE - 0.12);
  const ease = (t) => t * t * (3 - 2 * t);
  function tourFrame() {
    const ms = performance.now() - tour.start;
    const aim = new THREE.Vector3();
    let under = false;
    if (ms < CIRCLE) {
      const t = ms / CIRCLE;
      camera.position.copy(tour.above(-SWEEP * (1 - ease(t))));
      aim.copy(tour.center);
    } else if (ms < CIRCLE + DESCEND) {
      const t = ease((ms - CIRCLE) / DESCEND);
      const from = tour.above(0);
      const to = tour.pointAt(0);
      // Down in a curve: across first, then level at the door.
      const bend = new THREE.Vector3(to.x, from.y * 0.35, to.z).lerp(from, 0.35);
      camera.position.copy(from).lerp(bend, t).lerp(bend.clone().lerp(to, t), t);
      aim.copy(tour.center).lerp(ahead(0), ease(Math.min(1, t * 1.15)));
    } else {
      const walked = Math.min(tour.length, ((ms - CIRCLE - DESCEND) / 1000) * PACE);
      camera.position.copy(tour.pointAt(walked));
      aim.copy(ahead(walked));
      // At the very end there is nothing ahead to look at: keep looking the same way.
      if (tour.length - walked < 1.2 && tour.aim) aim.copy(tour.aim);
      under = walked >= tour.doorstep - 0.3;
      if (walked >= tour.length - 0.4) { endTour(); return walkFrame(); }
    }
    // The head turns a little after the feet do.
    const now = performance.now();
    const lag = tour.aim ? 1 - Math.exp(-(now - tour.then) / 260) : 1;
    tour.then = now;
    tour.aim = (tour.aim || aim.clone()).lerp(aim, lag);
    camera.lookAt(tour.aim);
    if (under !== indoors.visible) goInside(under);
    raiseWalls();
    camera.fov = ABOVE_FOV + (WALK_FOV - ABOVE_FOV) * Math.min(1, Math.max(0, (ms - CIRCLE) / DESCEND));
    camera.updateProjectionMatrix();
    draw();
    return undefined;
  }

  let tourDone = () => {};
  /** Stop where we are and hand over: walking on if inside, looking on if not. */
  function endTour() {
    if (!tour) return;
    const within = indoors.visible;
    const e = new THREE.Euler().setFromQuaternion(camera.quaternion, 'YXZ');
    tour = null;
    setMode(within ? 'walk' : 'orbit');
    if (within) { look.yaw = e.y; look.pitch = e.x; glide = null; } else frame(true);
    tourDone(within);
  }

  renderer.setAnimationLoop(() => {
    if (tour) return tourFrame();
    if (mode === 'walk') return walkFrame();
    if (flight) {
      const t = Math.min(1, (performance.now() - flight.start) / 900);
      const e = ease(t);
      camera.position.lerpVectors(flight.from, flight.to, e);
      controls.target.lerpVectors(flight.targetFrom, flight.targetTo, e);
      if (t === 1) flight = null;
    }
    controls.update();
    // Seen from high up the walls stand whole; lower down, the one in the way drops.
    const tilted = controls.getPolarAngle() > 0.35;
    const low = camera.position.y - controls.target.y < camera.position.distanceTo(controls.target) * 0.56;
    for (const wall of walls) {
      toCamera.subVectors(camera.position, wall.userData.middle);
      const inTheWay = toCamera.dot(wall.userData.outward) > 0;
      const height = mode === 'top' && !tilted ? 0.12 : inTheWay && focusId ? 0.08 : inTheWay && low ? 0.25 : 1;
      if (Math.abs(height - wall.scale.y) < 0.002) continue;
      wall.scale.y += (height - wall.scale.y) * 0.18;
      redrawShadows();
    }
    draw();
    return undefined;
  });

  build();
  frame(false);

  // A click (not a drag) opens a space; while walking it moves you there.
  let down = null;
  let last = null;
  let picked = () => {};
  renderer.domElement.addEventListener('pointerdown', (e) => {
    flight = null;
    // Taking hold of the picture ends the guided walk.
    if (tour) { down = null; endTour(); return; }
    down = [e.clientX, e.clientY];
    last = down;
  });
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
    // Turned any way round and tilted down to eye level, but never under the ground.
    controls.maxPolarAngle = Math.PI / 2 - 0.12;
    controls.minPolarAngle = 0;
    camera.fov = mode === 'walk' ? WALK_FOV : ABOVE_FOV;
    stale = true;
    camera.updateProjectionMatrix();
  }

  return {
    showFloor(index) {
      tour = null;
      floorIndex = index;
      focusId = null;
      build();
      if (mode === 'walk') standIn(rooms()[0], true); else frame(true);
    },
    showRoom(id) {
      if (tour) { tour = null; setMode('orbit'); }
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
      tour = null;
      const from = focusId;
      setMode(next);
      focusId = null;
      build();
      if (mode === 'walk') standIn(roomById(from) || rooms()[0], true); else frame(false);
    },
    refresh() { build(); },
    /** Round the building, in at the entrance and through its rooms; `done` hears whether it ended inside. */
    startTour(done) {
      focusId = null;
      setMode('orbit');
      build();
      tour = planTour();
      tourDone = done || (() => {});
      return !!tour;
    },
    setAutoRotate(on) { controls.autoRotate = on; },
    /** Closer (below 1) or further away (above 1). */
    zoom(by) {
      const from = camera.position.clone();
      const away = from.clone().sub(controls.target);
      away.setLength(Math.min(controls.maxDistance, Math.max(controls.minDistance, away.length() * by)));
      flight = { start: performance.now() - 500, from, to: controls.target.clone().add(away), targetFrom: controls.target.clone(), targetTo: controls.target.clone() };
    },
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
      stale = true;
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
    dispose() { renderer.setAnimationLoop(null); if (wait.clock) wait.clock.stop(false); wait.clock = null; wait.note.remove(); observer.disconnect(); composer.dispose(); sum.dispose(); for (const quad of [adding, showing]) { quad.material.dispose(); quad.dispose(); } shade.dispose(); pmrem.dispose(); renderer.dispose(); renderer.domElement.remove(); },
  };
}
