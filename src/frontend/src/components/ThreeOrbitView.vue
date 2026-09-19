<template>
  <div ref="root" class="three-viewer" data-testid="three-viewer">
    <div class="orbit-hud" :title="hudText">
      <span v-for="(item, index) in hudItems" :key="index">{{ item }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { createManeuverOverlay } from "../domain/maneuverOverlay";
import { toSceneAxes, fromSceneAxes } from "../domain/viewCoordinates";
import type { ManeuverInteractionPort } from "../types/maneuvers";
import { ORBIT_VISUAL_THEME } from "../domain/visualTheme";
import type { CameraState, Projection, TrailSegment, ViewerFrame, VisualMetadata } from "../types/dashboard";

interface Props {
  maneuverPort?: ManeuverInteractionPort;
  viewerFrame?: ViewerFrame | null;
  futureHorizon?: number;
  futureSamples?: number;
  futureAvailableHorizon?: number;
  futureDt?: number;
  colors: Record<string, string>;
  distanceUnit?: string;
  timeUnit?: string;
  rawDistanceToDisplay: (value: unknown) => number;
  rawTimeToDisplay: (value: unknown) => number;
  fmt: (value: unknown, digits?: number) => string;
  cameraState?: CameraState | null;
  projection?: Projection;
  overlayActive?: boolean;
  controlsEnabled?: boolean;
}

const props = withDefaults(defineProps<Props>(), {
  viewerFrame: null,
  futureHorizon: 0,
  futureSamples: 720,
  futureAvailableHorizon: 0,
  futureDt: 0,
  distanceUnit: "km",
  timeUnit: "s",
  cameraState: null,
  projection: "xy",
  overlayActive: false,
  controlsEnabled: true,
});
const emit = defineEmits<{
  (event: "maneuver-error", error: string): void;
  (event: "ready"): void;
  (event: "camera-change", state: CameraState): void;
}>();

const root = ref<HTMLDivElement | null>(null);
const hudText = ref("");
const hudItems = computed(() => hudText.value.split(" | ").filter(Boolean));
let renderer: THREE.WebGLRenderer | null = null;
let scene: THREE.Scene | null = null;
let camera: THREE.OrthographicCamera | null = null;
let controls: OrbitControls | null = null;
let maneuverOverlay: ReturnType<typeof createManeuverOverlay> | null = null;
let maneuverDragging = false;
let animationId = 0;
let resizeObserver: ResizeObserver | null = null;
let contentGroup: THREE.Group | null = null;
let gridGroup: THREE.Group | null = null;
let fitExtent = 1;
let frameScale = 1;
let gridRedrawTimer: number | null = null;
let gridSignature = "";
let applyingCameraState = false;
let currentProjection: Projection = "xy";
let lastCameraEmitAt = 0;
let cameraEmitTimer: number | null = null;
let lastAppliedFrame: ViewerFrame | null = null;
let applyCount = 0;

const bodyMeshes = new Map<string, THREE.Mesh>();
const previewMeshes = new Map<string, THREE.Mesh>();
const historyLines = new Map<string, THREE.Line>();
const futureLines = new Map<string, THREE.Line>();
const maneuverLines = new Map<string, THREE.Line>();
const materialCache = new Map<string, THREE.MeshBasicMaterial | THREE.LineBasicMaterial>();
const geometryCache = new Map<string, THREE.BufferGeometry>();
const GRID_REDRAW_INTERVAL_MS = 90;
const CAMERA_EMIT_INTERVAL_MS = 80;
const VIEW_UP = new THREE.Vector3(0, 1, 0);
const AXIS_VECTORS: Record<string, THREE.Vector3> = {
  "+x": new THREE.Vector3(1, 0, 0),
  "-x": new THREE.Vector3(-1, 0, 0),
  "+y": new THREE.Vector3(0, 1, 0),
  "-y": new THREE.Vector3(0, -1, 0),
  "+z": new THREE.Vector3(0, 0, 1),
  "-z": new THREE.Vector3(0, 0, -1),
};

function colorForGroup(group: string): string {
  return props.colors[group] || props.colors.unknown || ORBIT_VISUAL_THEME.unknown;
}

function getMaterial(kind: "mesh" | "preview" | "line" | "maneuver", group: string, opacity = 1): THREE.MeshBasicMaterial | THREE.LineBasicMaterial {
  const key = `${kind}:${group}:${opacity}`;
  const cached = materialCache.get(key);
  if (cached) return cached;
  const params: THREE.MeshBasicMaterialParameters = {
    color: new THREE.Color(kind === "maneuver" ? ORBIT_VISUAL_THEME.maneuver : colorForGroup(group)),
    transparent: opacity < 1,
    opacity,
    depthWrite: kind !== "preview",
  };
  const material = kind === "mesh" || kind === "preview" ? new THREE.MeshBasicMaterial(params) : new THREE.LineBasicMaterial(params);
  materialCache.set(key, material);
  return material;
}

function removeMissing<T extends THREE.Object3D>(map: Map<string, T>, liveKeys: Set<string>, disposeGeometry = true): void {
  for (const [key, object] of map) {
    if (liveKeys.has(key)) continue;
    if (disposeGeometry && "geometry" in object && object.geometry instanceof THREE.BufferGeometry) object.geometry.dispose();
    contentGroup?.remove(object);
    map.delete(key);
  }
}

function getGeometry(visual: VisualMetadata | null): THREE.BufferGeometry {
  const key = String(visual?.geometry || "sphere");
  const cached = geometryCache.get(key);
  if (cached) return cached;
  let geometry: THREE.BufferGeometry;
  if (key === "box") geometry = new THREE.BoxGeometry(1, 1, 1);
  else if (key === "cone") geometry = new THREE.ConeGeometry(1, 1, 20);
  else if (key === "cylinder" || key === "disk") geometry = new THREE.CylinderGeometry(1, 1, 1, 24);
  else if (key === "capsule") geometry = new THREE.CapsuleGeometry(1, 1, 12, 24);
  else geometry = new THREE.SphereGeometry(1, 12, 8);
  if (["cone", "cylinder", "capsule", "disk"].includes(key)) geometry.rotateX(Math.PI / 2);
  geometryCache.set(key, geometry);
  return geometry;
}

function localForwardAxis(visual: VisualMetadata | null): THREE.Vector3 {
  const axis = String(visual?.orientation?.forward_axis || visual?.orientation?.forwardAxis || "").toLowerCase();
  return AXIS_VECTORS[axis] || (visual?.geometry === "cone" ? AXIS_VECTORS["-z"]! : AXIS_VECTORS["+z"]!);
}

function ensureBodyMesh(key: string, group: string, visual: VisualMetadata | null, preview = false): THREE.Mesh {
  const map = preview ? previewMeshes : bodyMeshes;
  const kind = preview ? "preview" : "mesh";
  const material = getMaterial(kind, group, preview ? 0.46 : 1) as THREE.MeshBasicMaterial;
  const geometry = getGeometry(visual);
  let mesh = map.get(key);
  if (!mesh) {
    mesh = new THREE.Mesh(geometry, material);
    if (preview) mesh.renderOrder = 4;
    map.set(key, mesh);
    contentGroup?.add(mesh);
  } else {
    if (mesh.material !== material) mesh.material = material;
    if (mesh.geometry !== geometry) mesh.geometry = geometry;
  }
  return mesh;
}

function visualDimensions(visual: VisualMetadata | null, fallbackRadius: number): { radius: number; width: number; height: number; depth: number; thickness: number } {
  const dimensions = visual?.dimensions || {};
  const radius = Math.max(0, Number(dimensions.radius ?? fallbackRadius) || 0);
  return {
    radius,
    width: Math.max(0, Number(dimensions.width ?? radius * 2) || 0),
    height: Math.max(0, Number(dimensions.height ?? radius * 2) || 0),
    depth: Math.max(0, Number(dimensions.depth ?? radius * 2) || 0),
    thickness: Math.max(0, Number(dimensions.thickness ?? radius * 0.2) || 0),
  };
}

function applyVisualScale(mesh: THREE.Mesh, visual: VisualMetadata | null, scale: number, fallbackRadius: number): void {
  const kind = visual?.geometry || "sphere";
  const dimensions = visualDimensions(visual, fallbackRadius);
  if (kind === "box") mesh.scale.set(dimensions.width * scale, dimensions.height * scale, dimensions.depth * scale);
  else if (["cone", "cylinder", "capsule"].includes(kind)) mesh.scale.set(dimensions.radius * scale, dimensions.radius * scale, dimensions.height * scale);
  else if (kind === "disk") mesh.scale.set(dimensions.radius * scale, dimensions.radius * scale, dimensions.thickness * scale);
  else mesh.scale.setScalar(dimensions.radius * scale);
}

function vecFromArray(array: ArrayLike<number> | undefined, offset: number): THREE.Vector3 {
  return new THREE.Vector3(Number(array?.[offset]) || 0, Number(array?.[offset + 1]) || 0, Number(array?.[offset + 2]) || 0);
}

function validDirection(vector: THREE.Vector3): boolean {
  return Number.isFinite(vector.x) && Number.isFinite(vector.y) && Number.isFinite(vector.z) && vector.lengthSq() > 1.0e-18;
}

function applyVisualOrientation(mesh: THREE.Mesh, visual: VisualMetadata | null, velocity: THREE.Vector3, relativePosition: THREE.Vector3): void {
  const orientation = visual?.orientation || {};
  const mode = String(orientation.mode || "velocity");
  mesh.quaternion.identity();
  if (mode === "euler") {
    mesh.quaternion.setFromEuler(new THREE.Euler(
      THREE.MathUtils.degToRad(Number(orientation.pitch) || 0),
      THREE.MathUtils.degToRad(Number(orientation.yaw) || 0),
      THREE.MathUtils.degToRad(Number(orientation.roll) || 0),
      "YXZ",
    ));
    return;
  }
  let direction: THREE.Vector3;
  if (mode === "orbit_normal" || mode === "orbit_normal_reverse") {
    direction = relativePosition.clone().cross(velocity);
    if (mode === "orbit_normal_reverse") direction.multiplyScalar(-1);
  } else {
    direction = velocity.clone();
    if (mode === "velocity_reverse") direction.multiplyScalar(-1);
  }
  if (!validDirection(direction)) return;
  direction.normalize();
  mesh.quaternion.setFromUnitVectors(localForwardAxis(visual), direction);
  if (Math.abs(direction.dot(VIEW_UP)) < 0.98) mesh.up.copy(VIEW_UP);
}

function ensureLine(map: Map<string, THREE.Line>, key: string, group: string, opacity: number, maneuver = false): THREE.Line {
  const material = getMaterial(maneuver ? "maneuver" : "line", group, opacity) as THREE.LineBasicMaterial;
  let line = map.get(key);
  if (!line) {
    line = new THREE.Line(new THREE.BufferGeometry(), material);
    map.set(key, line);
    contentGroup?.add(line);
  } else if (line.material !== material) line.material = material;
  return line;
}

function updateLine(line: THREE.Line, points: Float32Array): void {
  const count = points.length / 3;
  let geometry = line.geometry;
  let position = geometry.getAttribute("position") as THREE.BufferAttribute | undefined;
  if (!position || position.count < count) {
    // Three disposes attributes attached to a geometry, not attributes that
    // were replaced earlier. Dispose before growing so the old GPU buffer and
    // VAO are released; reuse capacity for ordinary updates and shorter trails.
    geometry.dispose();
    geometry = new THREE.BufferGeometry();
    const capacity = 2 ** Math.ceil(Math.log2(Math.max(2, count)));
    position = new THREE.BufferAttribute(new Float32Array(capacity * 3), 3);
    position.setUsage(THREE.DynamicDrawUsage);
    geometry.setAttribute("position", position);
    line.geometry = geometry;
  }
  position.set(points);
  position.clearUpdateRanges();
  if (points.length) position.addUpdateRange(0, points.length);
  position.needsUpdate = true;
  geometry.setDrawRange(0, count);
  // Bounding only the live prefix excludes unused/stale capacity after a trim.
  geometry.boundingBox ??= new THREE.Box3();
  geometry.boundingSphere ??= new THREE.Sphere();
  geometry.boundingBox.setFromArray(points).getBoundingSphere(geometry.boundingSphere);
}

function updateMeshes(frame: ViewerFrame, preview: boolean): void {
  const idxs = preview ? frame.previewBodyIdx : frame.bodyIdx;
  const positions = preview ? frame.previewBodyPositions : frame.bodyPositions;
  const radii = preview ? frame.previewBodyRadii : frame.bodyRadii;
  const velocities = preview ? frame.previewBodyVelocities : frame.bodyVelocities;
  const relativePositions = preview ? frame.previewBodyRelativePositions : frame.bodyRelativePositions;
  const visuals = preview ? frame.previewBodyVisuals : frame.bodyVisuals;
  const groups = preview ? frame.previewBodyGroups : frame.bodyGroups;
  const live = new Set<string>();
  const scale = Math.max(0, Number(frame.scale) || 0);
  for (let index = 0; index < idxs.length; index += 1) {
    const key = String(idxs[index]);
    live.add(key);
    const visual = visuals[index] || null;
    const mesh = ensureBodyMesh(key, groups[index] || "unknown", visual, preview);
    mesh.position.set(positions[index * 3] || 0, positions[index * 3 + 1] || 0, positions[index * 3 + 2] || 0);
    const radius = Math.max(0, Number(radii[index]) || 0);
    applyVisualScale(mesh, visual, scale || 1, scale > 0 ? radius / scale : radius);
    applyVisualOrientation(mesh, visual, vecFromArray(velocities, index * 3), vecFromArray(relativePositions, index * 3));
    mesh.visible = mesh.scale.x > 0 && mesh.scale.y > 0 && mesh.scale.z > 0;
  }
  removeMissing(preview ? previewMeshes : bodyMeshes, live, false);
}

function updateLineMap(map: Map<string, THREE.Line>, segments: TrailSegment[], opacity: number, maneuver = false): void {
  const live = new Set<string>();
  for (const segment of segments || []) {
    const key = String(segment.idx);
    live.add(key);
    const line = ensureLine(map, key, maneuver ? "maneuver" : segment.group, opacity, maneuver);
    updateLine(line, segment.points);
    line.visible = segment.points.length >= 6;
  }
  removeMissing(map, live);
}

function niceGridStep(rawStep: number): number {
  if (!Number.isFinite(rawStep) || rawStep <= 0) return 1;
  const power = 10 ** Math.floor(Math.log10(rawStep));
  const base = rawStep / power;
  return (base <= 1 ? 1 : base <= 2 ? 2 : base <= 5 ? 5 : 10) * power;
}

function disposeGroupChildren(group: THREE.Group | null): void {
  if (!group) return;
  while (group.children.length) {
    const child = group.children.pop();
    if (!child) continue;
    const geometry = "geometry" in child && child.geometry instanceof THREE.BufferGeometry ? child.geometry : null;
    geometry?.dispose();
    if ("material" in child) {
      const material = child.material as THREE.Material | THREE.Material[];
      if (Array.isArray(material)) material.forEach((item) => item.dispose());
      else material?.dispose();
    }
  }
}

function visibleRawDimensions(): { width: number; height: number } {
  if (!camera) return { width: fitExtent * 2, height: fitExtent * 2 };
  const zoom = Math.max(camera.zoom, 1.0e-12);
  const scale = Math.max(frameScale, 1.0e-30);
  return {
    width: Math.abs(camera.right - camera.left) / zoom / scale,
    height: Math.abs(camera.top - camera.bottom) / zoom / scale,
  };
}

function drawGrid(): void {
  if (!gridGroup || !controls) return;
  const visible = visibleRawDimensions();
  const step = niceGridStep(Math.max(visible.width, visible.height) / 8);
  const radius = Math.hypot(visible.width, visible.height) / 2 + step * 2;
  const scale = Math.max(frameScale, 1.0e-30);
  const target = fromSceneAxes([controls.target.x,controls.target.y,controls.target.z]);
  const centerX = (currentProjection === "yz" ? target[1] : target[0]) / scale;
  const centerY = (currentProjection === "xy" ? target[1] : target[2]) / scale;
  const startX = Math.floor((centerX - radius) / step);
  const endX = Math.ceil((centerX + radius) / step);
  const startY = Math.floor((centerY - radius) / step);
  const endY = Math.ceil((centerY + radius) / step);
  const nextSignature = [currentProjection, frameScale.toPrecision(8), step.toPrecision(8), startX, endX, startY, endY].join(":");
  if (nextSignature === gridSignature) return;
  gridSignature = nextSignature;
  disposeGroupChildren(gridGroup);
  const material = new THREE.LineBasicMaterial({ color: ORBIT_VISUAL_THEME.grid, transparent: true, opacity: 0.24 });
  const axisColors = ORBIT_VISUAL_THEME.axes;
  const projectionAxes = currentProjection === "xy" ? ["x", "y"] as const
    : currentProjection === "yz" ? ["y", "z"] as const
      : ["x", "z"] as const;
  const firstAxis = new THREE.LineBasicMaterial({ color: axisColors[projectionAxes[0]], transparent: true, opacity: 0.5 });
  const secondAxis = new THREE.LineBasicMaterial({ color: axisColors[projectionAxes[1]], transparent: true, opacity: 0.5 });
  if (root.value) root.value.dataset.gridAxes = projectionAxes.join("");
  const toScene = (x: number, y: number): THREE.Vector3 => {
    const point: [number,number,number] = currentProjection === "xy" ? [x,y,0] : currentProjection === "yz" ? [0,x,y] : [x,0,y];
    return new THREE.Vector3(...toSceneAxes(point)).multiplyScalar(frameScale);
  };
  const addLine = (start: THREE.Vector3, end: THREE.Vector3, lineMaterial: THREE.LineBasicMaterial = material): void => {
    gridGroup?.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints([start, end]), lineMaterial));
  };
  const minX = startX * step;
  const maxX = endX * step;
  const minY = startY * step;
  const maxY = endY * step;
  for (let x = startX; x <= endX; x += 1) addLine(toScene(x * step, minY), toScene(x * step, maxY), x === 0 ? secondAxis : material);
  for (let y = startY; y <= endY; y += 1) addLine(toScene(minX, y * step), toScene(maxX, y * step), y === 0 ? firstAxis : material);
}

