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
  viewerFrame: { type: Object, default: null },
  futureHorizon: { type: Number, default: 0 },
  futureSamples: { type: Number, default: 720 },
  futureAvailableHorizon: { type: Number, default: 0 },
  futureDt: { type: Number, default: 0 },
  sceneVersion: { type: Number, default: 0 },
  colors: { type: Object, required: true },
  distanceUnit: { type: String, default: "km" },
  timeUnit: { type: String, default: "s" },
  rawDistanceToDisplay: { type: Function, required: true },
  rawTimeToDisplay: { type: Function, required: true },
  fmt: { type: Function, required: true },
  cameraState: { type: Object, default: null },
});

const emit = defineEmits(["ready", "camera-change"]);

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
let sphereGeometry = null;
let fitExtent = 1;
let viewportExtent = 1;
let gridRedrawTimer = null;
let applyingCameraState = false;
let lastCameraEmitAt = 0;
let cameraEmitTimer = null;

const bodyMeshes = new Map();
const historyLines = new Map();
const futureLines = new Map();
const materialCache = new Map();
const GRID_REDRAW_INTERVAL_MS = 90;
const CAMERA_EMIT_INTERVAL_MS = 80;

function colorForGroup(group) {
  return props.colors[group] || props.colors.unknown || "#8b949e";
}

function materialKey(kind, group, opacity) {
  return `${kind}:${group}:${opacity}`;
}

function getMaterial(kind, group, opacity = 1) {
  const key = materialKey(kind, group, opacity);
  if (materialCache.has(key)) return materialCache.get(key);
  const params = { color: new THREE.Color(colorForGroup(group)), transparent: opacity < 1, opacity };
  const material = kind === "mesh" ? new THREE.MeshBasicMaterial(params) : new THREE.LineBasicMaterial(params);
  materialCache.set(key, material);
  return material;
}

function removeMissing(map, liveKeys) {
  for (const [key, object] of map.entries()) {
    if (liveKeys.has(key)) continue;
    object.geometry?.dispose();
    contentGroup?.remove(object);
    map.delete(key);
  }
}

function ensureBodyMesh(key, group) {
  let mesh = bodyMeshes.get(key);
  const material = getMaterial("mesh", group, 1);
  if (!mesh) {
    mesh = new THREE.Mesh(sphereGeometry, material);
    bodyMeshes.set(key, mesh);
    contentGroup.add(mesh);
  } else if (mesh.material !== material) {
    mesh.material = material;
  }
  return mesh;
}

function ensureLine(map, key, group, opacity) {
  let line = map.get(key);
  const material = getMaterial("line", group, opacity);
  if (!line) {
    const geometry = new THREE.BufferGeometry();
    line = new THREE.Line(geometry, material);
    map.set(key, line);
    contentGroup.add(line);
  } else if (line.material !== material) {
    line.material = material;
  }
  return line;
}

function updateLine(line, points) {
  const attribute = new THREE.BufferAttribute(points, 3);
  line.geometry.setAttribute("position", attribute);
  line.geometry.setDrawRange(0, points.length / 3);
  line.geometry.computeBoundingSphere();
}

function updateBodyMeshes(frame) {
  const live = new Set();
  const positions = frame.bodyPositions;
  const radii = frame.bodyRadii;
  for (let i = 0; i < frame.bodyIdx.length; i += 1) {
    const key = String(frame.bodyIdx[i]);
    live.add(key);
    const mesh = ensureBodyMesh(key, frame.bodyGroups[i]);
    mesh.position.set(positions[i * 3], positions[i * 3 + 1], positions[i * 3 + 2]);
    const radius = Math.max(0, Number.isFinite(Number(radii[i])) ? Number(radii[i]) : 0);
    mesh.scale.setScalar(radius);
    mesh.visible = radius > 0;
  }
  removeMissing(bodyMeshes, live);
}

