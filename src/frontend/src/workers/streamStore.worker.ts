import { toSceneAxes } from "../domain/viewCoordinates";
import { flattenHermite, hermiteAt, type TrailKnot } from "../domain/hermiteTrail";
import { TrailPatchWriter } from "../domain/viewerTrailDelivery";
import type { TrailSegment } from "../types/dashboard";
import { sealTrajectoryEvents } from "../domain/trajectoryChunks";
import { decodeLiveState, isLiveState, isKinematicState, ORBIT_KEYS, readStateLayout, type LiveStateLayout } from "../domain/liveStateWire";

type AnyRecord = Record<string, any>;
type TrailPoint = AnyRecord;
type Trail = TrailPoint[] & { _lastSampleT?: number | null; _breakNext?: boolean };

interface WorkerState {
  bodies: AnyRecord[];
  bodyMeta: Map<string, AnyRecord>;
  bodyState: Map<string, AnyRecord>;
  bodyOrbit: Map<string, AnyRecord>;
  trails: Map<string, Trail>;
  futureTrails: Map<string, AnyRecord>;
  maneuverTrails: Map<string, AnyRecord>;
  simTime: number;
  authoritativeTime: number;
  G: number;
  streamInfo: AnyRecord;
  runtimeTiming: AnyRecord;
  energyHistory: AnyRecord[];
  totalHistoryPoints: number;
  futureAvailableHorizon: number;
  futureDt: number;
  futureSourceTime: number;
  version: number;
  catalogVersion: number;
}

interface WorkerConfig extends AnyRecord {
  tessellationUnitsPerPx: number;
  nextHistoryCompactT: number;
  defaultTrajectory: AnyRecord;
  bodyTrajectory: Record<string, AnyRecord>;
  focusBodyIdx: any;
  referenceBodyIdx: any;
  displayFrameOverrides: Record<string, AnyRecord>;
  viewExtentOverride: number | null;
  seekPreviewTargetTime: number | null;
  tableIntervalMs: number;
  viewerIntervalMs: number;
}

const GROUP_ORDER = ["star", "planet", "dwarf_planet", "moon", "asteroid", "kbo", "ship", "probe", "debris", "unknown"];
let liveLayout: LiveStateLayout | null = null;
let kinematicLayout: LiveStateLayout | null = null;
let diagnosticsPending = false;
let appliedLayout: LiveStateLayout | null = null;
let selectedTrails = new Set<string>();
const DISPLAY_PARENT_IDS: Record<string, string[]> = {
  mercury: ["sun"],
  venus: ["sun"],
  earth: ["sun"],
  moon: ["earth"],
  mars: ["sun"],
  mars_barycenter: ["sun"],
  phobos: ["mars", "mars_barycenter"],
  deimos: ["mars", "mars_barycenter"],
  jupiter: ["sun"],
  jupiter_barycenter: ["sun"],
  io: ["jupiter", "jupiter_barycenter"],
  europa: ["jupiter", "jupiter_barycenter"],
  ganymede: ["jupiter", "jupiter_barycenter"],
  callisto: ["jupiter", "jupiter_barycenter"],
  saturn: ["sun"],
  saturn_barycenter: ["sun"],
  mimas: ["saturn", "saturn_barycenter"],
  enceladus: ["saturn", "saturn_barycenter"],
  tethys: ["saturn", "saturn_barycenter"],
  dione: ["saturn", "saturn_barycenter"],
  rhea: ["saturn", "saturn_barycenter"],
  titan: ["saturn", "saturn_barycenter"],
  iapetus: ["saturn", "saturn_barycenter"],
  uranus: ["sun"],
  uranus_barycenter: ["sun"],
  neptune: ["sun"],
  neptune_barycenter: ["sun"],
  pluto: ["sun"],
  pluto_barycenter: ["sun"],
  charon: ["pluto", "pluto_barycenter"],
  nix: ["pluto", "pluto_barycenter"],
  hydra: ["pluto", "pluto_barycenter"],
  ceres: ["sun"],
  pallas: ["sun"],
  juno: ["sun"],
  vesta: ["sun"],
  hygiea: ["sun"],
  psyche: ["sun"],
  eris: ["sun"],
  haumea: ["sun"],
  makemake: ["sun"],
  quaoar: ["sun"],
  gonggong: ["sun"],
  sedna: ["sun"],
};

const state: WorkerState = {
  bodies: [],
  bodyMeta: new Map(),
  bodyState: new Map(),
  bodyOrbit: new Map(),
  trails: new Map(),
  futureTrails: new Map(),
  maneuverTrails: new Map(),
  simTime: 0,
  authoritativeTime: 0,
  G: 1.0,
  streamInfo: {},
  runtimeTiming: { time_scale: 1, output_fps: 30, dt_out: 1 / 30, paused: false },
  energyHistory: [],
  totalHistoryPoints: 0,
  futureAvailableHorizon: 0,
  futureDt: 0,
  futureSourceTime: 0,
  version: 0,
  catalogVersion: 0,
};

const config: WorkerConfig = {
  nextHistoryCompactT: 0,
  defaultTrajectory: {
    maxTrail: 300,
    trailSampleInterval: 1,
    historyCompactEnabled: true,
    historyNearAge: 300,
    historyMidAge: 3600,
    historyMidInterval: 10,
    historyFarInterval: 60,
    futureHorizon: 86400,
    futureSamples: 720,
  },
  bodyTrajectory: {},
  focusBodyIdx: null,
  referenceBodyIdx: null,
  displayFrameOverrides: {},
  viewExtentOverride: null,
  seekPreviewTargetTime: null,
  tableIntervalMs: 250,
  viewerIntervalMs: 50,
  tessellationUnitsPerPx: 1/32,
};

let viewerTimer: ReturnType<typeof setTimeout> | null = null;
const zeroOrigin: [number, number, number] = [0, 0, 0];
let renderOrigin = zeroOrigin;
let tableTimer: ReturnType<typeof setTimeout> | null = null;
let lastViewerPostAt = 0;
let displayClock = false;
let frameSequence = 0;
let waitingForFrame = 0;
let viewerDirty = false;
let lastTablePostAt = 0;
let lastTableCatalogVersion = -1;
let trailWriters: TrailPatchWriter[] | null = null;
const FUTURE_MAGIC = "CDE2FT1\u0000";
const HERMITE_MAGIC = "CDE2FT2\u0000";
const FUTURE_PREFIX_BYTES = 16;
const decoder = new TextDecoder();

function sanitizeTrajectorySettings(settings: any, fallback: any = config.defaultTrajectory) {
  const source = settings || {};
  return {
    maxTrail: Math.max(1, Math.floor(num(source.maxTrail, fallback.maxTrail))),
    trailSampleInterval: Math.max(0, num(source.trailSampleInterval, fallback.trailSampleInterval)),
    historyCompactEnabled: source.historyCompactEnabled == null ? fallback.historyCompactEnabled !== false : Boolean(source.historyCompactEnabled),
    historyNearAge: Math.max(0, num(source.historyNearAge, fallback.historyNearAge)),
    historyMidAge: Math.max(0, num(source.historyMidAge, fallback.historyMidAge)),
    historyMidInterval: Math.max(0, num(source.historyMidInterval, fallback.historyMidInterval)),
    historyFarInterval: Math.max(0, num(source.historyFarInterval, fallback.historyFarInterval)),
    futureHorizon: Math.max(0, num(source.futureHorizon, fallback.futureHorizon)),
    futureSamples: Math.max(2, Math.floor(num(source.futureSamples, fallback.futureSamples))),
    futureMode: source.futureMode ?? fallback.futureMode,
  };
}

function trajectorySettingsForBody(idx: any) {
  return config.bodyTrajectory[String(idx)] || config.defaultTrajectory;
}

function num(value: any, fallback: any = 0) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function sameBodyIndex(a: any, b: any) {
  if (a == null || b == null || a === "" || b === "") return false;
  const aa = Number(a);
  const bb = Number(b);
  return Number.isFinite(aa) && Number.isFinite(bb) && aa === bb;
}

function normalizeBodyId(value: any) {
  return String(value || "").toLowerCase().replace(/\s+/g, "_");
}

function sanitizeDisplayFrameOverride(value: any) {
  if (value == null) return null;
  if (typeof value === "string") {
    const mode = value.toLowerCase();
    if (mode === "auto" || mode === "inertial") return { mode };
    const numeric = Number(value);
    if (Number.isFinite(numeric)) return { mode: "body", refIdx: numeric };
    return null;
  }
  if (typeof value !== "object") return null;
  const mode = String(value.mode || value.type || "").toLowerCase();
  if (mode === "auto" || mode === "inertial") return { mode };
  const refIdx = Number(value.refIdx ?? value.referenceBodyIdx ?? value.idx);
  if (Number.isFinite(refIdx)) return { mode: "body", refIdx };
  return null;
}

function sanitizeDisplayFrameOverrides(source: any) {
  const out: AnyRecord = {};
  if (!source || typeof source !== "object") return out;
  for (const [key, value] of Object.entries(source)) {
    const idx = Number(key);
    const clean = sanitizeDisplayFrameOverride(value);
    if (Number.isFinite(idx) && clean) out[String(idx)] = clean;
  }
  return out;
}

function bodyMetaByIdx(idx: any) {
  return state.bodyMeta.get(String(idx)) || null;
}

function bodyName(idx: any) {
  return bodyMetaByIdx(idx)?.id || `body ${idx}`;
}

function bodyStateByIdx(idx: any) {
  return state.bodyState.get(String(idx)) || null;
}

function bodyIdCandidates(meta: any) {
  const current = bodyStateByIdx(meta?.idx);
  const tags = meta?.tags && typeof meta.tags === "object" ? meta.tags : {};
  return [
    meta?.bodyId,
    meta?.body_id,
    meta?.id,
    meta?.display_name,
    current?.body_id,
    current?.bodyId,
    current?.id,
    current?.display_name,
    tags.body_id,
    tags.display_name,
  ].map(normalizeBodyId).filter(Boolean);
}

function bodyMass(meta: any) {
  const current = bodyStateByIdx(meta?.idx) || {};
  const mass = current.m != null ? num(current.m) : num(meta?.m);
  return Number.isFinite(mass) ? mass : 0;
}

function futureTrailLength(trail: any) {
  if (!trail) return 0;
  if (trail.data instanceof Float64Array) return Math.max(0, Number(trail.count) || 0);
  return Array.isArray(trail.points) ? trail.points.length : 0;
}

function futurePointAt(trail: any, index: any) {
  if (!trail) return null;
  if (trail.data instanceof Float64Array) {
    const count = futureTrailLength(trail);
    if (index < 0 || index >= count) return null;
    const offset = ((Number(trail.offset) || 0) + index) * (trail.width ?? 4);
    return {
      t: trail.data[offset],
      x: trail.data[offset + 1],
      y: trail.data[offset + 2],
      z: trail.data[offset + 3],
      ...(trail.width === 7 ? { vx: trail.data[offset+4], vy: trail.data[offset+5], vz: trail.data[offset+6] } : {}),
    };
  }
  return Array.isArray(trail.points) ? trail.points[index] || null : null;
}

function futurePointTime(trail: any, index: any) {
  if (trail.data instanceof Float64Array) return trail.data[(trail.offset + index) * (trail.width ?? 4)] ?? null;
  return trail.points?.[index]?.t ?? null;
}

function classifyBody(mass: any, tags: any) {
  if (tags?.group) return tags.group;
  if (mass <= 0) return "probe";
  if (mass >= 1e28) return "star";
  if (mass >= 1e22) return "planet";
  if (mass >= 1e18) return "moon";
  return "debris";
}

function bodyGroup(meta: any) {
  const current = state.bodyState.get(String(meta.idx)) || {};
  const mass = current.m != null ? num(current.m) : num(meta.m);
  return meta.group || meta.tags?.group || classifyBody(mass, meta.tags);
}

function currentRadius(body: any, meta: any, scale: any) {
  const radius = body?.r != null ? num(body.r) : num(meta?.r);
  return radius > 0 ? radius * scale : 0;
}