function scheduleGridRedraw(): void {
  if (gridRedrawTimer != null) return;
  gridRedrawTimer = window.setTimeout(() => {
    gridRedrawTimer = null;
    drawGrid();
  }, GRID_REDRAW_INTERVAL_MS);
}

function updateHud(): void {
  const frame = props.viewerFrame;
  let future = props.fmt(props.rawTimeToDisplay(props.futureHorizon), 3);
  const available = Number(frame?.futureAvailableHorizon || props.futureAvailableHorizon || 0);
  if (available > 0) future += `/${props.fmt(props.rawTimeToDisplay(available), 3)}`;
  future += ` ${props.timeUnit} | samples ${props.futureSamples}`;
  const futureDt = Number(frame?.futureDt || props.futureDt || 0);
  if (futureDt > 0) future += ` @ ${props.fmt(props.rawTimeToDisplay(futureDt), 3)} ${props.timeUnit}`;
  const visible = visibleRawDimensions();
  const next = `ref ${frame?.refName || "inertial"} | focus ${frame?.focusName || "none"} | future ${future}`
    + ` | fit ${props.fmt(props.rawDistanceToDisplay(fitExtent), 3)} ${props.distanceUnit}`
    + ` | view ${props.fmt(props.rawDistanceToDisplay(visible.width), 3)}×${props.fmt(props.rawDistanceToDisplay(visible.height), 3)} ${props.distanceUnit}`
    + ` | zoom ${props.fmt(camera?.zoom || 1, 3)}x`;
  if (hudText.value !== next) hudText.value = next;
}

