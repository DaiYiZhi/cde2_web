<template>
  <div ref="root" class="three-viewer" data-testid="three-viewer">
    <div v-liquid-glass="{ chrome: true, refraction: 0.5 }" class="orbit-hud glass-chrome" :style="hudStyle" :title="hudText">
      <span v-for="(item, index) in hudItems" :key="index">{{ item }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { BodyInstances } from "../domain/bodyInstances";
import { createManeuverOverlay } from "../domain/maneuverOverlay";
import { noteSceneFrame, setSoftwareRenderer, vLiquidGlass } from "../domain/liquidGlass";
import type { SceneRect } from "../domain/sceneSafeArea";
import { toSceneAxes, fromSceneAxes } from "../domain/viewCoordinates";
import type { ManeuverInteractionPort } from "../types/maneuvers";
import { groupColor, type ScenePalette } from "../domain/visualTheme";
import type { BodyVisualPreview, CameraState, Projection, TrailSegment, ViewerFrame, VisualMetadata } from "../types/dashboard";

interface Props {
  maneuverPort?: ManeuverInteractionPort;
  viewerFrame?: ViewerFrame | null;
  visualPreview?: BodyVisualPreview | null;
  futureHorizon?: number;
  futureSamples?: number;
  futureAvailableHorizon?: number;
  futureDt?: number;
  palette: ScenePalette;
  /** Unobstructed part of the full-screen canvas; the camera frames and centers the scene there. */
  safeArea?: SceneRect | null;
  /** Space reserved at the top of the framing area for floating controls. */
  frameInsetTop?: number;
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
  safeArea: null,
  frameInsetTop: 0,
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
  (event: "tessellation-scale", sceneUnitsPerPx: number): void;
}>();

const root = ref<HTMLDivElement | null>(null);
const hudText = ref("");
const hudItems = computed(() => hudText.value.split(" | ").filter(Boolean));
const hudStyle = ref<Record<string, string>>({});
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
let renderRequested = true;
let softwareRasterizer = false;
let denseSoftwareScene = false;
let renderCount = 0;
let rootWidth = 1;
let rootHeight = 1;
// Canvas pixels framed at zoom 1 (VIEW_HALF_HEIGHT world units above and below its center).
let frameArea: SceneRect = { x: 0, y: 0, width: 1, height: 1 };
let unitsPerPixel = 1;
let lastTessellationScale = 0;
function updateTessellationScale(): void {
  if (!camera) return;
  const bucket = 2 ** Math.floor(Math.log2(unitsPerPixel / camera.zoom));
  if (bucket > 0 && bucket !== lastTessellationScale) {
    lastTessellationScale = bucket;
    emit("tessellation-scale", bucket);
  }
}
let gridMaterial: THREE.LineBasicMaterial | null = null;
let firstAxisMaterial: THREE.LineBasicMaterial | null = null;
let secondAxisMaterial: THREE.LineBasicMaterial | null = null;
let gridAxes: readonly ["x" | "y" | "z", "x" | "y" | "z"] = ["x", "y"];

const bodyMeshes = new Map<string, THREE.Mesh>();
const bodyInstances = new BodyInstances();
let regroupBodies = false;
const previewMeshes = new Map<string, THREE.Mesh>();
const iconMeshes = new Map<THREE.Mesh, number>();
const orbitColors = new Map<string, string>();
const historyLines = new Map<string, THREE.Line>();
const futureLines = new Map<string, THREE.Line>();
const maneuverLines = new Map<string, THREE.Line>();
const materialCache = new Map<string, THREE.MeshBasicMaterial | THREE.LineBasicMaterial>();
const geometryCache = new Map<string, THREE.BufferGeometry>();
const GRID_REDRAW_INTERVAL_MS = 90;
const CAMERA_EMIT_INTERVAL_MS = 80;
const VIEW_HALF_HEIGHT = 10;
const VIEW_UP = new THREE.Vector3(0, 1, 0);
const AXIS_VECTORS: Record<string, THREE.Vector3> = {
  "+x": new THREE.Vector3(1, 0, 0),
  "-x": new THREE.Vector3(-1, 0, 0),
  "+y": new THREE.Vector3(0, 1, 0),
  "-y": new THREE.Vector3(0, -1, 0),
  "+z": new THREE.Vector3(0, 0, 1),
  "-z": new THREE.Vector3(0, 0, -1),
};

type MaterialKind = "mesh" | "preview" | "line" | "maneuver";

/** Software rasterizers (no GPU) cannot afford per-frame glass refraction; see liquidGlass.ts. */
function isSoftwareRenderer(target: THREE.WebGLRenderer): boolean {
  const gl = target.getContext();
  const info = gl.getExtension("WEBGL_debug_renderer_info");
  const name = String(gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER) || "");
  return /SwiftShader|llvmpipe|softpipe|Software|Basic Render|Microsoft Basic/i.test(name);
}

