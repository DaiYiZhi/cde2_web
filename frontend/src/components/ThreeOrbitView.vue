<template>
  <div ref="root" class="three-viewer">
    <div class="orbit-hud">{{ hudText }}</div>
  </div>
</template>

<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";

const props = defineProps({
  bodies: { type: Array, required: true },
  bodyState: { type: Object, required: true },
  trails: { type: Object, required: true },
  futureTrails: { type: Object, required: true },
  simTime: { type: Number, default: 0 },
  focusBodyIdx: { type: Number, default: null },
  referenceBodyIdx: { type: Number, default: null },
  viewExtentOverride: { type: Number, default: null },
  futureHorizon: { type: Number, default: 0 },
  futureSamples: { type: Number, default: 720 },
  futureSmooth: { type: Boolean, default: true },
  futureAvailableHorizon: { type: Number, default: 0 },
  futureDt: { type: Number, default: 0 },
  sceneVersion: { type: Number, default: 0 },
  colors: { type: Object, required: true },
  distanceUnit: { type: String, default: "km" },
  timeUnit: { type: String, default: "s" },
  rawDistanceToDisplay: { type: Function, required: true },
  rawTimeToDisplay: { type: Function, required: true },
  fmt: { type: Function, required: true },
});

const emit = defineEmits(["ready"]);

const root = ref(null);
const hudText = ref("");

let renderer = null;
let scene = null;
let camera = null;
let controls = null;
let animationId = 0;
let resizeObserver = null;
let contentGroup = null;
let gridGroup = null;
let fitExtent = 1;
let viewportExtent = 1;
let gridRedrawTimer = null;

const MAX_HISTORY_RENDER_POINTS = 640;
const MAX_FUTURE_RENDER_POINTS = 960;
const MAX_EXTENT_SAMPLE_POINTS = 192;
const MAX_SMOOTH_RENDER_POINTS = 960;
const GRID_REDRAW_INTERVAL_MS = 90;

function sameBodyIndex(a, b) {
  if (a == null || b == null || a === "" || b === "") return false;
  const aa = Number(a);
  const bb = Number(b);
  return Number.isFinite(aa) && Number.isFinite(bb) && aa === bb;
}

function bodyMetaByIdx(idx) {
  return props.bodies.find((body) => sameBodyIndex(body.idx, idx)) || null;
}

function bodyName(idx) {
  const found = bodyMetaByIdx(idx);
  return found ? found.id : `body ${idx}`;
}

function point3D(body) {
  return { x: Number(body?.x) || 0, y: Number(body?.y) || 0, z: Number(body?.z) || 0 };
}

function subtractPoint(a, b) {
  return {
    x: (a?.x || 0) - (b?.x || 0),
    y: (a?.y || 0) - (b?.y || 0),
    z: (a?.z || 0) - (b?.z || 0),
  };
}

function currentBodyPoint(idx) {
  const body = props.bodyState[idx];
  return body ? point3D(body) : null;
}

function currentReferencePoint() {
  if (props.referenceBodyIdx == null) return null;
  return currentBodyPoint(props.referenceBodyIdx);
}

function referencePointForTrail(trail, i) {
  if (props.referenceBodyIdx == null) return null;
  const refTrail = props.trails[props.referenceBodyIdx] || [];
  const point = trail?.[i];
  if (point && point.t != null) {
    for (let j = refTrail.length - 1; j >= 0; j -= 1) {
      if (refTrail[j].t === point.t) return refTrail[j];
    }
  }
  const alignedIndex = refTrail.length - (trail ? trail.length : 0) + i;
  if (alignedIndex >= 0 && alignedIndex < refTrail.length) return refTrail[alignedIndex];
  return currentReferencePoint();
}

function toReferencePoint(p, trail, i) {
  const ref = trail ? referencePointForTrail(trail, i) : currentReferencePoint();
  return subtractPoint(p, ref);
}

function focusCenterPoint() {
  if (props.focusBodyIdx == null) return { x: 0, y: 0, z: 0 };
  const focus = currentBodyPoint(props.focusBodyIdx);
  if (!focus) return { x: 0, y: 0, z: 0 };
  return subtractPoint(focus, currentReferencePoint());
}