function currentCameraState(): CameraState | null {
  if (!camera || !controls) return null;
  return { position: camera.position.toArray(), target: controls.target.toArray(), zoom: camera.zoom, up: camera.up.toArray() };
}

function emitCameraChange(force = false): void {
  if (applyingCameraState) return;
  const post = (): void => {
    cameraEmitTimer = null;
    lastCameraEmitAt = Date.now();
    const state = currentCameraState();
    if (state) emit("camera-change", state);
  };
  if (force || Date.now() - lastCameraEmitAt >= CAMERA_EMIT_INTERVAL_MS) {
    if (cameraEmitTimer != null) window.clearTimeout(cameraEmitTimer);
    post();
  } else if (cameraEmitTimer == null) cameraEmitTimer = window.setTimeout(post, CAMERA_EMIT_INTERVAL_MS);
}

function applyCameraState(next: CameraState | null): void {
  if (!next || !camera || !controls) return;
  applyingCameraState = true;
  try {
    if (next.position.length >= 3) camera.position.fromArray(next.position);
    if (next.target.length >= 3) controls.target.fromArray(next.target);
    if (next.up.length >= 3) camera.up.fromArray(next.up);
    if (Number.isFinite(next.zoom) && next.zoom > 0) camera.zoom = next.zoom;
    camera.updateProjectionMatrix();
    controls.update();
    scheduleGridRedraw();
    updateHud();
  } finally {
    applyingCameraState = false;
  }
}