function requestRender(): void {
  renderRequested = true;
}

function materialColor(kind: MaterialKind, group: string): string {
  return kind === "maneuver" ? props.palette.maneuver : groupColor(props.palette, group);
}

function getMaterial(kind: MaterialKind, group: string, opacity = 1): THREE.MeshBasicMaterial | THREE.LineBasicMaterial {
  const key = `${kind}:${group}:${opacity}`;
  const cached = materialCache.get(key);
  if (cached) return cached;
  const params: THREE.MeshBasicMaterialParameters = {
    color: new THREE.Color(materialColor(kind, group)),
    transparent: opacity < 1,
    opacity,
    depthWrite: kind !== "preview",
  };
  const material = kind === "mesh" || kind === "preview" ? new THREE.MeshBasicMaterial(params) : new THREE.LineBasicMaterial(params);
  material.userData = { kind, group };
  materialCache.set(key, material);
  return material;
}

function applyGridPalette(): void {
  const palette = props.palette;
  if (gridMaterial) {
    gridMaterial.color.set(palette.grid);
    gridMaterial.opacity = palette.gridOpacity;
  }
  if (firstAxisMaterial) {
    firstAxisMaterial.color.set(palette.axes[gridAxes[0]]);
    firstAxisMaterial.opacity = palette.axisOpacity;
  }
  if (secondAxisMaterial) {
    secondAxisMaterial.color.set(palette.axes[gridAxes[1]]);
    secondAxisMaterial.opacity = palette.axisOpacity;
  }
}

/** Recolors existing materials in place so a theme switch allocates no GPU buffers. */
function applyPalette(): void {
  for (const material of materialCache.values()) {
    const { kind, group } = material.userData as { kind: MaterialKind; group: string };
    material.color.set(materialColor(kind, group));
  }
  applyGridPalette();
  maneuverOverlay?.refreshPalette();
  if (root.value) root.value.dataset.sceneTheme = props.palette.name;
  requestRender();
}

function removeMissing<T extends THREE.Object3D>(map: Map<string, T>, liveKeys: Set<string>, disposeGeometry = true): void {
  for (const [key, object] of map) {
    if (liveKeys.has(key)) continue;
    if (object instanceof THREE.Mesh) iconMeshes.delete(object);
    object.userData.customMaterial?.dispose();
    if (disposeGeometry && "geometry" in object && object.geometry instanceof THREE.BufferGeometry) object.geometry.dispose();
    contentGroup?.remove(object);
    map.delete(key);
  }
}