function defaultVisual(radius: any = 0) {
  const r = Math.max(num(radius), 1.0e-9);
  return {
    geometry: "sphere",
    dimensions: { radius: r },
    orientation: { mode: "velocity", forward_axis: "+z", yaw: 0, pitch: 0, roll: 0 },
  };
}

function bodyVisual(body: any, meta: any) {
  const visual = meta?.visual ?? body?.visual;
  if (visual && typeof visual === "object") return visual;
  const radius = body?.r != null ? body.r : meta?.r;
  return defaultVisual(radius);
}

function point3D(body: any) {
  return { x: num(body?.x), y: num(body?.y), z: num(body?.z), t: body?.t };
}

function velocity3D(body: any) {
  return { x: num(body?.vx), y: num(body?.vy), z: num(body?.vz) };
}

function subtractPoint(a: any, b: any) {
  return {
    x: num(a?.x) - num(b?.x),
    y: num(a?.y) - num(b?.y),
    z: num(a?.z) - num(b?.z),
    t: a?.t,
  };
}

function nullOrbit() {
  const out: AnyRecord = {};
  for (const key of ORBIT_KEYS) out[key] = null;
  return out;
}

function vecFromKeys(item: any, x: any, y: any, z: any) {
  return [num(item?.[x]), num(item?.[y]), num(item?.[z])];
}