function applyFrame(frame: ViewerFrame | null, force = false): void {
  if (!frame || !contentGroup || !gridGroup || (!force && frame === lastAppliedFrame)) return;
  lastAppliedFrame = frame;
  applyCount += 1;
  if (root.value) {
    root.value.dataset.frameVersion = String(frame.version);
    root.value.dataset.applyCount = String(applyCount);
  }
  fitExtent = Math.max(1, Number(frame.fitExtent) || 1);
  frameScale = Math.max(1.0e-30, Number(frame.scale) || 1);
  updateMeshes(frame, false);
  updateMeshes(frame, true);
  updateLineMap(historyLines, frame.historySegments, 0.5);
  updateLineMap(futureLines, frame.futureSegments, 0.84);
  updateLineMap(maneuverLines, frame.maneuverSegments, 0.95, true);
  scheduleGridRedraw();
  updateHud();
}

function resize(): void {
  if (!root.value || !renderer || !camera) return;
  const rect = root.value.getBoundingClientRect();
  const width = Math.max(1, rect.width);
  const height = Math.max(1, rect.height);
  const pixelRatio = Math.min(window.devicePixelRatio || 1, 2);
  if (renderer.getPixelRatio() !== pixelRatio) renderer.setPixelRatio(pixelRatio);
  renderer.setSize(width, height, false);
  const view = 10;
  const aspect = width / height;
  camera.left = -view * aspect;
  camera.right = view * aspect;
  camera.top = view;
  camera.bottom = -view;
  camera.updateProjectionMatrix();
  scheduleGridRedraw();
  updateHud();
}