function toViewPoint(p, trail = null, i = 0) {
  return subtractPoint(toReferencePoint(p, trail, i), focusCenterPoint());
}

function normalizeBodyId(value) {
  return String(value || "").toLowerCase().replace(/\s+/g, "_");
}

function futureTrailForBody(idx) {
  const direct = props.futureTrails[idx];
  const meta = bodyMetaByIdx(idx);
  if (direct?.points && (!meta || !direct.id || normalizeBodyId(direct.id) === normalizeBodyId(meta.id))) return direct;
  if (!meta) return direct || null;
  const targetId = normalizeBodyId(meta.id);
  for (const key of Object.keys(props.futureTrails)) {
    const trail = props.futureTrails[key];
    if (trail?.points && normalizeBodyId(trail.id) === targetId) return trail;
  }
  return direct || null;
}

function sameFutureTime(a, b) {
  if (a == null || b == null) return false;
  const scale = Math.max(1, Math.abs(a), Math.abs(b));
  return Math.abs(a - b) <= scale * 1.0e-9;
}

function futurePointForBodyAt(idx, time) {
  const trail = futureTrailForBody(idx);
  if (!trail?.points || time == null) return null;
  const points = trail.points;
  let lo = 0;
  let hi = points.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const mt = points[mid].t;
    if (sameFutureTime(mt, time)) return points[mid];
    if (mt < time) lo = mid + 1;
    else hi = mid - 1;
  }
  if (lo < points.length && sameFutureTime(points[lo].t, time)) return points[lo];
  if (hi >= 0 && sameFutureTime(points[hi].t, time)) return points[hi];
  return null;
}

function referencePointForFuture(point) {
  if (props.referenceBodyIdx == null) return null;
  return futurePointForBodyAt(props.referenceBodyIdx, point.t) || currentReferencePoint();
}

function toFutureViewPoint(p) {
  return subtractPoint(subtractPoint(p, referencePointForFuture(p)), focusCenterPoint());
}