function dot3(a: any, b: any) {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

function cross3(a: any, b: any) {
  return [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
}

function norm3(a: any) {
  return Math.sqrt(dot3(a, a));
}

function scale3(a: any, scale: any) {
  return [a[0] * scale, a[1] * scale, a[2] * scale];
}

function sub3(a: any, b: any) {
  return [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
}

function normalizeAngle(value: any) {
  const twoPi = Math.PI * 2;
  const angle = value % twoPi;
  return angle < 0 ? angle + twoPi : angle;
}

function computeDisplayOrbit(body: any, primary: any) {
  if (!body || !primary) return nullOrbit();
  try {
    const r = sub3(vecFromKeys(body, "x", "y", "z"), vecFromKeys(primary, "x", "y", "z"));
    const v = sub3(vecFromKeys(body, "vx", "vy", "vz"), vecFromKeys(primary, "vx", "vy", "vz"));
    const rmag = norm3(r);
    const vmag = norm3(v);
    const primaryMass = Math.max(0, num(primary.m));
    const bodyMassValue = Math.max(0, num(body.m));
    const mu = num(state.G) * (primaryMass + bodyMassValue);
    if (rmag <= 0 || mu <= 0) return nullOrbit();

    const hvec = cross3(r, v);
    const hmag = norm3(hvec);
    if (hmag <= 0) return nullOrbit();

    const nvec = [-hvec[1], hvec[0], 0];
    const nmag = norm3(nvec);
    const evec = sub3(scale3(cross3(v, hvec), 1 / mu), scale3(r, 1 / rmag));
    const ecc = norm3(evec);
    const tolerance = 8 * Number.EPSILON;
    const kinetic = 0.5 * vmag * vmag, potential = mu / rmag;
    const energy = kinetic - potential;
    const semiMajor = Math.abs(energy) > tolerance * Math.max(kinetic, potential) ? -mu / (2 * energy) : null;
    const hasNode = nmag > tolerance * hmag;
    const hasPeri = ecc > tolerance * Math.max(1, vmag * hmag / mu);
    const normal = scale3(hvec, 1 / hmag);
    const axis = hasNode ? nvec : [1, 0, 0];
    const inPlaneAngle = (from: number[], to: number[]) =>
      normalizeAngle(Math.atan2(dot3(cross3(from, to), normal), dot3(from, to)));
    const inc = Math.atan2(nmag, hvec[2]);
    const Omega = hasNode ? normalizeAngle(Math.atan2(nvec[1], nvec[0])) : 0;
    const omega = hasPeri ? inPlaneAngle(axis, evec) : 0;
    const trueAnomaly = inPlaneAngle(hasPeri ? evec : axis, r);

    let meanMotion = 0;
    let period = null;
    const rPeri = (hmag / mu) * (hmag / (1 + ecc));
    let rApo = null;
    if (semiMajor != null && semiMajor > 0) {
      meanMotion = Math.sqrt(mu / semiMajor) / semiMajor;
      period = meanMotion > 0 ? Math.PI * 2 / meanMotion : null;
      rApo = semiMajor * (1 + ecc);
    }

    let rhill = 0;
    if (semiMajor != null && semiMajor > 0 && primaryMass > 0 && bodyMassValue > 0) {
      rhill = semiMajor * Math.pow(bodyMassValue / (3 * primaryMass), 1 / 3);
    }

    return {
      a: semiMajor,
      e: ecc,
      inc,
      Omega,
      omega,
      f: trueAnomaly,
      P: period,
      n: meanMotion,
      h: hmag,
      d: rmag,
      v: vmag,
      rhill,
      r_peri: rPeri,
      r_apo: rApo,
    };
  } catch {
    return nullOrbit();
  }
}

function currentBodyPoint(idx: any) {
  const body = state.bodyState.get(String(idx));
  return body ? point3D(body) : null;
}

function currentReferencePoint() {
  if (config.referenceBodyIdx == null) return null;
  return currentBodyPoint(config.referenceBodyIdx);
}

function currentBodyVelocity(idx: any) {
  const body = state.bodyState.get(String(idx));
  return body ? velocity3D(body) : null;
}

function currentReferenceVelocity() {
  if (config.referenceBodyIdx == null) return null;
  return currentBodyVelocity(config.referenceBodyIdx);
}

function relativeVelocityForBody(body: any) {
  return subtractPoint(velocity3D(body), currentReferenceVelocity());
}

function vectorLengthSq(vec: any) {
  return num(vec?.x) * num(vec?.x) + num(vec?.y) * num(vec?.y) + num(vec?.z) * num(vec?.z);
}

function validDisplayReferenceIdx(targetIdx: any, refIdx: any) {
  if (refIdx == null) return false;
  if (sameBodyIndex(targetIdx, refIdx)) return false;
  return state.bodyMeta.has(String(refIdx)) || state.bodies.some((body) => sameBodyIndex(body.idx, refIdx));
}

function finiteBodyIndex(value: any) {
  if (value == null || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function displayFrameInertial(source: any = "inertial") {
  return { mode: "inertial", refIdx: null, refName: "inertial", source };
}

function displayFrameForRef(targetIdx: any, refIdx: any, mode: any, source: any) {
  const numericRef = finiteBodyIndex(refIdx);
  if (!validDisplayReferenceIdx(targetIdx, numericRef)) return null;
  return { mode, refIdx: numericRef, refName: bodyName(numericRef), source };
}

function referenceFromIds(targetIdx: any, ids: any, source: string, byId: Map<string, number>) {
  for (const id of ids || []) {
    const refIdx = byId.get(normalizeBodyId(id));
    const frame = displayFrameForRef(targetIdx, refIdx, "auto", source);
    if (frame) return frame;
  }
  return null;
}

function referenceFromMetadata(meta: any, byId: Map<string, number>) {
  const targetIdx = Number(meta.idx);
  const tags = meta.tags && typeof meta.tags === "object" ? meta.tags : {};
  const current = bodyStateByIdx(targetIdx) || {};
  const numericKeys = ["frame_idx"];
  const idKeys = ["frame_body_id"];
  const parentKeys = ["parent_body_id", "central_body", "display_frame_body_id"];

  for (const key of numericKeys) {
    const frame = displayFrameForRef(targetIdx, tags[key], "auto", "metadata");
    if (frame) return frame;
  }
  for (const key of idKeys) {
    const frame = referenceFromIds(targetIdx, [tags[key]], "metadata", byId);
    if (frame) return frame;
  }
  for (const key of parentKeys) {
    const frame = referenceFromIds(targetIdx, [tags[key]], "metadata", byId);
    if (frame) return frame;
  }
  for (const key of parentKeys) {
    const frame = referenceFromIds(targetIdx, [meta[key], current[key]], "metadata", byId);
    if (frame) return frame;
  }
  return null;
}

function referenceFromParentMap(meta: any, byId: Map<string, number>) {
  const targetIdx = Number(meta.idx);
  for (const id of bodyIdCandidates(meta)) {
    const frame = referenceFromIds(targetIdx, DISPLAY_PARENT_IDS[id], "parent_map", byId);
    if (frame) return frame;
  }
  return null;
}

type MassiveReference = { idx: number; mass: number; point: NonNullable<ReturnType<typeof currentBodyPoint>> };

function nearestMassiveReference(meta: any, sources: MassiveReference[]) {
  const targetIdx = Number(meta.idx);
  const targetPoint = currentBodyPoint(targetIdx);
  if (!targetPoint) return null;
  const targetMass = bodyMass(meta);
  let best = null;
  for (const candidate of sources) {
    if (sameBodyIndex(candidate.idx, targetIdx)) continue;
    if (targetMass > 0 && candidate.mass <= targetMass) continue;
    const distanceSq = vectorLengthSq(subtractPoint(targetPoint, candidate.point));
    if (!Number.isFinite(distanceSq) || distanceSq <= 0) continue;
    if (!best || distanceSq < best.distanceSq) best = { idx: candidate.idx, distanceSq };
  }
  return best ? displayFrameForRef(targetIdx, best.idx, "auto", "nearest_massive") : null;
}

function primaryReference(meta: any) {
  if (!state.bodies.length) return null;
  return displayFrameForRef(Number(meta.idx), state.bodies[0].idx, "auto", "primary");
}

function resolveDisplayFrame(meta: any, byId: Map<string, number>, sources: MassiveReference[]) {
  const targetIdx = Number(meta.idx);
  const override = config.displayFrameOverrides[String(targetIdx)];
  if (override?.mode === "inertial") return displayFrameInertial("manual");
  if (override?.mode === "body") {
    const frame = displayFrameForRef(targetIdx, override.refIdx, "body", "manual");
    if (frame) return frame;
  }
  return referenceFromMetadata(meta, byId)
    || referenceFromParentMap(meta, byId)
    || nearestMassiveReference(meta, sources)
    || primaryReference(meta)
    || displayFrameInertial("primary");
}

function tableBaseState(raw: any, meta: any) {
  return {
    idx: meta.idx,
    id: raw?.id ?? meta.bodyId ?? meta.id,
    display_name: raw?.display_name ?? meta.id,
    m: raw?.m ?? meta.m ?? 0,
    r: raw?.r ?? meta.r ?? 0,
    tags: raw?.tags ?? meta.tags ?? {},
    group: raw?.group ?? bodyGroup(meta),
    visual: raw?.visual ?? meta.visual,
    ...(raw || {}),
  };
}

function relativeComponent(body: any, reference: any, key: any) {
  if (!reference) return body[key];
  if (body[key] == null || reference[key] == null) return null;
  return num(body[key]) - num(reference[key]);
}

function updateKinematicDiagnostics() {
  if (!diagnosticsPending || !kinematicLayout) return;
  diagnosticsPending = false;
  const bodies = kinematicLayout.bodies;
  const sources = bodies.filter(b => b.m > 0);
  const primary = state.bodies.length ? bodyStateByIdx(state.bodies[0]!.idx) : null;
  for (const body of bodies) {
    let gx = 0, gy = 0, gz = 0;
    for (const source of sources) {
      if (source.idx === body.idx) continue;
      const dx = source.x - body.x, dy = source.y - body.y, dz = source.z - body.z;
      const r2 = dx * dx + dy * dy + dz * dz;
      if (!r2) continue;
      const factor = state.G * source.m / (r2 * Math.sqrt(r2));
      gx += dx * factor; gy += dy * factor; gz += dz * factor;
    }
    body.gax = gx; body.gay = gy; body.gaz = gz;
    body.ax = gx + body.ngax; body.ay = gy + body.ngay; body.az = gz + body.ngaz;
    state.bodyOrbit.set(String(body.idx), computeDisplayOrbit(body, primary));
  }
}

function displayStateForBody(raw: any, meta: any, frame: any) {
  const body = tableBaseState(raw, meta);
  const reference = frame.refIdx == null ? null : bodyStateByIdx(frame.refIdx);
  for (const key of ["x", "y", "z", "vx", "vy", "vz", "ax", "ay", "az", "gax", "gay", "gaz", "ngax", "ngay", "ngaz"]) {
    body[key] = relativeComponent(body, reference, key);
  }
  return body;
}

function buildDisplayTableMaps() {
  const displayBodyState: AnyRecord = {};
  const displayBodyOrbit: AnyRecord = {};
  const displayFrames: AnyRecord = {};
  const byId = new Map<string, number>();
  const sources: MassiveReference[] = [];
  for (const meta of state.bodies) {
    const idx = Number(meta.idx);
    for (const id of bodyIdCandidates(meta)) if (!byId.has(id)) byId.set(id, idx);
    const mass = bodyMass(meta);
    if (mass > 0) {
      const point = currentBodyPoint(idx);
      if (point) sources.push({ idx, mass, point });
    }
  }
  for (const meta of state.bodies) {
    const key = String(meta.idx);
    const raw = bodyStateByIdx(meta.idx);
    const frame = resolveDisplayFrame(meta, byId, sources);
    const reference = frame.refIdx == null ? null : bodyStateByIdx(frame.refIdx);
    displayBodyState[key] = displayStateForBody(raw, meta, frame);
    displayBodyOrbit[key] = reference ? computeDisplayOrbit(tableBaseState(raw, meta), reference) : nullOrbit();
    displayFrames[key] = frame;
  }
  return { displayBodyState, displayBodyOrbit, displayFrames };
}

function sameTime(a: any, b: any) {
  if (a == null || b == null) return false;
  const aa = Number(a);
  const bb = Number(b);
  if (!Number.isFinite(aa) || !Number.isFinite(bb)) return false;
  const scale = Math.max(1, Math.abs(aa), Math.abs(bb));
  return Math.abs(aa - bb) <= scale * 1.0e-9;
}

function interpolatePoint(a: any, b: any, time: any) {
  const t0 = Number(a?.t);
  const t1 = Number(b?.t);
  const target = Number(time);
  if (!Number.isFinite(t0) || !Number.isFinite(t1) || !Number.isFinite(target) || sameTime(t0, t1)) return null;
  const alpha = (target - t0) / (t1 - t0);
  if (alpha < -1.0e-9 || alpha > 1.0 + 1.0e-9) return null;
  return {
    x: num(a.x) + (num(b.x) - num(a.x)) * alpha,
    y: num(a.y) + (num(b.y) - num(a.y)) * alpha,
    z: num(a.z) + (num(b.z) - num(a.z)) * alpha,
    t: target,
  };
}

function trailPointAtTime(trail: any, time: any) {
  if (!Array.isArray(trail) || trail.length === 0 || time == null) return null;
  let lo = 0;
  let hi = trail.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const mt = Number(trail[mid]?.t);
    if (!Number.isFinite(mt)) break;
    if (sameTime(mt, time)) return trail[mid];
    if (mt < time) lo = mid + 1;
    else hi = mid - 1;
  }
  if (hi >= 0 && lo < trail.length && !trail[lo].break_before) return interpolatePoint(trail[hi], trail[lo], time);
  if (lo < trail.length && sameTime(trail[lo]?.t, time)) return trail[lo];
  if (hi >= 0 && sameTime(trail[hi]?.t, time)) return trail[hi];
  return null;
}

function focusCenterPoint() {
  if (config.focusBodyIdx == null) return { x: 0, y: 0, z: 0 };
  const focus = currentBodyPoint(config.focusBodyIdx);
  if (!focus) return { x: 0, y: 0, z: 0 };
  return subtractPoint(focus, currentReferencePoint());
}

function referencePointForTrail(trail: any, index: any) {
  if (config.referenceBodyIdx == null) return null;
  const refTrail = state.trails.get(String(config.referenceBodyIdx)) || [];
  const point = trail?.[index];
  if (point && point.t != null) {
    const matched = trailPointAtTime(refTrail, point.t);
    if (matched) return matched;
  }
  return currentReferencePoint();
}

function toReferencePoint(point: any, trail: any = null, index: any = 0) {
  const ref = trail ? referencePointForTrail(trail, index) : currentReferencePoint();
  return subtractPoint(point, ref);
}

function motionVectorFromTrail(point: any, trail: any) {
  if (!point || !Array.isArray(trail) || trail.length < 2) return null;
  const currentT = Number(point.t != null ? point.t : state.simTime);
  if (!Number.isFinite(currentT)) return null;
  let previous = null;
  let previousIndex = -1;
  for (let i = trail.length - 1; i >= 0; i -= 1) {
    const candidate = trail[i];
    if (candidate?.break_before && candidate.t >= currentT) break;
    const candidateT = Number(candidate?.t);
    if (!candidate || !Number.isFinite(candidateT) || candidateT >= currentT - 1.0e-9) continue;
    previous = candidate;
    previousIndex = i;
    break;
  }
  if (!previous) return null;
  const currentRel = toReferencePoint(point);
  const previousRel = toReferencePoint(previous, trail, previousIndex);
  const motion = subtractPoint(currentRel, previousRel);
  return vectorLengthSq(motion) > 1.0e-30 ? motion : null;
}

const trailAliases = new Map<Map<string, AnyRecord>, Map<string, AnyRecord>>();
function trailForBody(trails: Map<string, AnyRecord>, idx: any) {
  if (!trails.size) return null;
  const direct = trails.get(String(idx));
  const meta = bodyMetaByIdx(idx);
  if (direct && futureTrailLength(direct) > 0 && (!meta || !direct.id || normalizeBodyId(direct.id) === normalizeBodyId(meta.id))) return direct;
  if (!meta) return direct || null;
  const targetId = normalizeBodyId(meta.id);
  let byId = trailAliases.get(trails);
  if (!byId) {
    byId = new Map();
    for (const trail of trails.values()) {
      const id = normalizeBodyId(trail.id);
      if (futureTrailLength(trail) > 0 && !byId.has(id)) byId.set(id, trail);
    }
    trailAliases.set(trails, byId);
  }
  return byId.get(targetId) || direct || null;
}

function futureTrailForBody(idx: any) { return trailForBody(state.futureTrails, idx); }
function maneuverTrailForBody(idx: any) {
  return trailForBody(state.maneuverTrails, idx);
}

function sameFutureTime(a: any, b: any) {
  if (a == null || b == null) return false;
  const scale = Math.max(1, Math.abs(a), Math.abs(b));
  return Math.abs(a - b) <= scale * 1.0e-9;
}

function interpolateFuturePoint(left: any, right: any, time: any) {
  if (!left || !right || time == null) return null;
  const leftTime = Number(left.t);
  const rightTime = Number(right.t);
  const targetTime = Number(time);
  if (!Number.isFinite(leftTime) || !Number.isFinite(rightTime) || !Number.isFinite(targetTime)) return null;
  if (sameFutureTime(leftTime, targetTime)) return left;
  if (sameFutureTime(rightTime, targetTime)) return right;
  const span = rightTime - leftTime;
  if (!Number.isFinite(span) || Math.abs(span) <= 1.0e-12) return null;
  const alpha = (targetTime - leftTime) / span;
  if (alpha < 0 || alpha > 1) return null;
  return {
    t: targetTime,
    x: left.x + (right.x - left.x) * alpha,
    y: left.y + (right.y - left.y) * alpha,
    z: left.z + (right.z - left.z) * alpha,
  };
}

function futurePointForBodyAt(idx: any, time: any) {
  return futurePointForTrailAt(futureTrailForBody(idx), time);
}

function futurePointForTrailAt(trail: any, time: any, leftLimit = false): AnyRecord | null {
  const length = futureTrailLength(trail);
  if (length <= 0 || time == null) return null;
  if (trail.width === 7 && trail.kind !== "uniform") {
    // Exact-time seeks select the outgoing tangent. A segment ending at an
    // impulse asks for the incoming tangent instead.
    const index = leftLimit ? futureLowerBound(trail,time) : futureUpperBound(trail,time);
    if (leftLimit && index < length && futurePointTime(trail,index) === time) return futurePointAt(trail,index);
    if (index && futurePointTime(trail,index-1) === time) return futurePointAt(trail,index-1);
    if (!index || index === length) return null;
    return hermiteAt(futurePointAt(trail,index-1), futurePointAt(trail,index), time);
  }
  let lo = 0;
  let hi = length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const mt = futurePointTime(trail, mid);
    if (sameFutureTime(mt, time)) return futurePointAt(trail, mid);
    if (mt < time) lo = mid + 1;
    else hi = mid - 1;
  }
  if (lo < length && sameFutureTime(futurePointTime(trail, lo), time)) return futurePointAt(trail, lo);
  if (hi >= 0 && sameFutureTime(futurePointTime(trail, hi), time)) return futurePointAt(trail, hi);
  if (hi >= 0 && lo < length) return interpolateFuturePoint(futurePointAt(trail, hi), futurePointAt(trail, lo), time);
  return null;
}

function createFutureFrameTransform() {
  const focus = focusCenterPoint();
  const currentReference = currentReferencePoint();
  const hasReference = config.referenceBodyIdx != null;
  const referenceTrail = hasReference ? futureTrailForBody(config.referenceBodyIdx) : null;
  const references = new Map<any, AnyRecord | null>();
  let fallbackCount = 0;
  // Independent body grids may have no shared times. Retain at most one
  // reference-sized grid plus a live anchor, rather than all bodies' queries.
  const referenceCacheLimit = futureTrailLength(referenceTrail) + 1;

  function referenceAt(time: number, leftLimit = false) {
    let reference: AnyRecord | null = null;
    if (hasReference) {
      // Exact keys only: interpolation tolerance stays in the original lookup.
      // Cache misses too, but apply the current-frame fallback without rounding.
      let predicted = leftLimit ? undefined : references.get(time);
      if (predicted === undefined) {
        predicted = futurePointForTrailAt(referenceTrail, time, leftLimit);
        if (!leftLimit && references.size < referenceCacheLimit) references.set(time, predicted);
      }
      reference = predicted || currentReference;
      if (!predicted) fallbackCount++;
    }
    return reference;
  }
  function toReference(point: any) {
    return subtractPoint(point, referenceAt(point.t));
  }
  function toKnot(point: TrailKnot, leftLimit = false): TrailKnot {
    const ref = referenceAt(point.t,leftLimit);
    const position = subtractPoint(subtractPoint(point,ref),focus);
    return {x:position.x,y:position.y,z:position.z,t:point.t,
      vx:point.vx-num(ref?.vx), vy:point.vy-num(ref?.vy), vz:point.vz-num(ref?.vz)};
  }

  return {
    focus, referenceTrail, currentReference,
    get fallbackCount() { return fallbackCount; },
    toReference, toKnot,
    // Keep both FP64 subtractions in this order, before Float32 output storage.
    toView: (point: any) => subtractPoint(toReference(point), focus),
  };
}

function futureLowerBound(trail: any, time: any) {
  let lo = 0;
  let hi = futureTrailLength(trail);
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    const mt = futurePointTime(trail, mid);
    if ((mt == null ? -Infinity : mt) < time) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function futureUpperBound(trail: any, time: any) {
  let lo = 0;
  let hi = futureTrailLength(trail);
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    const mt = futurePointTime(trail, mid);
    if ((mt == null ? Infinity : mt) <= time) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function sampleWindow(source: any, first: any, last: any, maxPoints: any) {
  const count = last - first + 1;
  if (count <= 0) return [];
  const limit = Math.max(2, Math.floor(maxPoints || count));
  const stride = Math.max(1, Math.ceil(count / limit));
  const out = [];
  const getPoint = Array.isArray(source) ? (index: any) => source[index] : (index: any) => futurePointAt(source, index);
  for (let i = first; i <= last; i += stride) {
    const point = getPoint(i);
    if (point) out.push(point);
  }
  if ((last - first) % stride !== 0) {
    const lastPoint = getPoint(last);
    if (lastPoint) out.push(lastPoint);
  }
  return out;
}

function futureWindow(trail: any, length: number, start: number, end: number) {
  let first = futureLowerBound(trail, start - 1.0e-9);
  let last = futureUpperBound(trail, end + 1.0e-9) - 1;
  if (last - first + 1 < 2 && length >= 2) {
    const anchor = Math.min(Math.max(first, 1), length - 1);
    first = anchor - 1;
    last = anchor;
  }
  return { first, last };
}

type FutureTransform = ReturnType<typeof createFutureFrameTransform>;
type ForecastLine = { lines: Float32Array[]; extent: number };
interface CachedForecast {
  idx: number | string; first: number; last: number; clip: number; samples: number;
  scale: number; origin: typeof renderOrigin; focus: AnyRecord;
  referenceTrail: AnyRecord | null; referenceIdx: number | string | null;
  fallback: boolean; reference: AnyRecord | null;
  tailExtent: number; line: Float32Array;
}
const forecastLines = new WeakMap<object, CachedForecast>();
interface HermiteGeometry {
  parts: Array<{points: Float32Array; times: Float64Array}>;
  extent: number;
}
const hermiteForecasts = new WeakMap<object, {
  start: number; end: number; scale: number; pixels: number; fallback: boolean;
  focus: AnyRecord; reference: AnyRecord | null; referenceTrail: AnyRecord | null; referenceIdx: any;
  origin: typeof renderOrigin; geometry: HermiteGeometry; line: ForecastLine;
}>();
function samePosition(a: AnyRecord | null, b: AnyRecord | null) {
  return a?.x === b?.x && a?.y === b?.y && a?.z === b?.z;
}

function hermiteGeometry(trail: AnyRecord, view: FutureTransform, scale: number, pixels: number): HermiteGeometry {
  const knots: TrailKnot[] = [];
  const reference = view.referenceTrail;
  let refIndex = reference ? futureUpperBound(reference,futurePointTime(trail,0)) : 0;
  const refCount = futureTrailLength(reference);
  const count = futureTrailLength(trail);
  for (let i=0; i+1<count; i++) {
    const a: TrailKnot = futurePointAt(trail,i), b: TrailKnot = futurePointAt(trail,i+1);
    if (b.t <= a.t) continue;
    const at = (t: number) => t === a.t ? a : t === b.t ? b : hermiteAt(a,b,t);
    const add = (t: number, left: boolean) => {
      const knot = view.toKnot(at(t),left);
      const prev = knots.at(-1);
      if (prev && prev.t === t && samePosition(prev,knot) && prev.vx === knot.vx &&
          prev.vy === knot.vy && prev.vz === knot.vz) return;
      knots.push(knot);
    };
    add(a.t,false);
    // The difference of two cubics is cubic only between knots of both grids.
    while (refIndex < refCount && futurePointTime(reference,refIndex) < b.t) {
      const t = futurePointTime(reference,refIndex++);
      if (t <= a.t) continue;
      add(t,true);
      add(t,false);
    }
    add(b.t,true);
  }
  const parts: HermiteGeometry["parts"] = [];
  let values: number[] = [], times: number[] = [], vertices = 0, extent = 0;
  const flush = () => {
    if (times.length >= 2) parts.push({points:new Float32Array(values), times:new Float64Array(times)});
    values = [];
    times = [];
  };
  const append = ([x,y,z]: [number,number,number], time: number) => {
    extent = Math.max(extent,Math.abs(x),Math.abs(y),Math.abs(z));
    values.push(x*scale-renderOrigin[0],z*scale-renderOrigin[1],-y*scale-renderOrigin[2]);
    times.push(time);
    vertices++;
  };
  if (knots.length) append([knots[0]!.x,knots[0]!.y,knots[0]!.z],knots[0]!.t);
  // Reserve one vertex per remaining control point so a close-up never drops
  // the periapsis, a later impulse or the far end of the trajectory.
  const maxVertices = 4096;
  for (let i=1; i<knots.length && vertices<maxVertices; i++) {
    const a = knots[i-1]!, b = knots[i]!;
    if (a.t === b.t) {
      if (!samePosition(a,b)) { flush(); append([b.x,b.y,b.z],b.t); }
      continue;
    }
    flattenHermite(a,b,.5*pixels/scale,maxVertices-vertices-(knots.length-i-1),append);
  }
  flush();
  return {parts,extent};
}

function projectedHermite(trail: AnyRecord, view: FutureTransform, start: number, end: number, scale: number): ForecastLine {
  start = Math.max(start,futurePointTime(trail,0));
  end = Math.min(end,futurePointTime(trail,futureTrailLength(trail)-1));
  if (end <= start) return {lines:[],extent:0};
  const pixels = config.tessellationUnitsPerPx;
  let cache = hermiteForecasts.get(trail);
  if (!cache || cache.scale !== scale || cache.pixels !== pixels || cache.origin !== renderOrigin ||
      !samePosition(cache.focus,view.focus) || cache.referenceIdx !== config.referenceBodyIdx ||
      cache.referenceTrail !== view.referenceTrail || (cache.fallback && !samePosition(cache.reference,view.currentReference))) {
    const misses = view.fallbackCount;
    const geometry = hermiteGeometry(trail,view,scale,pixels);
    cache = {scale,pixels,geometry,origin:renderOrigin,focus:view.focus,referenceIdx:config.referenceBodyIdx,
      reference:view.currentReference,referenceTrail:view.referenceTrail,fallback:misses !== view.fallbackCount,
      start:NaN,end:NaN,line:{lines:[],extent:0}};
    hermiteForecasts.set(trail,cache);
  }
  if (cache.start === start && cache.end === end) return cache.line;
  const lines: Float32Array[] = [];
  // Only the first/last displayed vertices depend on the advancing clock.
  // Reuse the Bézier subdivision and retain full, unclipped parts by reference.
  for (const {points,times} of cache.geometry.parts) {
    const lo = Math.max(start,times[0]!), hi = Math.min(end,times[times.length-1]!);
    if (hi <= lo) continue;
    if (lo === times[0] && hi === times[times.length-1]) { lines.push(points); continue; }
    let first = 0, last = times.length-1;
    while (times[first]! <= lo) first++;
    while (times[last]! >= hi) last--;
    const coordinates = new Float32Array((2+last-first+1)*3);
    const endpoint = (t: number, index: number, offset: number, left: boolean) => {
      if (times[index] === t) coordinates.set(points.subarray(index*3,index*3+3),offset);
      else {
        const knot = futurePointForTrailAt(trail,t,left) as TrailKnot;
        writeVec(coordinates,offset,view.toKnot(knot,left),scale,renderOrigin);
      }
    };
    endpoint(lo,first-1,0,false);
    coordinates.set(points.subarray(first*3,(last+1)*3),3);
    endpoint(hi,last+1,coordinates.length-3,true);
    lines.push(coordinates);
  }
  cache.start = start;
  cache.end = end;
  return cache.line = {lines,extent:cache.geometry.extent};
}

function projectedForecast(idx: number | string, current: AnyRecord | null, view: FutureTransform, scale: number): ForecastLine {
  const trail = futureTrailForBody(idx);
  const settings = trajectorySettingsForBody(idx);
  const length = futureTrailLength(trail);
  if (!trail || !length || settings.futureHorizon <= 0) return { lines: [], extent: 0 };
  const timed = futurePointTime(trail, 0) != null;
  const start = num(state.simTime);
  const trailEnd = futurePointTime(trail, length-1);
  if (trail.adaptive && trailEnd < start) return { lines: [], extent: 0 };
  const turns = config.defaultTrajectory.futureMode ?? (trail.turns ? "turns" : "horizon");
  const end = trail.adaptive && turns === "turns" ? trailEnd : start + settings.futureHorizon;
  if (trail.width === 7 && trail.kind !== "uniform") return projectedHermite(trail,view,start,end,scale);
  const { first, last } = timed ? futureWindow(trail, length, start, end) : { first: 0, last: length - 1 };
  const anchor = timed && current ? { ...current, t: start } : null;
  const cutoff = start + Math.max(1, Math.abs(start)) * 1.0e-9;
  const retain = timed && last-first >= 15 && !trail.events?.length;
  const clip = retain && anchor ? futureUpperBound(trail, cutoff) : -1;
  const previous = retain ? forecastLines.get(trail) : undefined;
  if (previous && previous.idx === idx && previous.first === first && previous.last === last &&
      previous.clip === clip && previous.samples === settings.futureSamples && previous.scale === scale &&
      previous.origin === renderOrigin && previous.referenceTrail === view.referenceTrail &&
      previous.referenceIdx === config.referenceBodyIdx && samePosition(previous.focus, view.focus) &&
      (!previous.fallback || samePosition(previous.reference, view.currentReference))) {
    let extent = previous.tailExtent;
    if (anchor) {
      const projected = view.toView(anchor);
      writeVec(previous.line, 0, projected, scale, renderOrigin);
      extent = extentOfPoint(extent, projected);
    }
    return { lines: [previous.line], extent };
  }

  let windowPoints = sampleWindow(trail, first, last, trail.adaptive ? last-first+1 : settings.futureSamples);
  const events = timed ? (trail.events || []).filter((event: any) => event.time_s >= start && event.time_s <= end) : [];
  if (events.length) {
    const eventTimes = new Set(events.map((event: any) => event.time_s));
    windowPoints = windowPoints.filter((point: any) => !eventTimes.has(point.t));
    for (const event of events) for (const side of ["left", "right"]) {
      const point = event[side][trail.id]?.[0];
      if (point) windowPoints.push({ t: event.time_s, x: point[0], y: point[1], z: point[2] });
    }
    windowPoints.sort((a: any, b: any) => a.t-b.t);
  }
  if (anchor) windowPoints = [anchor, ...windowPoints.filter(point => point.t == null || point.t > cutoff)];
  const lines: Float32Array[] = [];
  let tailExtent = 0, headExtent = 0, firstPoint = 0;
  let fallbackStart = view.fallbackCount;
  for (let stop = 1; stop <= windowPoints.length; stop++) {
    if (stop < windowPoints.length && windowPoints[stop].t > windowPoints[stop-1].t) continue;
    const line = stop-firstPoint >= 2 ? new Float32Array((stop-firstPoint)*3) : null;
    for (let i=firstPoint; i<stop; i++) {
      const p = view.toView(windowPoints[i]);
      if (anchor && i === 0) {
        headExtent = extentOfPoint(0, p);
        fallbackStart = view.fallbackCount;
      } else tailExtent = extentOfPoint(tailExtent, p);
      if (line) writeVec(line, 3*(i-firstPoint), p, scale, renderOrigin);
    }
    if (line) lines.push(line);
    firstPoint = stop;
  }
  // Only a contiguous, event-free grid has a single independently replaceable live anchor.
  if (retain && lines.length === 1 && lines[0]!.length === windowPoints.length*3) {
    forecastLines.set(trail, { idx, first, last, clip, samples: settings.futureSamples, scale, origin: renderOrigin,
      focus: view.focus, referenceTrail: view.referenceTrail, referenceIdx: config.referenceBodyIdx,
      fallback: fallbackStart !== view.fallbackCount, reference: view.currentReference, tailExtent, line: lines[0]! });
  }
  return { lines, extent: Math.max(headExtent, tailExtent) };
}

function visibleManeuverPoints(idx: any) {
  const trail = maneuverTrailForBody(idx);
  const length = futureTrailLength(trail);
  if (length <= 0) return [];
  const out = [];
  for (let i = 0; i < length; i += 1) {
    const point = futurePointAt(trail, i);
    if (point) out.push(point);
  }
  return out;
}

function futureMotionVectorForBodyAt(idx: any, time: any, toFutureViewPoint: (point: any) => AnyRecord) {
  const trail = futureTrailForBody(idx);
  const length = futureTrailLength(trail);
  if (length < 2 || time == null) return null;
  let lo = 0;
  let hi = length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const mt = futurePointTime(trail, mid);
    if (sameFutureTime(mt, time)) {
      const left = futurePointAt(trail, Math.max(0, mid - 1));
      const right = futurePointAt(trail, Math.min(length - 1, mid + 1));
      if (left && right && left !== right) return subtractPoint(toFutureViewPoint(right), toFutureViewPoint(left));
      return null;
    }
    if (mt < time) lo = mid + 1;
    else hi = mid - 1;
  }
  const left = hi >= 0 ? futurePointAt(trail, hi) : null;
  const right = lo < length ? futurePointAt(trail, lo) : null;
  if (!left || !right || left === right) return null;
  return subtractPoint(toFutureViewPoint(right), toFutureViewPoint(left));
}

function seekPreviewTargetTime() { return config.seekPreviewTargetTime; }

function buildSeekPreviewEntries() {
  const targetTime = seekPreviewTargetTime();
  if (targetTime == null) return [];
  const entries = [];
  for (const meta of state.bodies) {
    const point = futurePointForBodyAt(meta.idx, targetTime);
    if (!point) continue;
    entries.push({
      meta,
      point: { ...point, t: targetTime } as AnyRecord,
      currentBody: state.bodyState.get(String(meta.idx)) || null,
    });
  }
  return entries;
}

function normalizeFuturePoint(point: any): AnyRecord | null {
  if (Array.isArray(point)) {
    if (point.length >= 4) return { t: num(point[0]), x: num(point[1]), y: num(point[2]), z: num(point[3]) };
    if (point.length >= 3) return { t: null, x: num(point[0]), y: num(point[1]), z: num(point[2]) };
    return null;
  }
  if (!point || typeof point !== "object") return null;
  const pos = point.position || point.pos;
  if (Array.isArray(pos) && pos.length >= 3) {
    return { t: num(point.t != null ? point.t : point.time), x: num(pos[0]), y: num(pos[1]), z: num(pos[2]) };
  }
  return { t: num(point.t != null ? point.t : point.time), x: num(point.x), y: num(point.y), z: num(point.z) };
}

function applyFutureMetadata(packet: any) {
  state.futureAvailableHorizon = num(packet.horizon);
  state.futureDt = num(packet.dt);
  state.futureSourceTime = num(packet.t0 != null ? packet.t0 : packet.t, state.simTime);
  state.version += 1;
  scheduleViewer(!displayClock);
  scheduleTable(true);
}

function decodeFutureTrailsBinary(buffer: any) {
  const bytes = buffer instanceof ArrayBuffer ? new Uint8Array(buffer) : new Uint8Array(buffer.buffer, buffer.byteOffset || 0, buffer.byteLength);
  if (bytes.byteLength < FUTURE_PREFIX_BYTES) return null;
  const magic = decoder.decode(bytes.subarray(0, 8));
  if (magic !== FUTURE_MAGIC && magic !== HERMITE_MAGIC) return null;
  const width = magic === HERMITE_MAGIC ? 7 : 4;
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const headerLen = view.getUint32(8, true);
  const dataOffset = view.getUint32(12, true);
  if (headerLen <= 0 || dataOffset < FUTURE_PREFIX_BYTES + headerLen || dataOffset > bytes.byteLength) return null;
  const headerText = decoder.decode(bytes.subarray(FUTURE_PREFIX_BYTES, FUTURE_PREFIX_BYTES + headerLen));
  const header = JSON.parse(headerText);
  if ((bytes.byteOffset + dataOffset) % 8 !== 0) return null;
  if ((bytes.byteLength-dataOffset) % (width*8) !== 0 || !Array.isArray(header.trails)) return null;
  const valueCount = (bytes.byteLength-dataOffset) / 8;
  if (header.trails.some((t: any) => !Number.isSafeInteger(t.offset) || !Number.isSafeInteger(t.count) ||
      t.offset < 0 || t.count < 0 || t.offset+t.count > valueCount/width)) return null;
  const data = new Float64Array(bytes.buffer, bytes.byteOffset + dataOffset, valueCount);
  return { header, data, width };
}

function applyFutureTrailsBinary(buffer: any) {
  const decoded = decodeFutureTrailsBinary(buffer);
  if (!decoded) return false;
  const { header, data, width } = decoded;
  const events = sealTrajectoryEvents(header.trajectory_events, header.trails.map((t: any) => t.id), data.length/width);
  state.futureTrails.clear();
  for (const trail of header.trails || []) {
    let idx = Number(trail.idx != null ? trail.idx : (trail.source_index != null ? trail.source_index : trail.sourceIndex));
    const id = trail.id || trail.body_id || trail.bodyId;
    if (!Number.isFinite(idx) && id) {
      const matched = state.bodies.find((body) => normalizeBodyId(body.id) === normalizeBodyId(id));
      if (matched) idx = matched.idx;
    }
    if (!Number.isFinite(idx)) continue;
    state.futureTrails.set(String(idx), {
      id: id || bodyName(idx),
      kind: trail.kind || "prediction",
      offset: Math.max(0, Math.floor(num(trail.offset))),
      adaptive: trail.kind !== "uniform" && String(header.sampling_kind ?? "").startsWith("sim-core-adaptive"),
      width,
      turns: header.future_mode === "adaptive_turns",
      count: Math.max(0, Math.floor(num(trail.count))),
      data,
      events,
    });
  }
  applyFutureMetadata(header);
  return true;
}

function appendTrailPoint(idx: any, trail: any, point: any) {
  if (!trail || !point) return;
  const settings = trajectorySettingsForBody(idx);
  const currentT = Number(point.t);
  const interval = Number(settings.trailSampleInterval) || 0;
  let last = trail.length ? trail[trail.length - 1] : null;
  if (last && Number.isFinite(currentT) && Number.isFinite(Number(last.t)) && currentT < Number(last.t) - 1.0e-9) {
    state.totalHistoryPoints -= trail.length;
    trail.length = 0;
    trail._lastSampleT = null;
    last = null;
  }
  const pushPoint = (next: any) => {
    trail.push(next);
    state.totalHistoryPoints += 1;
  };
  if (trail._breakNext) {
    point.break_before = true;
    trail._breakNext = false;
  }
  if (point.break_before || point.event_side || !Number.isFinite(currentT) || interval <= 0 || trail.length === 0) {
    point.sampled = true;
    pushPoint(point);
    if (Number.isFinite(currentT)) trail._lastSampleT = currentT;
    trimTrail(idx, trail);
    return;
  }
  if (!Number.isFinite(Number(trail._lastSampleT))) refreshTrailSampleTime(trail);
  const lastSampleT = Number(trail._lastSampleT);
  if (!Number.isFinite(lastSampleT) || currentT - lastSampleT >= interval - 1.0e-9) {
    point.sampled = true;
    if (last?.sampled === false) trail[trail.length - 1] = point;
    else pushPoint(point);
    trail._lastSampleT = currentT;
  } else if (last?.sampled === false) {
    point.sampled = false;
    trail[trail.length - 1] = point;
  } else {
    point.sampled = false;
    pushPoint(point);
  }
  trimTrail(idx, trail);
}

function trimTrail(idx: any, trail: any) {
  const settings = trajectorySettingsForBody(idx);
  if (trail && trail.length > settings.maxTrail) {
    const removed = trail.length - settings.maxTrail;
    trail.splice(0, removed);
    state.totalHistoryPoints -= removed;
    refreshTrailSampleTime(trail);
  }
}

function refreshTrailSampleTime(trail: any) {
  if (!trail) return;
  trail._lastSampleT = null;
  for (let i = trail.length - 1; i >= 0; i -= 1) {
    if (trail[i]?.sampled !== false && trail[i].t != null) {
      trail._lastSampleT = Number(trail[i].t);
      return;
    }
  }
}

function compactTrailByAge(idx: any, trail: any, now: any, force: any) {
  const settings = trajectorySettingsForBody(idx);
  if (!trail || trail.length < 3 || (!force && !settings.historyCompactEnabled)) return false;
  const nearAge = Math.max(0, num(settings.historyNearAge));
  const midAge = Math.max(nearAge, num(settings.historyMidAge, nearAge));
  const midInterval = Math.max(0, num(settings.historyMidInterval));
  const farInterval = Math.max(0, num(settings.historyFarInterval));
  const out = [];
  const lastKeys: AnyRecord = {};
  let changed = false;
  const tail = trail[trail.length - 1];
  for (const point of trail) {
    if (!point) continue;
    if (point.break_before || point.event_side || point === tail || point.t == null || point.sampled === false) {
      out.push(point);
      continue;
    }
    const t = Number(point.t);
    if (!Number.isFinite(t) || !Number.isFinite(now) || now < t) {
      out.push(point);
      continue;
    }
    const age = now - t;
    let interval = 0;
    let region = "near";
    if (age > midAge) {
      interval = farInterval;
      region = "far";
    } else if (age > nearAge) {
      interval = midInterval;
      region = "mid";
    }
    if (interval <= 0) {
      out.push(point);
      continue;
    }
    const key = `${region}:${Math.floor(t / interval)}`;
    if (lastKeys[region] !== key) {
      out.push(point);
      lastKeys[region] = key;
    } else {
      changed = true;
    }
  }
  if (changed) {
    state.totalHistoryPoints -= trail.length - out.length;
    inertialHistory.delete(trail);
    trail.length = 0;
    trail.push(...out);
    refreshTrailSampleTime(trail);
  }
  return changed;
}

function compactHistory(force: any) {
  const now = num(state.simTime);
  let changed = false;
  for (const [idx, trail] of state.trails.entries()) {
    if (compactTrailByAge(idx, trail, now, force)) changed = true;
    trimTrail(idx, trail);
  }
  if (changed) {
    scheduleViewer(force || !displayClock);
    scheduleTable(true);
  }
}

function maybeCompactHistory(now: any) {
  const t = Number(now);
  if (!Number.isFinite(t)) return;
  if (t + 1.0e-9 < config.nextHistoryCompactT) return;
  compactHistory(false);
  const far = Math.max(1, num(config.defaultTrajectory.historyFarInterval, 1));
  config.nextHistoryCompactT = t + Math.min(60, Math.max(5, far * 0.25));
}

function upsertBodyMeta(raw: any) {
  if (raw == null || raw.idx == null) return null;
  const idx = raw.idx;
  const previous = bodyMetaByIdx(idx);
  const tags = raw.tags && typeof raw.tags === "object" ? raw.tags : (previous?.tags || {});
  const meta = {
    id: raw.display_name || raw.id || previous?.id || `body ${idx}`,
    bodyId: raw.body_id || raw.bodyId || raw.id || previous?.bodyId || "",
    idx,
    m: raw.m != null ? raw.m : (previous?.m || 0),
    r: raw.r != null ? raw.r : (previous?.r || 0),
    tags,
    visual: raw.visual && typeof raw.visual === "object" ? raw.visual : previous?.visual,
    group: raw.group || tags.group || previous?.group || classifyBody(num(raw.m != null ? raw.m : previous?.m), tags),
  };
  if (JSON.stringify(previous || null) !== JSON.stringify(meta)) state.catalogVersion += 1;
  state.bodyMeta.set(String(idx), meta);
  if (!state.trails.has(String(idx))) state.trails.set(String(idx), []);
  return meta;
}

function rebuildBodiesFromMeta() {
  state.bodies = Array.from(state.bodyMeta.values()).sort((a, b) => num(a.idx) - num(b.idx));
}

let eventCursor = 0;
let nextReplayAt = 0;

function recoverEvents(sequence: number) {
  if (!state.streamInfo.sim_core_protocol || !Number.isSafeInteger(sequence) || sequence <= eventCursor
    || performance.now() < nextReplayAt) return;
  nextReplayAt = performance.now() + 1000;
  self.postMessage({ type: "event", event: { type: "sim_core_replay", after_sequence: eventCursor,
    stream_instance_id: state.streamInfo.stream_instance_id } });
}

function applyInit(packet: any) {
  if (packet.stream_instance_id !== state.streamInfo.stream_instance_id) eventCursor = 0;
  nextReplayAt = 0;
  if (packet.stream_instance_id !== state.streamInfo.stream_instance_id) state.energyHistory = [];
  liveLayout = appliedLayout = null;
  diagnosticsPending = false;
  kinematicLayout = Number.isInteger(packet.metadata_revision) ? {
    revision: packet.metadata_revision, kinematic: true,
    bodies: (packet.bodies || []).map((b: AnyRecord) => ({ ...b, display_name: b.id, id: b.body_id || b.id })),
  } : null;
  state.streamInfo = {
    sim_core_protocol: packet.sim_core_protocol,
    total_sim_entities: packet.total_sim_entities,
    displayed_entities: packet.displayed_entities,
    stream_instance_id: packet.stream_instance_id,
    context_revision: packet.context_revision,
    maneuver_capabilities: packet.maneuver_capabilities,
    units: packet.units,
    G: packet.G,
    position_scale: packet.position_scale,
    radius_scale: packet.radius_scale,
    time_basis: packet.time_basis && typeof packet.time_basis === "object" ? { ...packet.time_basis } : undefined,
  };
  recoverEvents(packet.event_sequence);
  state.G = num(packet.G, state.G);
  const previousFocus = config.focusBodyIdx;
  const previousReference = config.referenceBodyIdx;
  state.bodyMeta.clear();
  state.catalogVersion += 1;
  state.futureTrails.clear();
  for (const raw of packet.bodies || []) upsertBodyMeta(raw);
  rebuildBodiesFromMeta();
  const liveKeys = new Set(state.bodies.map((body) => String(body.idx)));
  for (const key of Array.from(state.bodyState.keys())) if (!liveKeys.has(key)) state.bodyState.delete(key);
  for (const key of Array.from(state.bodyOrbit.keys())) if (!liveKeys.has(key)) state.bodyOrbit.delete(key);
  for (const key of Object.keys(config.displayFrameOverrides)) if (!liveKeys.has(key)) delete config.displayFrameOverrides[key];
  for (const [key, trail] of Array.from(state.trails.entries())) {
    if (liveKeys.has(key)) continue;
    state.totalHistoryPoints -= trail.length;
    state.trails.delete(key);
  }
  if (!state.bodies.some((body) => sameBodyIndex(body.idx, previousFocus))) config.focusBodyIdx = null;
  if (!state.bodies.some((body) => sameBodyIndex(body.idx, previousReference))) config.referenceBodyIdx = null;
  state.version += 1;
  scheduleViewer(true);
  scheduleTable(true);
}

function applyState(packet: any, layout: LiveStateLayout | null = null) {
  if (state.streamInfo.sim_core_protocol) {
    state.streamInfo.total_sim_entities = packet.total_sim_entities;
    state.streamInfo.displayed_entities = packet.displayed_entities;
    recoverEvents(packet.event_sequence);
  }
  const updateCatalog = !layout || (!layout.kinematic && layout !== appliedLayout);
  diagnosticsPending = !!layout?.kinematic;
  const events = sealTrajectoryEvents(packet.trajectory_events,
    (packet.bodies || []).map((body: any) => body.body_id || body.id), (packet.bodies || []).length);
  state.simTime = num(packet.t, state.simTime);
  state.authoritativeTime = num(packet.authoritative_time_s, state.simTime);
  for (const raw of packet.bodies || []) {
    if (updateCatalog) upsertBodyMeta(raw);
    state.bodyState.set(String(raw.idx), raw);
    if (raw.orbit) state.bodyOrbit.set(String(raw.idx), raw.orbit);
    const trail = state.trails.get(String(raw.idx)) || [];
    if (packet.trajectory_break) trail._breakNext = true;
    state.trails.set(String(raw.idx), trail);
    const point = point3D(raw);
    point.t = state.simTime;
    for (const event of events) for (const side of ["left", "right"] as const) {
      const vector = event[side][raw.body_id || raw.id]![0];
      appendTrailPoint(raw.idx, trail, { t: event.time_s, x: vector[0], y: vector[1], z: vector[2], event_side: side });
    }
    if (!events.some(event => event.time_s === state.simTime)) appendTrailPoint(raw.idx, trail, point);
  }
  if (updateCatalog) rebuildBodiesFromMeta();
  appliedLayout = layout;
  maybeCompactHistory(state.simTime);
  const energyTime = packet.energy_time_s ?? state.simTime;
  if (packet.energy != null && state.energyHistory.at(-1)?.t !== energyTime) {
    state.energyHistory.push({ t: energyTime, energy: packet.energy });
    if (state.energyHistory.length > 500) state.energyHistory.shift();
  }
  state.version += 1;
  scheduleViewer(false);
  scheduleTable(false);
}

function applyFutureTrails(packet: any) {
  const events = sealTrajectoryEvents(packet.trajectory_events, (packet.trails || []).map((t: any) => t.id || t.body_id),
    (packet.trails || []).reduce((sum: number, trail: any) => sum+(trail.points || []).length, 0));
  state.futureTrails.clear();
  for (const trail of packet.trails || []) {
    let idx = Number(trail.idx != null ? trail.idx : (trail.source_index != null ? trail.source_index : trail.sourceIndex));
    const id = trail.id || trail.body_id || trail.bodyId;
    if (!Number.isFinite(idx) && id) {
      const matched = state.bodies.find((body) => normalizeBodyId(body.id) === normalizeBodyId(id));
      if (matched) idx = matched.idx;
    }
    if (!Number.isFinite(idx)) continue;
    state.futureTrails.set(String(idx), {
      id: id || bodyName(idx),
      kind: trail.kind || "prediction",
      points: (trail.points || []).map(normalizeFuturePoint).filter(Boolean),
      events,
    });
  }
  applyFutureMetadata(packet);
}

function applyManeuverPacket(packet: any) {
  const idx = Number(packet.source_index != null ? packet.source_index : packet.idx);
  const id = packet.body_id || packet.bodyId;
  if (!Number.isFinite(idx) && !id) {
    self.postMessage({ type: "event", event: packet });
    return;
  }
  let targetIdx = idx;
  if (!Number.isFinite(targetIdx) && id) {
    const matched = state.bodies.find((body) => normalizeBodyId(body.id) === normalizeBodyId(id));
    if (matched) targetIdx = matched.idx;
  }
  if (Number.isFinite(targetIdx) && packet.ok !== false && packet.trail && Array.isArray(packet.trail.points)) {
    const startTime = num(packet.start_time != null ? packet.start_time : packet.time, state.simTime);
    const dt = num(packet.trail.dt);
    const points = packet.trail.points.map((point: any, index: any) => {
      const normalized = normalizeFuturePoint(point);
      if (!normalized) return null;
      if (normalized.t == null && Number.isFinite(dt)) normalized.t = startTime + dt * index;
      return normalized;
    }).filter(Boolean);
    state.maneuverTrails.set(String(targetIdx), {
      id: id || bodyName(targetIdx),
      kind: packet.trail.kind || packet.type || "finite_burn_preview",
      burnId: packet.burn_id || null,
      points,
    });
    state.version += 1;
    scheduleViewer(true);
  }
  self.postMessage({ type: "event", event: packet });
}

function handleBinaryPacket(buffer: any) {
  try {
    if (buffer instanceof ArrayBuffer && isKinematicState(buffer)) {
      const packet = decodeLiveState(buffer, kinematicLayout);
      applyState(packet, kinematicLayout);
      if (state.streamInfo.sim_core_protocol) self.postMessage({ type: "event", event: {
        type: "kinematic_received", frame_sequence: packet.frame_sequence,
        stream_instance_id: state.streamInfo.stream_instance_id } });
    }
    else if (buffer instanceof ArrayBuffer && isLiveState(buffer)) applyState(decodeLiveState(buffer, liveLayout), liveLayout);
    else if (!applyFutureTrailsBinary(buffer)) throw new Error("Unsupported binary stream packet");
  } catch (error: any) {
    self.postMessage({ type: "parse_error", error: error?.message || String(error) });
  }
}

function applyRuntimeTiming(packet: any) {
  if (packet.output_role === "physical") return;
  const scale = num(packet.time_scale, state.runtimeTiming.time_scale);
  const fps = num(packet.output_fps, state.runtimeTiming.output_fps);
  const dt = num(packet.dt_out, state.runtimeTiming.dt_out);
  state.runtimeTiming = {
    time_scale: scale > 0 ? scale : state.runtimeTiming.time_scale,
    output_fps: fps > 0 ? fps : state.runtimeTiming.output_fps,
    dt_out: dt > 0 ? dt : state.runtimeTiming.dt_out,
    paused: Boolean(packet.paused),
  };
  self.postMessage({ type: "event", event: packet });
  scheduleTable(true);
}

function applyRuntimeSeek(packet: any) {
  const target = num(packet.target_time, NaN);
  if (packet.ok !== false && Number.isFinite(target)) {
    if (target !== packet.previous_time) {
      for (const trail of state.trails.values()) {
        const last = trail.at(-1);
        if (last && last.t === target) last.break_before = true;
        else trail._breakNext = true;
      }
      scheduleViewer(true);
    }
    state.simTime = state.authoritativeTime = target;
  }
  if (packet.ok !== false && "paused" in packet) {
    state.runtimeTiming = { ...state.runtimeTiming, paused: Boolean(packet.paused) };
  }
  self.postMessage({ type: "event", event: packet });
  scheduleTable(true);
}

function handlePacket(packet: any) {
  if (!packet || typeof packet !== "object") return;
  if (packet.type === "init") applyInit(packet);
  else if (packet.type === "sim_core_events" && packet.stream_instance_id === state.streamInfo.stream_instance_id) {
    if (!Array.isArray(packet.events) || !Number.isSafeInteger(packet.first_sequence)) return;
    for (const [i, event] of packet.events.entries()) {
      const seq = packet.first_sequence + i;
      if (seq !== eventCursor + 1) continue;
      eventCursor = seq;
      self.postMessage({ type: "event", event: { ...event, type: "sim_core_event", sequence: seq } });
    }
    if (packet.first_sequence <= eventCursor + 1) nextReplayAt = 0;
    recoverEvents(packet.event_sequence);
  }
  else if (packet.type === "body_visuals") {
    let changed = false;
    for (const row of packet.bodies || []) {
      const key = String(row.idx);
      const meta = state.bodyMeta.get(key);
      if (!meta || meta.bodyId !== row.body_id || !row.visual || typeof row.visual !== "object") continue;
      meta.visual = row.visual;
      const catalogRow = kinematicLayout?.bodies.find(b => b.idx === row.idx && b.body_id === row.body_id);
      if (catalogRow) catalogRow.visual = row.visual;
      const current = state.bodyState.get(key);
      if (current) current.visual = row.visual;
      changed = true;
    }
    if (changed) {
      state.catalogVersion += 1;
      state.version += 1;
      scheduleViewer(true);
      scheduleTable(true);
    }
    if (packet.request_id) self.postMessage({ type: "event", event: {
      type: "body_visuals", request_id: packet.request_id, ok: packet.ok, error: packet.error,
    } });
  }
  else if (packet.type === "state_layout") liveLayout = readStateLayout(packet);
  else if (packet.type === "state") applyState(packet);
  else if (packet.type === "future_trails") applyFutureTrails(packet);
  else if (packet.type === "runtime_timing") applyRuntimeTiming(packet);
  else if (packet.type === "runtime_seek") applyRuntimeSeek(packet);
  else if (packet.type === "collision" || packet.type === "command_ack") self.postMessage({ type: "event", event: packet });
  else if (packet.type === "end") {
    state.simTime = num(packet.t, state.simTime);
    scheduleTable(true);
  } else self.postMessage({ type: "event", event: packet });
}

function ingestText(text: any) {
  try {
    handlePacket(JSON.parse(text));
  } catch (error: any) {
    self.postMessage({ type: "parse_error", error: error?.message || String(error) });
  }
}

function extentOfPoint(extent: any, point: any) {
  return Math.max(extent, Math.abs(point.x), Math.abs(point.y), Math.abs(point.z));
}

function writeVec(out: Float32Array, offset: number, point: any, scale: number, origin = zeroOrigin) {
  const value = toSceneAxes([point.x,point.y,point.z]);
  out[offset] = value[0] * scale - origin[0];
  out[offset + 1] = value[1] * scale - origin[1];
  out[offset + 2] = value[2] * scale - origin[2];
}

function buildLineArray(points: any, transform: any, scale: number, first = 0, end = points.length) {
  const out = new Float32Array((end - first) * 3);
  for (let i = first; i < end; i++) writeVec(out, (i-first) * 3, transform(points[i], i), scale, renderOrigin);
  return out;
}

let automaticScale = 8;
const inertialHistory = new WeakMap<Trail, {
  first: TrailPoint; scale: number; origin: typeof renderOrigin; points: Float32Array;
  stable: number; extent: number; breaks: number[];
}>();

function startsHistorySegment(trail: Trail, index: number) {
  const point = trail[index]!;
  return point.break_before || (point.event_side === "right" && point.t === trail[index - 1]?.t);
}

function inertialHistorySegments(trail: Trail, scale: number) {
  const count = trail.length;
  let cache = inertialHistory.get(trail);
  if (!cache || cache.first !== trail[0] || cache.scale !== scale || cache.origin !== renderOrigin) {
    cache = { first: trail[0]!, scale, origin: renderOrigin, points: new Float32Array(3 * count),
      stable: 0, extent: 1, breaks: [] };
    inertialHistory.set(trail, cache);
  }
  if (cache.points.length < count * 3) {
    const grown = new Float32Array(Math.max(count * 3, cache.points.length * 2));
    grown.set(cache.points);
    cache.points = grown;
  }
  // Sampling can replace the live tail. Only the preceding vertices are immutable.
  for (let i = cache.stable; i < count - 1; i++) {
    const point = trail[i]!;
    writeVec(cache.points, i * 3, point, scale, renderOrigin);
    cache.extent = extentOfPoint(cache.extent, point);
    if (i > 0 && startsHistorySegment(trail, i)) cache.breaks.push(i);
  }
  cache.stable = count - 1;
  const tail = trail[count - 1]!;
  writeVec(cache.points, (count - 1) * 3, tail, scale, renderOrigin);
  const points = cache.points.subarray(0, count * 3);
  const ends = cache.breaks.slice();
  if (startsHistorySegment(trail, count - 1)) ends.push(count - 1);
  ends.push(count);
  const segments = [];
  let start = 0;
  for (const end of ends) {
    if (end - start >= 2) segments.push(points.subarray(start * 3, end * 3));
    start = end;
  }
  return {segments, extent: extentOfPoint(cache.extent, tail)};
}

function buildViewerFrame(): {frame: AnyRecord; transfers: ArrayBuffer[]} {
  trailAliases.clear();
  const futureTransform = createFutureFrameTransform();
  const fixedExtent = config.viewExtentOverride && config.viewExtentOverride > 0 ? config.viewExtentOverride : null;
  let fitExtent = fixedExtent ?? 1;
  const scale = fixedExtent ? 8 / fixedExtent : automaticScale;
  function measured(point: AnyRecord) {
    if (fixedExtent == null) fitExtent = extentOfPoint(fitExtent, point);
    return point;
  }
  const toFutureViewPoint = (point: any) => measured(futureTransform.toView(point));
  const currentReference = currentReferencePoint();
  const refTrail = config.referenceBodyIdx == null ? undefined : state.trails.get(String(config.referenceBodyIdx));
  const references = new Map<number, AnyRecord | null>();
  const toHistoryViewPoint = (point: any, history = false) => {
    let reference: AnyRecord | null = currentReference;
    if (history && refTrail?.length && point.t != null) {
      const cached = references.get(point.t);
      if (cached === undefined) {
        reference = trailPointAtTime(refTrail, point.t) || currentReference;
        if (references.size <= refTrail.length) references.set(point.t, reference);
      } else reference = cached;
    }
    return measured(subtractPoint(subtractPoint(point, reference), futureTransform.focus));
  };
  const count = state.bodies.length;
  const bodyPositions = new Float32Array(count * 3);
  const bodyRadii = new Float32Array(count);
  const bodyVelocities = new Float32Array(count * 3);
  const bodyRelativePositions = new Float32Array(count * 3);
  const bodyIdx = new Array(count);
  const bodyIds = new Array(count);
  const bodyGroups = new Array(count);
  const bodyVisuals = new Array(count);
  const historySegments: TrailSegment[] = [];
  const futureSegments: TrailSegment[] = [];
  const maneuverSegments: TrailSegment[] = [];
  const previewEntries = buildSeekPreviewEntries();
  const previewCount = previewEntries.length;
  const previewBodyPositions = new Float32Array(previewCount * 3);
  const previewBodyRadii = new Float32Array(previewCount);
  const previewBodyVelocities = new Float32Array(previewCount * 3);
  const previewBodyRelativePositions = new Float32Array(previewCount * 3);
  const previewBodyIdx = new Array(previewCount);
  const previewBodyIds = new Array(previewCount);
  const previewBodyGroups = new Array(previewCount);
  const previewBodyVisuals = new Array(previewCount);
  const transfers = [bodyPositions.buffer, bodyRadii.buffer, bodyVelocities.buffer, bodyRelativePositions.buffer];

  for (let i = 0; i < count; i += 1) {
    const meta = state.bodies[i];
    const key = String(meta.idx);
    const group = bodyGroup(meta);
    const currentBody = state.bodyState.get(key);
    const current = currentBodyPoint(meta.idx);
    const trail = state.trails.get(key) || [];
    const point = current || trail[trail.length - 1];
    bodyIdx[i] = meta.idx;
    bodyIds[i] = meta.id;
    bodyGroups[i] = group;
    bodyVisuals[i] = bodyVisual(currentBody, meta);
    bodyRadii[i] = currentRadius(current, meta, scale);
    if (point) {
      writeVec(bodyPositions, i * 3, toHistoryViewPoint(point), scale, renderOrigin);
      writeVec(bodyRelativePositions, i * 3, toReferencePoint(point), scale);
    }
    if (currentBody) {
      const motion = motionVectorFromTrail(point, trail) || relativeVelocityForBody(currentBody);
      writeVec(bodyVelocities, i * 3, motion, scale);
    }

    const showTrail = !state.streamInfo.sim_core_protocol || meta.tags?.fleet_representative
      || selectedTrails.has(key) || key in config.bodyTrajectory || sameBodyIndex(meta.idx, config.focusBodyIdx);
    if (showTrail && trail.length >= 2 && config.referenceBodyIdx == null && config.focusBodyIdx == null) {
      const history = inertialHistorySegments(trail, scale);
      if (!fixedExtent) fitExtent = Math.max(fitExtent, history.extent);
      history.segments.forEach((points, part) => historySegments.push({ idx: meta.idx, group, part, points }));
    } else if (showTrail && trail.length >= 2) {
      let first = 0, part = 0;
      for (let end = 1; end <= trail.length; end++) {
        if (end < trail.length && !startsHistorySegment(trail, end)) continue;
        if (end-first >= 2) {
          const points = buildLineArray(trail,
            (point: any) => toHistoryViewPoint(point, true), scale, first, end);
          historySegments.push({ idx: meta.idx, group, part: part++, points });
        } else toHistoryViewPoint(trail[first], true);
        first = end;
      }
    }

    const future = projectedForecast(meta.idx, current, futureTransform, scale);
    if (fixedExtent == null) fitExtent = Math.max(fitExtent, future.extent);
    future.lines.forEach((points, part) => futureSegments.push({ idx: meta.idx, group, part, points }));

    const maneuverPoints = visibleManeuverPoints(meta.idx);
    if (maneuverPoints.length >= 2) {
      const points = buildLineArray(maneuverPoints, futureTransform.toView, scale);
      const maneuverTrail = maneuverTrailForBody(meta.idx);
      maneuverSegments.push({ idx: meta.idx, group, kind: maneuverTrail?.kind || "finite_burn_preview", points });
    }
  }

  for (let i = 0; i < previewCount; i += 1) {
    const { meta, point, currentBody } = previewEntries[i];
    const group = bodyGroup(meta);
    previewBodyIdx[i] = meta.idx;
    previewBodyIds[i] = meta.id;
    previewBodyGroups[i] = group;
    previewBodyVisuals[i] = bodyVisual(currentBody, meta);
    previewBodyRadii[i] = currentRadius(currentBody, meta, scale);
    writeVec(previewBodyPositions, i * 3, toFutureViewPoint(point), scale, renderOrigin);
    writeVec(previewBodyRelativePositions, i * 3, futureTransform.toReference(point), scale);
    const tangent = point.vx == null ? null : futureTransform.toKnot(point as TrailKnot);
    const motion = tangent ? velocity3D(tangent)
      : futureMotionVectorForBodyAt(meta.idx, point.t, futureTransform.toView) || relativeVelocityForBody(currentBody || {});
    writeVec(previewBodyVelocities, i * 3, motion, scale);
  }
  if (previewCount > 0) {
    transfers.push(
      previewBodyPositions.buffer,
      previewBodyRadii.buffer,
      previewBodyVelocities.buffer,
      previewBodyRelativePositions.buffer,
    );
  }

  if (fixedExtent == null) {
    const nextScale = 8 / 2 ** Math.min(1023, Math.ceil(Math.log2(fitExtent)));
    if (scale !== nextScale) {
      automaticScale = nextScale;
      return buildViewerFrame();
    }
  }
  const frame = {
    focusOrigin: [futureTransform.focus.x, futureTransform.focus.y, futureTransform.focus.z],
    renderOrigin,
    version: state.version,
    simTime: state.simTime,
    authoritativeTime: state.authoritativeTime,
    G: state.G,
    fitExtent,
    scale,
    refName: config.referenceBodyIdx == null ? "inertial" : bodyName(config.referenceBodyIdx),
    focusName: config.focusBodyIdx == null ? "none" : bodyName(config.focusBodyIdx),
    bodyIdx,
    bodyIds,
    bodyGroups,
    bodyVisuals,
    bodyPositions,
    bodyRadii,
    bodyVelocities,
    bodyRelativePositions,
    historySegments,
    futureSegments,
    maneuverSegments,
    previewTargetTime: seekPreviewTargetTime(),
    previewBodyCount: previewCount,
    previewBodyIdx,
    previewBodyIds,
    previewBodyGroups,
    previewBodyVisuals,
    previewBodyPositions,
    previewBodyRadii,
    previewBodyVelocities,
    previewBodyRelativePositions,
    totalHistoryPoints: state.totalHistoryPoints,
    futureAvailableHorizon: state.futureAvailableHorizon || 0,
    futureDt: state.futureDt || 0,
  };
  return { frame, transfers };
}

function plainObjectFromMap(map: any) {
  const out: AnyRecord = {};
  for (const [key, value] of map.entries()) out[key] = value;
  return out;
}

function exportTrailMap() {
  const out: AnyRecord = {};
  for (const [key, trail] of state.trails.entries()) {
    out[key] = {
      points: Array.isArray(trail) ? trail.map((point) => ({ ...point })) : [],
      lastSampleT: trail?._lastSampleT ?? null,
    };
  }
  return out;
}

function exportFutureTrailMap() {
  const out: AnyRecord = {};
  for (const [key, trail] of state.futureTrails.entries()) {
    const points = [];
    const length = futureTrailLength(trail);
    for (let i = 0; i < length; i += 1) {
      const point = futurePointAt(trail, i);
      if (point) points.push(point);
    }
    out[key] = {
      id: trail?.id || bodyName(key),
      kind: trail?.kind || "prediction",
      points,
      adaptive: trail.adaptive,
      width: trail.width,
      turns: trail.turns,
      events: trail?.events,
    };
  }
  return out;
}

function exportManeuverTrailMap() {
  const out: AnyRecord = {};
  for (const [key, trail] of state.maneuverTrails.entries()) {
    const points = [];
    const length = futureTrailLength(trail);
    for (let i = 0; i < length; i += 1) {
      const point = futurePointAt(trail, i);
      if (point) points.push(point);
    }
    out[key] = {
      id: trail?.id || bodyName(key),
      kind: trail?.kind || "finite_burn_preview",
      burnId: trail?.burnId || null,
      points,
    };
  }
  return out;
}

function exportState(requestId: any = null) {
  updateKinematicDiagnostics();
  self.postMessage({
    type: "export_state",
    requestId,
    snapshot: {
      bodies: state.bodies.map((body) => ({ ...body })),
      bodyMeta: plainObjectFromMap(state.bodyMeta),
      bodyState: plainObjectFromMap(state.bodyState),
      bodyOrbit: plainObjectFromMap(state.bodyOrbit),
      trails: exportTrailMap(),
      futureTrails: exportFutureTrailMap(),
      maneuverTrails: exportManeuverTrailMap(),
      simTime: state.simTime,
      authoritativeTime: state.authoritativeTime,
      G: state.G,
      streamInfo: state.streamInfo,
      runtimeTiming: state.runtimeTiming,
      energyHistory: state.energyHistory.map((entry) => ({ ...entry })),
      futureAvailableHorizon: state.futureAvailableHorizon || 0,
      futureDt: state.futureDt || 0,
      futureSourceTime: state.futureSourceTime || state.simTime,
      version: state.version,
    },
  });
}

function importPlainMap(target: any, source: any) {
  target.clear();
  if (!source || typeof source !== "object") return;
  for (const [key, value] of Object.entries(source)) target.set(String(key), value);
}

function importTrails(source: any) {
  state.trails.clear();
  state.totalHistoryPoints = 0;
  if (!source || typeof source !== "object") return;
  for (const [key, encoded] of Object.entries(source) as Array<[string, any]>) {
    const points = Array.isArray(encoded) ? encoded : encoded?.points;
    const trail = (points || []).map((point: any) => ({ ...point })) as Trail;
    trail._lastSampleT = encoded && !Array.isArray(encoded) ? encoded.lastSampleT : null;
    state.trails.set(String(key), trail);
    const settings = trajectorySettingsForBody(key);
    if (trail.length > settings.maxTrail) {
      trail.splice(0, trail.length - settings.maxTrail);
    }
    refreshTrailSampleTime(trail);
    state.totalHistoryPoints += trail.length;
  }
}

function importFutureTrails(source: any) {
  state.futureTrails.clear();
  if (!source || typeof source !== "object") return;
  for (const [key, trail] of Object.entries(source) as Array<[string, any]>) {
    state.futureTrails.set(String(key), {
      id: trail?.id || bodyName(key),
      kind: trail?.kind || "prediction",
      points: Array.isArray(trail?.points) ? trail.points.map((point: any) => ({ ...point })) : [],
      adaptive: trail.adaptive,
      width: trail.width,
      turns: trail.turns,
      events: trail?.events || [],
    });
  }
}

function importManeuverTrails(source: any) {
  state.maneuverTrails.clear();
  if (!source || typeof source !== "object") return;
  for (const [key, trail] of Object.entries(source) as Array<[string, any]>) {
    state.maneuverTrails.set(String(key), {
      id: trail?.id || bodyName(key),
      kind: trail?.kind || "finite_burn_preview",
      burnId: trail?.burnId || null,
      points: Array.isArray(trail?.points) ? trail.points.map((point: any) => ({ ...point })) : [],
    });
  }
}

function importState(snapshot: any) {
  appliedLayout = null;
  if (!snapshot || typeof snapshot !== "object") return;
  state.bodies = Array.isArray(snapshot.bodies) ? snapshot.bodies.map((body: any) => ({ ...body })) : [];
  importPlainMap(state.bodyMeta, snapshot.bodyMeta);
  if (state.bodyMeta.size === 0) {
    for (const body of state.bodies) upsertBodyMeta(body);
  }
  importPlainMap(state.bodyState, snapshot.bodyState);
  importPlainMap(state.bodyOrbit, snapshot.bodyOrbit);
  importTrails(snapshot.trails);
  importFutureTrails(snapshot.futureTrails);
  importManeuverTrails(snapshot.maneuverTrails);
  state.simTime = num(snapshot.simTime, state.simTime);
  state.authoritativeTime = num(snapshot.authoritativeTime, state.simTime);
  state.G = num(snapshot.G, state.G);
  state.streamInfo = snapshot.streamInfo && typeof snapshot.streamInfo === "object" ? { ...snapshot.streamInfo } : {};
  if (snapshot.runtimeTiming && typeof snapshot.runtimeTiming === "object") state.runtimeTiming = { ...state.runtimeTiming, ...snapshot.runtimeTiming };
  state.energyHistory = Array.isArray(snapshot.energyHistory) ? snapshot.energyHistory.map((entry: any) => ({ ...entry })) : [];
  state.futureAvailableHorizon = num(snapshot.futureAvailableHorizon);
  state.futureDt = num(snapshot.futureDt);
  state.futureSourceTime = num(snapshot.futureSourceTime, state.simTime);
  state.version += 1;
  state.catalogVersion += 1;
  lastTableCatalogVersion = -1;
  rebuildBodiesFromMeta();
  scheduleViewer(true);
  scheduleTable(true);
}

function postViewer(force: any = false) {
  if (viewerTimer != null) {
    clearTimeout(viewerTimer);
    viewerTimer = null;
  }
  const now = performance.now();
  if (!force && now - lastViewerPostAt < config.viewerIntervalMs) {
    scheduleViewer(false);
    return;
  }
  lastViewerPostAt = now;
  viewerDirty = false;
  const { frame, transfers } = buildViewerFrame();
  const families = ["historySegments", "futureSegments", "maneuverSegments"] as const;
  families.forEach((family, index) => {
    const segments: TrailSegment[] = frame[family];
    if (trailWriters) frame[family] = trailWriters[index]!.encode(segments, transfers);
    else {
      // Direct readers get standalone complete frames, including retained Worker geometry.
      frame[family] = segments.map(segment => {
        const points = segment.points.slice();
        transfers.push(points.buffer);
        return { ...segment, points };
      });
    }
  });
  if (displayClock) {
    waitingForFrame = ++frameSequence;
    self.postMessage({ type: "viewer_frame", frame, sequence: waitingForFrame }, transfers);
  } else self.postMessage({ type: "viewer_frame", frame }, transfers);
}

function postTable(force: any = false) {
  if (tableTimer != null) {
    clearTimeout(tableTimer);
    tableTimer = null;
  }
  const now = Date.now();
  if (!force && now - lastTablePostAt < config.tableIntervalMs) {
    scheduleTable(false);
    return;
  }
  lastTablePostAt = now;
  updateKinematicDiagnostics();
  const displayMaps = buildDisplayTableMaps();
  const message: AnyRecord = {
    type: "table_frame",
    catalogVersion: state.catalogVersion,
    bodyState: plainObjectFromMap(state.bodyState),
    bodyOrbit: plainObjectFromMap(state.bodyOrbit),
    displayBodyState: displayMaps.displayBodyState,
    displayBodyOrbit: displayMaps.displayBodyOrbit,
    displayFrames: displayMaps.displayFrames,
    simTime: state.simTime,
    authoritativeTime: state.authoritativeTime,
    G: state.G,
    streamInfo: state.streamInfo,
    runtimeTiming: state.runtimeTiming,
    totalHistoryPoints: state.totalHistoryPoints,
    futureAvailableHorizon: state.futureAvailableHorizon || 0,
    futureDt: state.futureDt || 0,
    futureSourceTime: state.futureSourceTime || state.simTime,
    energyHistory: state.energyHistory,
  };
  if (state.catalogVersion !== lastTableCatalogVersion) {
    message.bodies = state.bodies;
    lastTableCatalogVersion = state.catalogVersion;
  }
  self.postMessage(message);
}

function scheduleViewer(force: any = false) {
  if (force) {
    postViewer(true);
    return;
  }
  if (displayClock) {
    viewerDirty = true;
    if (waitingForFrame) return;
  }
  if (viewerTimer != null) return;
  const wait = config.viewerIntervalMs - (performance.now() - lastViewerPostAt);
  if (displayClock && wait <= 0) postViewer(false);
  else viewerTimer = setTimeout(() => postViewer(false), Math.max(1, wait));
}

function scheduleTable(force: any = false) {
  if (force) {
    postTable(true);
    return;
  }
  if (tableTimer != null) return;
  const wait = Math.max(1, config.tableIntervalMs - (Date.now() - lastTablePostAt));
  tableTimer = setTimeout(() => postTable(false), wait);
}

function clearHistory() {
  for (const trail of state.trails.values()) {
    inertialHistory.delete(trail);
    trail.length = 0;
    trail._lastSampleT = null;
  }
  state.totalHistoryPoints = 0;
  scheduleViewer(true);
  scheduleTable(true);
}

function configure(next: any) {
  if (Array.isArray(next?.selectedTrails)) selectedTrails = new Set(next.selectedTrails);
  if (next?.defaultTrajectory) config.defaultTrajectory = sanitizeTrajectorySettings(next.defaultTrajectory, config.defaultTrajectory);
  if (next?.bodyTrajectory && typeof next.bodyTrajectory === "object") {
    const nextBody: Record<string, AnyRecord> = {};
    for (const [idx, settings] of Object.entries(next.bodyTrajectory)) nextBody[idx] = sanitizeTrajectorySettings(settings, config.defaultTrajectory);
    config.bodyTrajectory = nextBody;
  }
  if ("focusBodyIdx" in (next || {})) config.focusBodyIdx = next.focusBodyIdx;
  if ("referenceBodyIdx" in (next || {})) config.referenceBodyIdx = next.referenceBodyIdx;
  if ("displayFrameOverrides" in (next || {})) config.displayFrameOverrides = sanitizeDisplayFrameOverrides(next.displayFrameOverrides);
  if ("viewExtentOverride" in (next || {})) config.viewExtentOverride = next.viewExtentOverride;
  if ("seekPreviewTargetTime" in (next || {})) {
    const target = next.seekPreviewTargetTime;
    config.seekPreviewTargetTime = target != null && Number.isFinite(Number(target)) ? Number(target) : null;
  }
  if ("tableIntervalMs" in (next || {})) config.tableIntervalMs = next.tableIntervalMs;
  if ("viewerIntervalMs" in (next || {})) config.viewerIntervalMs = next.viewerIntervalMs;
  config.tableIntervalMs = Math.max(16, Math.floor(num(config.tableIntervalMs, 250)));
  config.viewerIntervalMs = Math.max(16, Math.floor(num(config.viewerIntervalMs, 50)));
  for (const [idx, trail] of state.trails.entries()) {
    trimTrail(idx, trail);
    refreshTrailSampleTime(trail);
  }
  scheduleViewer(true);
  scheduleTable(true);
}

self.onmessage = (event) => {
  const message = event.data || {};
  if (message.type === "enable_trail_patches") {
    trailWriters = [new TrailPatchWriter(), new TrailPatchWriter(), new TrailPatchWriter()];
    displayClock = message.displayClock === true;
  }
  else if (message.type === "viewer_frame_ack" && waitingForFrame && message.sequence === waitingForFrame) {
    waitingForFrame = 0;
    if (viewerDirty) scheduleViewer(false);
  }
  else if (message.type === "configure") configure(message.config || {});
  else if (message.type === "set_maneuver_preview") {
    state.maneuverTrails.clear();
    if (message.packet) applyManeuverPacket(message.packet);
    state.version += 1;
    scheduleViewer(true);
  }
  else if (message.type === "ingest") ingestText(message.text);
  else if (message.type === "ingest_binary") handleBinaryPacket(message.buffer);
  else if (message.type === "export_state") exportState(message.requestId || null);
  else if (message.type === "import_state") importState(message.snapshot);
  else if (message.type === "clear_history") clearHistory();
  else if (message.type === "compact_history") compactHistory(true);
  else if (message.type === "set_seek_preview") {
    const target = message.targetTime;
    config.seekPreviewTargetTime = target != null && Number.isFinite(Number(target)) ? Number(target) : null;
    postViewer(true);
  }
  else if (message.type === "request_table") postTable(true);
  else if (message.type === "set_tessellation_scale") {
    const value = message.unitsPerPx;
    if (Number.isFinite(value) && value > 0 && value !== config.tessellationUnitsPerPx) {
      config.tessellationUnitsPerPx = value;
      if ([...state.futureTrails.values()].some(trail => trail.width === 7)) scheduleViewer(!displayClock);
    }
  }
  else if (message.type === "set_render_origin") {
    const origin = message.origin;
    if (Array.isArray(origin) && origin.length === 3 && origin.every(Number.isFinite) &&
        origin.some((v: number, i: number) => v !== renderOrigin[i])) {
      renderOrigin = [origin[0], origin[1], origin[2]];
      scheduleViewer(false);
    }
  }
  else if (message.type === "request_viewer") postViewer(true);
};