function animate(): void {
  animationId = requestAnimationFrame(animate);
  if (!maneuverDragging) controls?.update();
  maneuverOverlay?.draw();
  if (renderer && scene && camera) renderer.render(scene, camera);
}

function fitAll(): void {
  if (!camera || !controls) return;
  controls.reset();
  camera.position.set(8, 7, 8);
  camera.zoom = 1;
  camera.updateProjectionMatrix();
  controls.target.set(0, 0, 0);
  controls.update();
  gridSignature = "";
  scheduleGridRedraw();
  updateHud();
  emitCameraChange(true);
}

function setProjection(projection: Projection, shouldEmit = true): void {
  if (!camera || !controls) return;
  const previousApplyingState = applyingCameraState;
  if (!shouldEmit) applyingCameraState = true;
  try {
    currentProjection = projection;
    if (root.value) root.value.dataset.projection = projection;
    if (projection === "xz") {
      camera.position.set(0, 0.0001, 12);
      camera.up.set(0, 1, 0);
    } else if (projection === "yz") {
      camera.position.set(12, 0, 0.0001);
      camera.up.set(0, 1, 0);
    } else {
      camera.position.set(0, 12, 0.0001);
      camera.up.set(0, 0, -1);
    }
    camera.zoom = 1.15;
    camera.updateProjectionMatrix();
    controls.target.set(0, 0, 0);
    controls.update();
    gridSignature = "";
    scheduleGridRedraw();
    updateHud();
  } finally {
    applyingCameraState = previousApplyingState;
  }
  if (shouldEmit) emitCameraChange(true);
}