function updateLineMap(map, segments, opacity) {
  const live = new Set();
  for (const segment of segments || []) {
    const key = String(segment.idx);
    live.add(key);
    const line = ensureLine(map, key, segment.group, opacity);
    updateLine(line, segment.points);
    line.visible = segment.points.length >= 6;
  }
  removeMissing(map, live);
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

function disposeGroupChildren(group) {
  while (group.children.length) {
    const child = group.children.pop();
    child.geometry?.dispose();
    if (child.material) {
      if (Array.isArray(child.material)) child.material.forEach((material) => material.dispose());
      else child.material.dispose();
    }
  }
}

function drawGrid() {
  if (!gridGroup) return;
  disposeGroupChildren(gridGroup);
  const zoom = Math.max(controls?.object.zoom || 1, 1.0e-12);
  const rawExtent = Math.max(1, fitExtent * Math.max(1, 1 / zoom));
  viewportExtent = rawExtent;
  const scale = 8 / Math.max(1.0e-30, fitExtent);
  const step = niceGridStep(rawExtent / 8);
  const lineExtent = Math.ceil(rawExtent / step) * step;
  const material = new THREE.LineBasicMaterial({ color: 0x8b949e, transparent: true, opacity: 0.18 });
  const axisMaterials = {
    x: new THREE.LineBasicMaterial({ color: 0xf85149, transparent: true, opacity: 0.8 }),
    y: new THREE.LineBasicMaterial({ color: 0x3fb950, transparent: true, opacity: 0.8 }),
    z: new THREE.LineBasicMaterial({ color: 0x58a6ff, transparent: true, opacity: 0.8 }),
  };
  const rawVec = (x, y, z) => new THREE.Vector3(x * scale, z * scale, -y * scale);
  const addLine = (a, b, mat = material) => {
    const geometry = new THREE.BufferGeometry().setFromPoints([a, b]);
    gridGroup.add(new THREE.Line(geometry, mat));
  };
  const start = Math.floor(-rawExtent / step);
  const end = Math.ceil(rawExtent / step);
  for (let i = start; i <= end; i += 1) {
    const v = i * step;
    addLine(rawVec(-lineExtent, v, 0), rawVec(lineExtent, v, 0));
    addLine(rawVec(v, -lineExtent, 0), rawVec(v, lineExtent, 0));
  }
  addLine(rawVec(-lineExtent, 0, 0), rawVec(lineExtent, 0, 0), axisMaterials.x);
  addLine(rawVec(0, -lineExtent, 0), rawVec(0, lineExtent, 0), axisMaterials.y);
  addLine(rawVec(0, 0, -lineExtent), rawVec(0, 0, lineExtent), axisMaterials.z);
}

function scheduleGridRedraw() {
  if (gridRedrawTimer != null) return;
  gridRedrawTimer = window.setTimeout(() => {
    gridRedrawTimer = null;
    drawGrid();
  }, GRID_REDRAW_INTERVAL_MS);
}

function updateHud() {
  const frame = props.viewerFrame || {};
  let future = props.fmt(props.rawTimeToDisplay(props.futureHorizon), 3);
  const available = Number(frame.futureAvailableHorizon || props.futureAvailableHorizon || 0);
  if (available > 0) future += `/${props.fmt(props.rawTimeToDisplay(available), 3)}`;
  future += ` ${props.timeUnit}`;
  future += ` | samples ${props.futureSamples}`;
  const futureDt = Number(frame.futureDt || props.futureDt || 0);
  if (futureDt > 0) future += ` @ ${props.fmt(props.rawTimeToDisplay(futureDt), 3)} ${props.timeUnit}`;
  hudText.value =
    `ref ${frame.refName || "inertial"} | focus ${frame.focusName || "none"} | future ${future}` +
    ` | fit ${props.fmt(props.rawDistanceToDisplay(fitExtent), 3)} ${props.distanceUnit}` +
    ` | view ${props.fmt(props.rawDistanceToDisplay(viewportExtent), 3)} ${props.distanceUnit}` +
    ` | zoom ${props.fmt(camera?.zoom || 1, 3)}x`;
}

function currentCameraState() {
  if (!camera || !controls) return null;
  return {
    position: camera.position.toArray(),
    target: controls.target.toArray(),
    zoom: camera.zoom,
    up: camera.up.toArray(),
  };
}

function emitCameraChange(force = false) {
  if (applyingCameraState) return;
  const post = () => {
    cameraEmitTimer = null;
    lastCameraEmitAt = Date.now();
    const next = currentCameraState();
    if (next) emit("camera-change", next);
  };
  if (force || Date.now() - lastCameraEmitAt >= CAMERA_EMIT_INTERVAL_MS) {
    if (cameraEmitTimer != null) {
      window.clearTimeout(cameraEmitTimer);
      cameraEmitTimer = null;
    }
    post();
  } else if (cameraEmitTimer == null) {
    cameraEmitTimer = window.setTimeout(post, CAMERA_EMIT_INTERVAL_MS);
  }
}

function applyCameraState(next) {
  if (!next || !camera || !controls) return;
  const position = Array.isArray(next.position) ? next.position : null;
  const target = Array.isArray(next.target) ? next.target : null;
  const up = Array.isArray(next.up) ? next.up : null;
  applyingCameraState = true;
  try {
    if (position && position.length >= 3) camera.position.fromArray(position);
    if (target && target.length >= 3) controls.target.fromArray(target);
    if (up && up.length >= 3) camera.up.fromArray(up);
    if (Number.isFinite(Number(next.zoom)) && Number(next.zoom) > 0) camera.zoom = Number(next.zoom);
    camera.updateProjectionMatrix();
    controls.update();
    scheduleGridRedraw();
    updateHud();
  } finally {
    applyingCameraState = false;
  }
}

function applyFrame(frame) {
  if (!frame || !contentGroup || !gridGroup) return;
  fitExtent = Math.max(1, Number(frame.fitExtent) || 1);
  updateBodyMeshes(frame);
  updateLineMap(historyLines, frame.historySegments, 0.46);
  updateLineMap(futureLines, frame.futureSegments, 0.78);
  drawGrid();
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
  emitCameraChange(true);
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
  emitCameraChange(true);
}

defineExpose({ fitAll, setProjection, updateScene: () => applyFrame(props.viewerFrame) });

onMounted(async () => {
  await nextTick();
  scene = new THREE.Scene();
  scene.background = new THREE.Color(0x05080d);
  contentGroup = new THREE.Group();
  gridGroup = new THREE.Group();
  scene.add(gridGroup);
  scene.add(contentGroup);
  sphereGeometry = new THREE.SphereGeometry(1, 12, 8);

  const rect = root.value.getBoundingClientRect();
  const aspect = Math.max(1, rect.width) / Math.max(1, rect.height);
  camera = new THREE.OrthographicCamera(-10 * aspect, 10 * aspect, 10, -10, 0.001, 1000);
  camera.position.set(8, 7, 8);
  camera.up.set(0, 1, 0);

  renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
  root.value.appendChild(renderer.domElement);

  controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.enablePan = true;
  controls.zoomSpeed = 1.1;
  controls.addEventListener("change", () => {
    scheduleGridRedraw();
    updateHud();
    emitCameraChange(false);
  });

  resizeObserver = new ResizeObserver(() => resize());
  resizeObserver.observe(root.value);
  resize();
  applyFrame(props.viewerFrame);
  applyCameraState(props.cameraState);
  animate();
  emit("ready");
});

onBeforeUnmount(() => {
  if (animationId) cancelAnimationFrame(animationId);
  if (gridRedrawTimer != null) window.clearTimeout(gridRedrawTimer);
  if (cameraEmitTimer != null) window.clearTimeout(cameraEmitTimer);
  resizeObserver?.disconnect();
  controls?.dispose();
  disposeGroupChildren(gridGroup);
  for (const object of [...bodyMeshes.values(), ...historyLines.values(), ...futureLines.values()]) {
    object.geometry?.dispose();
  }
  bodyMeshes.clear();
  historyLines.clear();
  futureLines.clear();
  for (const material of materialCache.values()) material.dispose();
  materialCache.clear();
  sphereGeometry?.dispose();
  renderer?.dispose();
  renderer?.domElement?.remove();
});

watch(() => props.viewerFrame, (frame) => applyFrame(frame));
watch(() => props.sceneVersion, () => applyFrame(props.viewerFrame));
watch(() => [props.distanceUnit, props.timeUnit, props.futureHorizon, props.futureSamples, props.futureAvailableHorizon, props.futureDt], () => updateHud());
watch(() => props.cameraState, (next) => applyCameraState(next));
</script>