function getGeometry(key: string): THREE.BufferGeometry {
  const cached = geometryCache.get(key);
  if (cached) return cached;
  let geometry: THREE.BufferGeometry;
  if (key === "map-icon") geometry = new THREE.CircleGeometry(0.5, 4);
  else if (key === "box") geometry = new THREE.BoxGeometry(1, 1, 1);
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

function applyObjectColor(object: THREE.Mesh | THREE.Line, base: THREE.MeshBasicMaterial | THREE.LineBasicMaterial, color?: string): void {
  if (color && /^#[0-9a-f]{6}$/i.test(color)) {
    const material: typeof base = object.userData.customMaterial ??= base.clone();
    if (material.userData.customColor !== color) {
      material.color.set(color);
      material.userData.customColor = color;
    }
    object.material = material;
  } else if (object.material !== base) {
    object.userData.customMaterial?.dispose();
    delete object.userData.customMaterial;
    object.material = base;
  }
}

function ensureBodyMesh(key: string, group: string, geometryKey: string, preview: boolean, color?: string): THREE.Mesh {
  const map = preview ? previewMeshes : bodyMeshes;
  const kind = preview ? "preview" : "mesh";
  const material = getMaterial(kind, group, preview ? 0.46 : 1) as THREE.MeshBasicMaterial;
  const geometry = getGeometry(geometryKey);
  let mesh = map.get(key);
  const priorGeometry = mesh?.geometry, priorMaterial = mesh?.material;
  if (!mesh) {
    mesh = new THREE.Mesh(geometry, material);
    if (preview) mesh.renderOrder = 4;
    map.set(key, mesh);
    contentGroup?.add(mesh);
  } else if (mesh.geometry !== geometry) mesh.geometry = geometry;
  applyObjectColor(mesh, material, color);
  if (!preview && (priorGeometry !== geometry || priorMaterial !== mesh.material)) regroupBodies = true;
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

function setLineColor(line: THREE.Line, group: string, opacity: number, maneuver: boolean): void {
  const base = getMaterial(maneuver ? "maneuver" : "line", group, opacity);
  applyObjectColor(line, base, maneuver ? undefined : orbitColors.get(line.userData.bodyKey));
}

function ensureLine(map: Map<string, THREE.Line>, key: string, group: string, idx: string, opacity: number, maneuver: boolean): THREE.Line {
  let line = map.get(key);
  if (!line) {
    line = new THREE.Line(new THREE.BufferGeometry(), getMaterial(maneuver ? "maneuver" : "line", group, opacity));
    line.userData.bodyKey = idx;
    map.set(key, line);
    contentGroup?.add(line);
  }
  line.userData.group = group;
  setLineColor(line, group, opacity, maneuver);
  return line;
}

function updateLine(line: THREE.Line, points: Float32Array): void {
  const count = points.length / 3;
  let geometry = line.geometry;
  let position = geometry.getAttribute("position") as THREE.BufferAttribute | undefined;
  let previousCount = geometry.drawRange.count;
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
    previousCount = 0;
  }
  const stored = position.array;
  let first = 0, end = points.length;
  const overlap = Math.min(previousCount * 3, end);
  while (first < overlap && stored[first] === points[first]) first++;
  while (end > first && end <= overlap && stored[end-1] === points[end-1]) end--;
  if (end > first) {
    stored.set(points.subarray(first, end), first);
    // Several viewer frames may arrive before Three uploads the attribute.
    const pending = position.updateRanges[0];
    if (pending) {
      const low = Math.min(pending.start, first);
      pending.count = Math.max(pending.start + pending.count, end) - low;
      pending.start = low;
    } else position.addUpdateRange(first, end - first);
    position.needsUpdate = true;
  } else if (geometry.drawRange.count === count) return;
  geometry.setDrawRange(0, count);
  // Bounding only the live prefix excludes unused/stale capacity after a trim.
  geometry.boundingBox ??= new THREE.Box3();
  geometry.boundingSphere ??= new THREE.Sphere();
  geometry.boundingBox.setFromArray(points).getBoundingSphere(geometry.boundingSphere);
}

function updateMeshes(frame: ViewerFrame, preview: boolean, only?: Set<string>): void {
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
    if (only && !only.has(key)) continue;
    live.add(key);
    const draft = props.visualPreview;
    const visual = draft && String(draft.idx) === key ? draft.visual : visuals[index] || null;
    if (!preview && visual?.orbit_color) orbitColors.set(key, visual.orbit_color);
    const px = visual?.icon_size_px;
    const icon = typeof px === "number" && px >= 4 && px <= 96;
    const mesh = ensureBodyMesh(key, groups[index] || "unknown", icon ? "map-icon" : visual?.geometry || "sphere", preview,
      visual?.geometry_color);
    mesh.position.set(positions[index * 3] || 0, positions[index * 3 + 1] || 0, positions[index * 3 + 2] || 0);
    if (icon) {
      iconMeshes.set(mesh, px);
      mesh.visible = true;
      continue;
    }
    iconMeshes.delete(mesh);
    const radius = Math.max(0, Number(radii[index]) || 0);
    applyVisualScale(mesh, visual, scale || 1, scale > 0 ? radius / scale : radius);
    applyVisualOrientation(mesh, visual, vecFromArray(velocities, index * 3), vecFromArray(relativePositions, index * 3));
    mesh.visible = mesh.scale.x > 0 && mesh.scale.y > 0 && mesh.scale.z > 0;
  }
  if (!only) {
    if (!preview && live.size !== bodyMeshes.size) regroupBodies = true;
    removeMissing(preview ? previewMeshes : bodyMeshes, live, false);
  }
  if (!preview && regroupBodies && contentGroup) {
    bodyInstances.regroup(bodyMeshes.values(), contentGroup);
    regroupBodies = false;
  }
}