function updateControlState(): void {
  const enabled = props.controlsEnabled && !props.overlayActive && !maneuverDragging;
  if (controls) controls.enabled = enabled;
  if (root.value) root.value.dataset.controlsEnabled = String(enabled);
}

defineExpose({ fitAll, setProjection });

onMounted(async () => {
  await nextTick();
  if (!root.value) return;
  scene = new THREE.Scene();
  scene.background = new THREE.Color(ORBIT_VISUAL_THEME.background);
  contentGroup = new THREE.Group();
  gridGroup = new THREE.Group();
  scene.add(gridGroup, contentGroup);
  const rect = root.value.getBoundingClientRect();
  const aspect = Math.max(1, rect.width) / Math.max(1, rect.height);
  camera = new THREE.OrthographicCamera(-10 * aspect, 10 * aspect, 10, -10, 0.001, 1_000);
  camera.position.set(8, 7, 8);
  camera.up.set(0, 1, 0);
  renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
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
  updateControlState();
  if (props.maneuverPort) maneuverOverlay = createManeuverOverlay(root.value, renderer.domElement, camera, scene,
    () => props.viewerFrame, props.maneuverPort, (active) => { maneuverDragging = active; updateControlState(); },
    (error) => emit("maneuver-error", error));
  renderer.domElement.addEventListener("webglcontextlost", (event) => event.preventDefault());
  renderer.domElement.addEventListener("webglcontextrestored", () => {
    lastAppliedFrame = null;
    gridSignature = "";
    applyFrame(props.viewerFrame, true);
    resize();
  });
  resizeObserver = new ResizeObserver(resize);
  resizeObserver.observe(root.value);
  window.addEventListener("resize", resize);
  resize();
  applyFrame(props.viewerFrame);
  setProjection(props.projection, false);
  if (props.cameraState) applyCameraState(props.cameraState);
  else emitCameraChange(true);
  animate();
  emit("ready");
});