function futureLowerBound(points, time) {
  let lo = 0;
  let hi = points.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if ((points[mid].t == null ? -Infinity : points[mid].t) < time) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function futureUpperBound(points, time) {
  let lo = 0;
  let hi = points.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if ((points[mid].t == null ? Infinity : points[mid].t) <= time) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function sampleFutureWindow(points, first, last, maxPoints) {
  const count = last - first + 1;
  if (count <= 0) return [];
  const stride = Math.max(1, Math.ceil(count / Math.max(2, maxPoints || count)));
  const out = [];
  for (let i = first; i <= last; i += stride) out.push(points[i]);
  if (out[out.length - 1] !== points[last]) out.push(points[last]);
  return out;
}

function sampleIndexedPoints(points, maxPoints) {
  if (!points || points.length === 0) return [];
  const limit = Math.max(2, Math.floor(maxPoints || points.length));
  if (points.length <= limit) return points.map((point, index) => ({ point, index }));
  const stride = Math.max(1, Math.ceil((points.length - 1) / Math.max(1, limit - 1)));
  const out = [];
  for (let index = 0; index < points.length; index += stride) out.push({ point: points[index], index });
  const lastIndex = points.length - 1;
  if (out[out.length - 1]?.index !== lastIndex) out.push({ point: points[lastIndex], index: lastIndex });
  return out;
}

function visibleFuturePoints(trail, maxPoints) {
  if (!trail?.points || props.futureHorizon <= 0) return [];
  const points = trail.points;
  if (points.length === 0) return [];
  if (points[0].t == null) return sampleFutureWindow(points, 0, points.length - 1, maxPoints);
  const start = Number(props.simTime) || 0;
  const end = start + props.futureHorizon;
  let first = futureLowerBound(points, start - 1.0e-9);
  let last = futureUpperBound(points, end + 1.0e-9) - 1;
  if (last - first + 1 < 2 && points.length >= 2) {
    const anchor = Math.min(Math.max(first, 1), points.length - 1);
    first = anchor - 1;
    last = anchor;
  }
  return sampleFutureWindow(points, first, last, maxPoints);
}

function visibleFuturePointsForBody(idx, maxPoints) {
  const trail = futureTrailForBody(idx);
  const points = visibleFuturePoints(trail, maxPoints);
  if (points.length === 0) return points;
  const current = currentBodyPoint(idx);
  if (!current) return points;
  const currentTime = Number(props.simTime) || 0;
  const tolerance = Math.max(1, Math.abs(currentTime)) * 1.0e-9;
  const anchor = { t: currentTime, x: current.x, y: current.y, z: current.z };
  return [anchor].concat(points.filter((p) => p.t == null || p.t > currentTime + tolerance));
}

function bodyGroup(meta) {
  const stateBody = props.bodyState[meta.idx] || {};
  const mass = stateBody.m != null ? stateBody.m : (meta.m || 0);
  if (meta.group) return meta.group;
  if (meta.tags?.group) return meta.tags.group;
  if (mass <= 0) return "probe";
  if (mass >= 1e28) return "star";
  if (mass >= 1e22) return "planet";
  if (mass >= 1e18) return "moon";
  return "debris";
}

function currentRadius(body) {
  const mass = body?.m != null ? Math.abs(body.m) : 0;
  if (mass <= 0) return 0.026;
  return Math.min(Math.max(0.02 + Math.log10(mass + 1) * 0.0022, 0.026), 0.065);
}

function getOrbitExtent() {
  if (props.viewExtentOverride != null && props.viewExtentOverride > 0) return props.viewExtentOverride;
  let extent = 1;
  for (const meta of props.bodies) {
    const trail = props.trails[meta.idx] || [];
    sampleIndexedPoints(trail, MAX_EXTENT_SAMPLE_POINTS).forEach(({ point, index }) => {
      const v = toViewPoint(point, trail, index);
      extent = Math.max(extent, Math.abs(v.x), Math.abs(v.y), Math.abs(v.z));
    });
    visibleFuturePointsForBody(meta.idx, 128).forEach((p) => {
      const v = toFutureViewPoint(p);
      extent = Math.max(extent, Math.abs(v.x), Math.abs(v.y), Math.abs(v.z));
    });
    const current = props.bodyState[meta.idx];
    if (current) {
      const v = toViewPoint(point3D(current));
      extent = Math.max(extent, Math.abs(v.x), Math.abs(v.y), Math.abs(v.z));
    }
  }
  return extent;
}

function vec(p) {
  const s = 8 / Math.max(1.0e-30, fitExtent);
  return new THREE.Vector3(p.x * s, p.z * s, -p.y * s);
}

function disposeObject(object) {
  object.traverse((child) => {
    if (child.geometry) child.geometry.dispose();
    if (child.material) {
      if (Array.isArray(child.material)) child.material.forEach((m) => m.dispose());
      else child.material.dispose();
    }
  });
}

function clearGroup(group) {
  while (group.children.length) {
    const child = group.children.pop();
    disposeObject(child);
  }
}

function addLine(group, points, color, opacity = 1, dashed = false, smooth = false) {
  if (!points || points.length < 2) return;
  let vectors = points.map(vec);
  if (smooth && vectors.length >= 4) {
    const curve = new THREE.CatmullRomCurve3(vectors, false, "centripetal", 0.35);
    vectors = curve.getPoints(Math.min(MAX_SMOOTH_RENDER_POINTS, Math.max(24, vectors.length * 2)));
  }
  const geometry = new THREE.BufferGeometry().setFromPoints(vectors);
  const material = dashed
    ? new THREE.LineDashedMaterial({ color, transparent: true, opacity, dashSize: 0.08, gapSize: 0.055 })
    : new THREE.LineBasicMaterial({ color, transparent: true, opacity });
  const line = new THREE.Line(geometry, material);
  if (dashed) line.computeLineDistances();
  group.add(line);
}

function scheduleGridRedraw() {
  if (gridRedrawTimer != null) return;
  gridRedrawTimer = window.setTimeout(() => {
    gridRedrawTimer = null;
    drawGrid();
  }, GRID_REDRAW_INTERVAL_MS);
}

function niceGridStep(rawStep) {
  if (!Number.isFinite(rawStep) || rawStep <= 0) return 1;
  const power = 10 ** Math.floor(Math.log10(rawStep));
  const base = rawStep / power;
  if (base <= 1) return power;
  if (base <= 2) return 2 * power;
  if (base <= 5) return 5 * power;
  return 10 * power;
}

function drawGrid() {
  clearGroup(gridGroup);
  const worldExtent = Math.max(1, fitExtent * Math.max(1, 1 / Math.max(controls?.object.zoom || 1, 1.0e-12)));
  viewportExtent = worldExtent;
  const center = focusCenterPoint();
  const step = niceGridStep(worldExtent / 8);
  const lineExtent = Math.ceil(worldExtent / step) * step;
  const material = new THREE.LineBasicMaterial({ color: 0x8b949e, transparent: true, opacity: 0.18 });
  const axisMaterials = {
    x: new THREE.LineBasicMaterial({ color: 0xf85149, transparent: true, opacity: 0.8 }),
    y: new THREE.LineBasicMaterial({ color: 0x3fb950, transparent: true, opacity: 0.8 }),
    z: new THREE.LineBasicMaterial({ color: 0x58a6ff, transparent: true, opacity: 0.8 }),
  };
  function line(a, b, mat = material) {
    const geometry = new THREE.BufferGeometry().setFromPoints([vec(a), vec(b)]);
    gridGroup.add(new THREE.Line(geometry, mat));
  }
  const x0 = Math.floor((center.x - worldExtent) / step);
  const x1 = Math.ceil((center.x + worldExtent) / step);
  const y0 = Math.floor((center.y - worldExtent) / step);
  const y1 = Math.ceil((center.y + worldExtent) / step);
  for (let yi = y0; yi <= y1; yi += 1) {
    const y = yi * step;
    line({ x: center.x - lineExtent, y, z: center.z }, { x: center.x + lineExtent, y, z: center.z });
  }
  for (let xi = x0; xi <= x1; xi += 1) {
    const x = xi * step;
    line({ x, y: center.y - lineExtent, z: center.z }, { x, y: center.y + lineExtent, z: center.z });
  }
  line({ x: center.x - lineExtent, y: center.y, z: center.z }, { x: center.x + lineExtent, y: center.y, z: center.z }, axisMaterials.x);
  line({ x: center.x, y: center.y - lineExtent, z: center.z }, { x: center.x, y: center.y + lineExtent, z: center.z }, axisMaterials.y);
  line({ x: center.x, y: center.y, z: center.z - lineExtent }, { x: center.x, y: center.y, z: center.z + lineExtent }, axisMaterials.z);
}

function updateHud() {
  const ref = props.referenceBodyIdx == null ? "inertial" : bodyName(props.referenceBodyIdx);
  const focus = props.focusBodyIdx == null ? "none" : bodyName(props.focusBodyIdx);
  let future = props.fmt(props.rawTimeToDisplay(props.futureHorizon), 3);
  if (props.futureAvailableHorizon > 0) future += `/${props.fmt(props.rawTimeToDisplay(props.futureAvailableHorizon), 3)}`;
  future += ` ${props.timeUnit}`;
  future += ` | samples ${props.futureSamples}`;
  if (props.futureDt > 0) future += ` @ ${props.fmt(props.rawTimeToDisplay(props.futureDt), 3)} ${props.timeUnit}`;
  hudText.value =
    `ref ${ref} | focus ${focus} | future ${future} | fit ${props.fmt(props.rawDistanceToDisplay(fitExtent), 3)} ${props.distanceUnit}` +
    ` | view ${props.fmt(props.rawDistanceToDisplay(viewportExtent), 3)} ${props.distanceUnit} | zoom ${props.fmt(camera?.zoom || 1, 3)}x`;
}

function updateScene() {
  if (!scene || !contentGroup || !gridGroup) return;
  fitExtent = getOrbitExtent();
  clearGroup(contentGroup);
  drawGrid();

  for (const meta of props.bodies) {
    const group = bodyGroup(meta);
    const color = new THREE.Color(props.colors[group] || "#8b949e");
    const trail = props.trails[meta.idx] || [];
    if (trail.length >= 2) {
      const sampledTrail = sampleIndexedPoints(trail, MAX_HISTORY_RENDER_POINTS);
      addLine(contentGroup, sampledTrail.map(({ point, index }) => toViewPoint(point, trail, index)), color, 0.46);
    }
    const futurePoints = visibleFuturePointsForBody(meta.idx, Math.max(8, Math.min(props.futureSamples, MAX_FUTURE_RENDER_POINTS)));
    if (futurePoints.length >= 2) {
      addLine(contentGroup, futurePoints.map(toFutureViewPoint), color, 0.78, true, props.futureSmooth);
    }
    const current = props.bodyState[meta.idx] ? point3D(props.bodyState[meta.idx]) : trail[trail.length - 1];
    if (current) {
      const geometry = new THREE.SphereGeometry(currentRadius(props.bodyState[meta.idx] || meta), 16, 12);
      const material = new THREE.MeshBasicMaterial({ color });
      const mesh = new THREE.Mesh(geometry, material);
      mesh.position.copy(vec(toViewPoint(current)));
      contentGroup.add(mesh);
    }
  }
  updateHud();
}

function resize() {
  if (!root.value || !renderer || !camera) return;
  const rect = root.value.getBoundingClientRect();
  const width = Math.max(1, rect.width);
  const height = Math.max(1, rect.height);
  renderer.setSize(width, height, false);
  const aspect = width / height;
  const view = 10;
  camera.left = -view * aspect;
  camera.right = view * aspect;
  camera.top = view;
  camera.bottom = -view;
  camera.updateProjectionMatrix();
}

function animate() {
  animationId = requestAnimationFrame(animate);
  controls?.update();
  updateHud();
  renderer?.render(scene, camera);
}

function fitAll() {
  if (!camera || !controls) return;
  controls.reset();
  camera.position.set(8, 7, 8);
  camera.zoom = 1;
  camera.updateProjectionMatrix();
  controls.target.set(0, 0, 0);
  controls.update();
}

function setProjection(proj) {
  if (!camera || !controls) return;
  if (proj === "xz") camera.position.set(0, 12, 0.0001);
  else if (proj === "yz") camera.position.set(12, 0, 0.0001);
  else camera.position.set(0, 0.0001, 12);
  camera.zoom = 1.15;
  camera.updateProjectionMatrix();
  controls.target.set(0, 0, 0);
  controls.update();
}

defineExpose({ fitAll, setProjection, updateScene });

onMounted(async () => {
  await nextTick();
  scene = new THREE.Scene();
  scene.background = new THREE.Color(0x05080d);
  contentGroup = new THREE.Group();
  gridGroup = new THREE.Group();
  scene.add(gridGroup);
  scene.add(contentGroup);

  const rect = root.value.getBoundingClientRect();
  const aspect = Math.max(1, rect.width) / Math.max(1, rect.height);
  camera = new THREE.OrthographicCamera(-10 * aspect, 10 * aspect, 10, -10, 0.001, 1000);
  camera.position.set(8, 7, 8);
  camera.up.set(0, 1, 0);

  renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  root.value.appendChild(renderer.domElement);

  controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.enablePan = true;
  controls.zoomSpeed = 1.1;
  controls.addEventListener("change", () => {
    scheduleGridRedraw();
    updateHud();
  });

  resizeObserver = new ResizeObserver(() => resize());
  resizeObserver.observe(root.value);
  resize();
  updateScene();
  animate();
  emit("ready");
});

onBeforeUnmount(() => {
  if (animationId) cancelAnimationFrame(animationId);
  if (gridRedrawTimer != null) window.clearTimeout(gridRedrawTimer);
  resizeObserver?.disconnect();
  controls?.dispose();
  if (contentGroup) clearGroup(contentGroup);
  if (gridGroup) clearGroup(gridGroup);
  renderer?.dispose();
  renderer?.domElement?.remove();
});

watch(() => props.sceneVersion, () => updateScene());
watch(() => [props.focusBodyIdx, props.referenceBodyIdx, props.futureHorizon, props.futureSamples, props.futureSmooth], () => updateScene());
</script>