function updateLineMap(map: Map<string, THREE.Line>, segments: TrailSegment[], opacity: number, maneuver = false): void {
  const live = new Set<string>();
  for (const segment of segments || []) {
    const key = String(segment.idx) + (segment.part === undefined ? "" : ":" + segment.part);
    live.add(key);
    const line = ensureLine(map, key, maneuver ? "maneuver" : segment.group, String(segment.idx), opacity, maneuver);
    if (line.userData.points !== segment.points) {
      updateLine(line, segment.points);
      line.userData.points = segment.points;
    }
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

/** Raw-unit extent of the framing area (the unobstructed view), used for the HUD and grid density. */
function visibleRawDimensions(): { width: number; height: number } {
  if (!camera) return { width: fitExtent * 2, height: fitExtent * 2 };
  const rawPerPixel = unitsPerPixel / Math.max(camera.zoom, 1.0e-12) / Math.max(frameScale, 1.0e-30);
  return { width: frameArea.width * rawPerPixel, height: frameArea.height * rawPerPixel };
}

function drawGrid(): void {
  if (!gridGroup || !controls || !camera || !gridMaterial || !firstAxisMaterial || !secondAxisMaterial) return;
  const visible = visibleRawDimensions();
  const step = niceGridStep(Math.max(visible.width, visible.height) / 8);
  // The target sits at the framing-area center, which may be far from the
  // canvas center; reach the farthest canvas corner from there.
  const rawPerPixel = unitsPerPixel / Math.max(camera.zoom, 1.0e-12) / Math.max(frameScale, 1.0e-30);
  const centerPixelX = frameArea.x + frameArea.width / 2;
  const centerPixelY = frameArea.y + frameArea.height / 2;
  const reach = Math.hypot(Math.max(centerPixelX, rootWidth - centerPixelX), Math.max(centerPixelY, rootHeight - centerPixelY)) * rawPerPixel;
  // An oblique camera foreshortens the grid plane; extend it so it still reaches the canvas edges.
  const planeNormal = new THREE.Vector3(...toSceneAxes(currentProjection === "xy" ? [0, 0, 1] : currentProjection === "yz" ? [1, 0, 0] : [0, 1, 0]));
  const facing = Math.max(0.2, Math.abs(camera.getWorldDirection(new THREE.Vector3()).dot(planeNormal)));
  const radius = reach / facing + step * 2;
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
  for (const child of gridGroup.children) (child as THREE.LineSegments).geometry.dispose();
  gridGroup.clear();
  const gridOrigin = controls.target;
  gridGroup.position.copy(gridOrigin);
  gridAxes = currentProjection === "xy" ? ["x", "y"] as const
    : currentProjection === "yz" ? ["y", "z"] as const
      : ["x", "z"] as const;
  applyGridPalette();
  if (root.value) root.value.dataset.gridAxes = gridAxes.join("");
  const toScene = (x: number, y: number): THREE.Vector3 => {
    const point: [number,number,number] = currentProjection === "xy" ? [x,y,0] : currentProjection === "yz" ? [0,x,y] : [x,0,y];
    return new THREE.Vector3(...toSceneAxes(point)).multiplyScalar(frameScale).sub(gridOrigin);
  };
  const gridPoints: THREE.Vector3[] = [];
  const firstAxisPoints: THREE.Vector3[] = [];
  const secondAxisPoints: THREE.Vector3[] = [];
  const minX = startX * step;
  const maxX = endX * step;
  const minY = startY * step;
  const maxY = endY * step;
  for (let x = startX; x <= endX; x += 1) (x === 0 ? secondAxisPoints : gridPoints).push(toScene(x * step, minY), toScene(x * step, maxY));
  for (let y = startY; y <= endY; y += 1) (y === 0 ? firstAxisPoints : gridPoints).push(toScene(minX, y * step), toScene(maxX, y * step));
  // One draw call per material instead of one line object per grid line.
  for (const [points, material] of [[gridPoints, gridMaterial], [firstAxisPoints, firstAxisMaterial], [secondAxisPoints, secondAxisMaterial]] as const) {
    if (points.length) gridGroup.add(new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(points), material));
  }
  requestRender();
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
    updateTessellationScale();
    camera.updateProjectionMatrix();
    controls.update();
    scheduleGridRedraw();
    updateHud();
    requestRender();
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
  const dense = softwareRasterizer && frame.bodyIdx.length >= 256;
  if (dense !== denseSoftwareScene) {
    denseSoftwareScene = dense;
    resize();
  }
  frameScale = Math.max(1.0e-30, Number(frame.scale) || 1);
  contentGroup.position.fromArray(frame.renderOrigin ?? [0, 0, 0]);
  orbitColors.clear();
  updateMeshes(frame, false);
  updateMeshes(frame, true);
  updateLineMap(historyLines, frame.historySegments, 0.5);
  updateLineMap(futureLines, frame.futureSegments, 0.84);
  updateLineMap(maneuverLines, frame.maneuverSegments, 0.95, true);
  scheduleGridRedraw();
  updateHud();
  requestRender();
}

/** The safe area clamped to the canvas; null or degenerate areas mean the whole canvas. */
function unobstructedArea(width: number, height: number): SceneRect {
  const safe = props.safeArea;
  if (!safe || !(safe.width >= 1) || !(safe.height >= 1)) return { x: 0, y: 0, width, height };
  const x = Math.min(Math.max(0, safe.x), width - 1);
  const y = Math.min(Math.max(0, safe.y), height - 1);
  return { x, y, width: Math.max(1, Math.min(safe.width, width - x)), height: Math.max(1, Math.min(safe.height, height - y)) };
}

function resize(): void {
  if (!root.value || !renderer || !camera) return;
  const rect = root.value.getBoundingClientRect();
  const width = Math.max(1, rect.width);
  const height = Math.max(1, rect.height);
  rootWidth = width;
  rootHeight = height;
  // Scale the software backing buffer only. Picking and camera coordinates use CSS pixels.
  const pixelRatio = denseSoftwareScene ? 0.6 : Math.min(window.devicePixelRatio || 1, 2);
  if (renderer.getPixelRatio() !== pixelRatio) renderer.setPixelRatio(pixelRatio);
  renderer.setSize(width, height, false);
  const unobstructed = unobstructedArea(width, height);
  const inset = props.frameInsetTop;
  frameArea = inset > 0 && unobstructed.height > inset * 3
    ? { ...unobstructed, y: unobstructed.y + inset, height: unobstructed.height - inset }
    : unobstructed;
  // The frustum spans the full canvas at the framing area's scale. A view
  // offset (not an asymmetric frustum) moves its center onto the framing
  // area, so zoom and OrbitControls stay centered there at every zoom level.
  unitsPerPixel = VIEW_HALF_HEIGHT * 2 / frameArea.height;
  updateTessellationScale();
  camera.left = -width / 2 * unitsPerPixel;
  camera.right = width / 2 * unitsPerPixel;
  camera.top = height / 2 * unitsPerPixel;
  camera.bottom = -height / 2 * unitsPerPixel;
  const offsetX = width / 2 - (frameArea.x + frameArea.width / 2);
  const offsetY = height / 2 - (frameArea.y + frameArea.height / 2);
  if (Math.abs(offsetX) < 0.5 && Math.abs(offsetY) < 0.5) camera.clearViewOffset();
  else camera.setViewOffset(width, height, offsetX, offsetY, width, height);
  camera.updateProjectionMatrix();
  hudStyle.value = {
    right: `${width - (unobstructed.x + unobstructed.width) + 10}px`,
    bottom: `${height - (unobstructed.y + unobstructed.height) + 10}px`,
    maxWidth: `${Math.max(120, unobstructed.width - 20)}px`,
  };
  scheduleGridRedraw();
  updateHud();
  requestRender();
}

/** Renders only when the scene, camera or overlay changed, so idle glass is not re-blurred every frame. */
function animate(): void {
  animationId = requestAnimationFrame(animate);
  if (!maneuverDragging && controls?.update()) renderRequested = true;
  if (maneuverOverlay?.draw()) renderRequested = true;
  if (!renderRequested || !renderer || !scene || !camera) return;
  renderRequested = false;
  for (const [mesh, size] of iconMeshes) {
    mesh.quaternion.copy(camera.quaternion);
    mesh.scale.setScalar(size * unitsPerPixel / camera.zoom);
  }
  if (contentGroup) bodyInstances.prepare(camera, contentGroup);
  renderer.render(scene, camera);
  renderCount += 1;
  noteSceneFrame();
  if (root.value) root.value.dataset.renderCount = String(renderCount);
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
  requestRender();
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
    requestRender();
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
  // Transparent canvas: the page backdrop (starfield or pastel) shows through,
  // so switching theme needs no GL work for the background.
  scene.background = null;
  contentGroup = new THREE.Group();
  gridGroup = new THREE.Group();
  scene.add(gridGroup, contentGroup);
  gridMaterial = new THREE.LineBasicMaterial({ transparent: true });
  firstAxisMaterial = new THREE.LineBasicMaterial({ transparent: true });
  secondAxisMaterial = new THREE.LineBasicMaterial({ transparent: true });
  applyGridPalette();
  root.value.dataset.sceneTheme = props.palette.name;
  const rect = root.value.getBoundingClientRect();
  const aspect = Math.max(1, rect.width) / Math.max(1, rect.height);
  camera = new THREE.OrthographicCamera(-10 * aspect, 10 * aspect, 10, -10, 0.001, 1_000);
  camera.position.set(8, 7, 8);
  camera.up.set(0, 1, 0);
  renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "high-performance" });
  renderer.setClearColor(0x000000, 0);
  softwareRasterizer = isSoftwareRenderer(renderer);
  setSoftwareRenderer(softwareRasterizer);
  root.value.appendChild(renderer.domElement);
  controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.enablePan = true;
  controls.zoomSpeed = 1.1;
  controls.addEventListener("change", () => {
    updateTessellationScale();
    scheduleGridRedraw();
    updateHud();
    requestRender();
    emitCameraChange(false);
  });
  updateControlState();
  if (props.maneuverPort) maneuverOverlay = createManeuverOverlay(root.value, renderer.domElement, camera, scene,
    () => props.viewerFrame, props.maneuverPort, (active) => { maneuverDragging = active; updateControlState(); },
    (error) => emit("maneuver-error", error),
    { palette: () => props.palette, safeArea: () => unobstructedArea(rootWidth, rootHeight) });
  renderer.domElement.addEventListener("webglcontextlost", (event) => event.preventDefault());
  renderer.domElement.addEventListener("webglcontextrestored", () => {
    lastAppliedFrame = null;
    gridSignature = "";
    applyFrame(props.viewerFrame, true);
    resize();
    requestRender();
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
  for (const material of [gridMaterial, firstAxisMaterial, secondAxisMaterial]) material?.dispose();
  gridMaterial = firstAxisMaterial = secondAxisMaterial = null;
  for (const object of [...bodyMeshes.values(), ...previewMeshes.values()]) {
    object.userData.customMaterial?.dispose();
    contentGroup?.remove(object);
  }
  for (const object of [...historyLines.values(), ...futureLines.values(), ...maneuverLines.values()]) {
    object.geometry.dispose();
    object.userData.customMaterial?.dispose();
  }
  bodyInstances.dispose();
  iconMeshes.clear();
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
watch(() => props.visualPreview, (next, previous) => {
  const frame = lastAppliedFrame;
  if (!frame) return;
  const affected = new Set<string>();
  if (previous) affected.add(String(previous.idx));
  if (next) affected.add(String(next.idx));
  for (const key of affected) orbitColors.delete(key);
  updateMeshes(frame, false, affected);
  updateMeshes(frame, true, affected);
  for (const [lines, opacity] of [[historyLines, 0.5], [futureLines, 0.84]] as const) {
    for (const line of lines.values()) {
      if (affected.has(line.userData.bodyKey)) setLineColor(line, line.userData.group, opacity, false);
    }
  }
  requestRender();
}, { deep: true });
watch(() => [props.distanceUnit, props.timeUnit, props.futureHorizon, props.futureSamples, props.futureAvailableHorizon, props.futureDt], updateHud);
watch(() => props.cameraState, applyCameraState);
watch(() => props.projection, (projection) => setProjection(projection));
watch(() => [props.controlsEnabled, props.overlayActive], () => {
  if (!props.controlsEnabled || props.overlayActive) maneuverOverlay?.cancel();
  updateControlState();
});
watch(() => props.palette, applyPalette);
watch(() => [props.safeArea, props.frameInsetTop], () => resize());
</script>