onBeforeUnmount(() => {
  maneuverOverlay?.dispose();
  if (animationId) cancelAnimationFrame(animationId);
  if (gridRedrawTimer != null) window.clearTimeout(gridRedrawTimer);
  if (cameraEmitTimer != null) window.clearTimeout(cameraEmitTimer);
  window.removeEventListener("resize", resize);
  resizeObserver?.disconnect();
  controls?.dispose();
  disposeGroupChildren(gridGroup);
  for (const object of [...bodyMeshes.values(), ...previewMeshes.values()]) contentGroup?.remove(object);
  for (const object of [...historyLines.values(), ...futureLines.values(), ...maneuverLines.values()]) object.geometry.dispose();
  bodyMeshes.clear();
  previewMeshes.clear();
  historyLines.clear();
  futureLines.clear();
  maneuverLines.clear();
  materialCache.forEach((material) => material.dispose());
  geometryCache.forEach((geometry) => geometry.dispose());
  materialCache.clear();
  geometryCache.clear();
  renderer?.dispose();
  renderer?.domElement.remove();
});

watch(() => props.viewerFrame, (frame) => applyFrame(frame));
watch(() => [props.distanceUnit, props.timeUnit, props.futureHorizon, props.futureSamples, props.futureAvailableHorizon, props.futureDt], updateHud);
watch(() => props.cameraState, applyCameraState);
watch(() => props.projection, (projection) => setProjection(projection));
watch(() => [props.controlsEnabled, props.overlayActive], () => {
  if (!props.controlsEnabled || props.overlayActive) maneuverOverlay?.cancel();
  updateControlState();
});
</script>

<style scoped>
.orbit-hud {
  display: flex;
  flex-wrap: wrap;
  right: 10px;
  bottom: 10px;
  gap: 2px 0;
  max-width: calc(100% - 20px);
  padding: 6px 9px;
  border: 1px solid rgb(255 255 255 / 92%);
  border-radius: 10px;
  background: rgb(255 255 255 / 84%);
  box-shadow: 0 2px 10px rgb(66 87 123 / 7%), inset 0 1px 0 #fff;
  backdrop-filter: blur(14px) saturate(1.2);
  color: #596981;
  font-size: 10px;
  line-height: 1.5;
  text-overflow: clip;
  white-space: normal;
}

.orbit-hud span {
  max-width: 100%;
  margin-right: 8px;
  padding-right: 8px;
  overflow: hidden;
  border-right: 1px solid rgb(132 151 181 / 22%);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.orbit-hud span:last-child {
  margin-right: 0;
  padding-right: 0;
  border-right: 0;
}
</style>
