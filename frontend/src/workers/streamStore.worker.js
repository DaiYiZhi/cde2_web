const GROUP_ORDER = ["star", "planet", "dwarf_planet", "moon", "asteroid", "kbo", "ship", "probe", "debris", "unknown"];

const state = {
  bodies: [],
  bodyMeta: new Map(),
  bodyState: new Map(),
  bodyOrbit: new Map(),
  trails: new Map(),
  futureTrails: new Map(),
  maneuverTrails: new Map(),
  simTime: 0,
  G: 1.0,
  streamInfo: {},
  energyHistory: [],
  totalHistoryPoints: 0,
  version: 0,
};

const config = {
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
    futureSmooth: true,
  },
  bodyTrajectory: {},
  focusBodyIdx: null,
  referenceBodyIdx: null,
  viewExtentOverride: null,
  tableIntervalMs: 250,
  viewerIntervalMs: 50,
};

let viewerTimer = null;
let tableTimer = null;
let lastViewerPostAt = 0;
let lastTablePostAt = 0;
const FUTURE_MAGIC = "CDE2FT1\u0000";
const FUTURE_PREFIX_BYTES = 16;
const decoder = new TextDecoder();
const FUTURE_SMOOTH_MULTIPLIER = 2;
const FUTURE_SMOOTH_MAX_POINTS = 8192;

function sanitizeTrajectorySettings(settings, fallback = config.defaultTrajectory) {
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
    futureSmooth: source.futureSmooth == null ? fallback.futureSmooth !== false : Boolean(source.futureSmooth),
  };
}

function trajectorySettingsForBody(idx) {
  return config.bodyTrajectory[String(idx)] || config.defaultTrajectory;
}

function num(value, fallback = 0) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function sameBodyIndex(a, b) {
  if (a == null || b == null || a === "" || b === "") return false;
  const aa = Number(a);
  const bb = Number(b);
  return Number.isFinite(aa) && Number.isFinite(bb) && aa === bb;
}

function normalizeBodyId(value) {
  return String(value || "").toLowerCase().replace(/\s+/g, "_");
}

function bodyMetaByIdx(idx) {
  return state.bodyMeta.get(String(idx)) || null;
}

function bodyName(idx) {
  return bodyMetaByIdx(idx)?.id || `body ${idx}`;
}

function futureTrailLength(trail) {
  if (!trail) return 0;
  if (trail.data instanceof Float64Array) return Math.max(0, Number(trail.count) || 0);
  return Array.isArray(trail.points) ? trail.points.length : 0;
}

function futurePointAt(trail, index) {
  if (!trail) return null;
  if (trail.data instanceof Float64Array) {
    const count = futureTrailLength(trail);
    if (index < 0 || index >= count) return null;
    const offset = ((Number(trail.offset) || 0) + index) * 4;
    return {
      t: trail.data[offset],
      x: trail.data[offset + 1],
      y: trail.data[offset + 2],
      z: trail.data[offset + 3],
    };
  }
  return Array.isArray(trail.points) ? trail.points[index] || null : null;
}

function futurePointTime(trail, index) {
  const point = futurePointAt(trail, index);
  return point ? point.t : null;
}

function classifyBody(mass, tags) {
  if (tags?.group) return tags.group;
  if (mass <= 0) return "probe";
  if (mass >= 1e28) return "star";
  if (mass >= 1e22) return "planet";
  if (mass >= 1e18) return "moon";
  return "debris";
}

function bodyGroup(meta) {
  const current = state.bodyState.get(String(meta.idx)) || {};
  const mass = current.m != null ? num(current.m) : num(meta.m);
  return meta.group || meta.tags?.group || classifyBody(mass, meta.tags);
}

function currentRadius(body, meta, scale) {
  const radius = body?.r != null ? num(body.r) : num(meta?.r);
  return radius > 0 ? radius * scale : 0;
}

function defaultVisual(radius = 0) {
  const r = Math.max(num(radius), 1.0e-9);
  return {
    geometry: "sphere",
    dimensions: { radius: r },
    orientation: { mode: "velocity", forward_axis: "+z", yaw: 0, pitch: 0, roll: 0 },
  };
}

function bodyVisual(body, meta) {
  const visual = body?.visual && typeof body.visual === "object" ? body.visual : meta?.visual;
  if (visual && typeof visual === "object") return visual;
  const radius = body?.r != null ? body.r : meta?.r;
  return defaultVisual(radius);
}

function point3D(body) {
  return { x: num(body?.x), y: num(body?.y), z: num(body?.z), t: body?.t };
}

function velocity3D(body) {
  return { x: num(body?.vx), y: num(body?.vy), z: num(body?.vz) };
}

function subtractPoint(a, b) {
  return {
    x: num(a?.x) - num(b?.x),
    y: num(a?.y) - num(b?.y),
    z: num(a?.z) - num(b?.z),
    t: a?.t,
  };
}

function currentBodyPoint(idx) {
  const body = state.bodyState.get(String(idx));
  return body ? point3D(body) : null;
}

function currentReferencePoint() {
  if (config.referenceBodyIdx == null) return null;
  return currentBodyPoint(config.referenceBodyIdx);
}

function currentBodyVelocity(idx) {
  const body = state.bodyState.get(String(idx));
  return body ? velocity3D(body) : null;
}

function currentReferenceVelocity() {
  if (config.referenceBodyIdx == null) return null;
  return currentBodyVelocity(config.referenceBodyIdx);
}

function relativeVelocityForBody(body) {
  return subtractPoint(velocity3D(body), currentReferenceVelocity());
}

function vectorLengthSq(vec) {
  return num(vec?.x) * num(vec?.x) + num(vec?.y) * num(vec?.y) + num(vec?.z) * num(vec?.z);
}

function sameTime(a, b) {
  if (a == null || b == null) return false;
  const aa = Number(a);
  const bb = Number(b);
  if (!Number.isFinite(aa) || !Number.isFinite(bb)) return false;
  const scale = Math.max(1, Math.abs(aa), Math.abs(bb));
  return Math.abs(aa - bb) <= scale * 1.0e-9;
}

function interpolatePoint(a, b, time) {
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

function trailPointAtTime(trail, time) {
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
  if (hi >= 0 && lo < trail.length) return interpolatePoint(trail[hi], trail[lo], time);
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

function referencePointForTrail(trail, index) {
  if (config.referenceBodyIdx == null) return null;
  const refTrail = state.trails.get(String(config.referenceBodyIdx)) || [];
  const point = trail?.[index];
  if (point && point.t != null) {
    const matched = trailPointAtTime(refTrail, point.t);
    if (matched) return matched;
  }
  return currentReferencePoint();
}

function toReferencePoint(point, trail = null, index = 0) {
  const ref = trail ? referencePointForTrail(trail, index) : currentReferencePoint();
  return subtractPoint(point, ref);
}

function toViewPoint(point, trail = null, index = 0) {
  return subtractPoint(toReferencePoint(point, trail, index), focusCenterPoint());
}

function motionVectorFromTrail(point, trail) {
  if (!point || !Array.isArray(trail) || trail.length < 2) return null;
  const currentT = Number(point.t != null ? point.t : state.simTime);
  if (!Number.isFinite(currentT)) return null;
  let previous = null;
  let previousIndex = -1;
  for (let i = trail.length - 1; i >= 0; i -= 1) {
    const candidate = trail[i];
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

function futureTrailForBody(idx) {
  const direct = state.futureTrails.get(String(idx));
  const meta = bodyMetaByIdx(idx);
  if (futureTrailLength(direct) > 0 && (!meta || !direct.id || normalizeBodyId(direct.id) === normalizeBodyId(meta.id))) return direct;
  if (!meta) return direct || null;
  const targetId = normalizeBodyId(meta.id);
  for (const trail of state.futureTrails.values()) {
    if (futureTrailLength(trail) > 0 && normalizeBodyId(trail.id) === targetId) return trail;
  }
  return direct || null;
}

function maneuverTrailForBody(idx) {
  const direct = state.maneuverTrails.get(String(idx));
  const meta = bodyMetaByIdx(idx);
  if (futureTrailLength(direct) > 0 && (!meta || !direct.id || normalizeBodyId(direct.id) === normalizeBodyId(meta.id))) return direct;
  if (!meta) return direct || null;
  const targetId = normalizeBodyId(meta.id);
  for (const trail of state.maneuverTrails.values()) {
    if (futureTrailLength(trail) > 0 && normalizeBodyId(trail.id) === targetId) return trail;
  }
  return direct || null;
}

function sameFutureTime(a, b) {
  if (a == null || b == null) return false;
  const scale = Math.max(1, Math.abs(a), Math.abs(b));
  return Math.abs(a - b) <= scale * 1.0e-9;
}

function interpolateFuturePoint(left, right, time) {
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

function futurePointForBodyAt(idx, time) {
  const trail = futureTrailForBody(idx);
  const length = futureTrailLength(trail);
  if (length <= 0 || time == null) return null;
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

function referencePointForFuture(point) {
  if (config.referenceBodyIdx == null) return null;
  return futurePointForBodyAt(config.referenceBodyIdx, point.t) || currentReferencePoint();
}

function toFutureViewPoint(point) {
  return subtractPoint(subtractPoint(point, referencePointForFuture(point)), focusCenterPoint());
}

function futureLowerBound(trail, time) {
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

function futureUpperBound(trail, time) {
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

function sampleWindow(source, first, last, maxPoints) {
  const count = last - first + 1;
  if (count <= 0) return [];
  const limit = Math.max(2, Math.floor(maxPoints || count));
  const stride = Math.max(1, Math.ceil(count / limit));
  const out = [];
  const getPoint = Array.isArray(source) ? (index) => source[index] : (index) => futurePointAt(source, index);
  for (let i = first; i <= last; i += stride) {
    const point = getPoint(i);
    if (point) out.push(point);
  }
  const lastPoint = getPoint(last);
  if (lastPoint && out[out.length - 1] !== lastPoint) out.push(lastPoint);
  return out;
}

function catmullRom(a, b, c, d, t) {
  const t2 = t * t;
  const t3 = t2 * t;
  return 0.5 * ((2 * b) + (-a + c) * t + (2 * a - 5 * b + 4 * c - d) * t2 + (-a + 3 * b - 3 * c + d) * t3);
}

function finitePoint(point) {
  return point && Number.isFinite(point.x) && Number.isFinite(point.y) && Number.isFinite(point.z);
}

function interpolateTime(left, right, alpha) {
  const lt = Number(left?.t);
  const rt = Number(right?.t);
  if (Number.isFinite(lt) && Number.isFinite(rt)) return lt + (rt - lt) * alpha;
  if (Number.isFinite(lt)) return lt;
  if (Number.isFinite(rt)) return rt;
  return null;
}

function smoothPointPath(points, maxPoints) {
  const count = Array.isArray(points) ? points.length : 0;
  const limit = Math.max(count, Math.floor(num(maxPoints, count)));
  if (count < 4 || limit <= count || points.some((point) => !finitePoint(point))) return points;
  const out = [];
  const segmentCount = count - 1;
  for (let i = 0; i < limit; i += 1) {
    const u = (i / Math.max(1, limit - 1)) * segmentCount;
    const index = Math.min(segmentCount - 1, Math.floor(u));
    const alpha = u - index;
    const p0 = points[Math.max(0, index - 1)];
    const p1 = points[index];
    const p2 = points[Math.min(count - 1, index + 1)];
    const p3 = points[Math.min(count - 1, index + 2)];
    out.push({
      t: interpolateTime(p1, p2, alpha),
      x: catmullRom(p0.x, p1.x, p2.x, p3.x, alpha),
      y: catmullRom(p0.y, p1.y, p2.y, p3.y, alpha),
      z: catmullRom(p0.z, p1.z, p2.z, p3.z, alpha),
    });
  }
  return out;
}

function maybeSmoothFuturePoints(points, settings) {
  if (!settings.futureSmooth || !Array.isArray(points) || points.length < 4) return points;
  const requested = Math.max(points.length, Math.floor(num(settings.futureSamples, points.length)));
  const target = Math.min(FUTURE_SMOOTH_MAX_POINTS, Math.max(points.length, requested * FUTURE_SMOOTH_MULTIPLIER));
  return smoothPointPath(points, target);
}

function visibleFuturePoints(idx) {
  const trail = futureTrailForBody(idx);
  const settings = trajectorySettingsForBody(idx);
  const length = futureTrailLength(trail);
  if (length <= 0 || settings.futureHorizon <= 0) return [];
  if (futurePointTime(trail, 0) == null) return maybeSmoothFuturePoints(sampleWindow(trail, 0, length - 1, settings.futureSamples), settings);
  const start = num(state.simTime);
  const end = start + num(settings.futureHorizon);
  let first = futureLowerBound(trail, start - 1.0e-9);
  let last = futureUpperBound(trail, end + 1.0e-9) - 1;
  if (last - first + 1 < 2 && length >= 2) {
    const anchor = Math.min(Math.max(first, 1), length - 1);
    first = anchor - 1;
    last = anchor;
  }
  const current = currentBodyPoint(idx);
  const windowPoints = sampleWindow(trail, first, last, settings.futureSamples);
  if (!current) return maybeSmoothFuturePoints(windowPoints, settings);
  const currentTime = num(state.simTime);
  const tolerance = Math.max(1, Math.abs(currentTime)) * 1.0e-9;
  return maybeSmoothFuturePoints([{ t: currentTime, x: current.x, y: current.y, z: current.z }].concat(
    windowPoints.filter((point) => point.t == null || point.t > currentTime + tolerance),
  ), settings);
}

function visibleManeuverPoints(idx) {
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

function normalizeFuturePoint(point) {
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

function applyFutureMetadata(packet) {
  state.futureAvailableHorizon = num(packet.horizon);
  state.futureDt = num(packet.dt);
  state.futureSourceTime = num(packet.t0 != null ? packet.t0 : packet.t, state.simTime);
  state.version += 1;
  scheduleViewer(true);
  scheduleTable(true);
}

function decodeFutureTrailsBinary(buffer) {
  const bytes = buffer instanceof ArrayBuffer ? new Uint8Array(buffer) : new Uint8Array(buffer.buffer, buffer.byteOffset || 0, buffer.byteLength);
  if (bytes.byteLength < FUTURE_PREFIX_BYTES) return null;
  const magic = decoder.decode(bytes.subarray(0, 8));
  if (magic !== FUTURE_MAGIC) return null;
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const headerLen = view.getUint32(8, true);
  const dataOffset = view.getUint32(12, true);
  if (headerLen <= 0 || dataOffset < FUTURE_PREFIX_BYTES + headerLen || dataOffset > bytes.byteLength) return null;
  const headerText = decoder.decode(bytes.subarray(FUTURE_PREFIX_BYTES, FUTURE_PREFIX_BYTES + headerLen));
  const header = JSON.parse(headerText);
  if ((bytes.byteOffset + dataOffset) % 8 !== 0) return null;
  const valueCount = Math.floor((bytes.byteLength - dataOffset) / 8);
  const data = new Float64Array(bytes.buffer, bytes.byteOffset + dataOffset, valueCount);
  return { header, data };
}

function applyFutureTrailsBinary(buffer) {
  const decoded = decodeFutureTrailsBinary(buffer);
  if (!decoded) return false;
  const { header, data } = decoded;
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
      count: Math.max(0, Math.floor(num(trail.count))),
      data,
    });
  }
  applyFutureMetadata(header);
  return true;
}

function appendTrailPoint(idx, trail, point) {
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
  const pushPoint = (next) => {
    trail.push(next);
    state.totalHistoryPoints += 1;
  };
  if (!Number.isFinite(currentT) || interval <= 0 || trail.length === 0) {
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

function trimTrail(idx, trail) {
  const settings = trajectorySettingsForBody(idx);
  if (trail && trail.length > settings.maxTrail) {
    const removed = trail.length - settings.maxTrail;
    trail.splice(0, removed);
    state.totalHistoryPoints -= removed;
    refreshTrailSampleTime(trail);
  }
}

function refreshTrailSampleTime(trail) {
  if (!trail) return;
  trail._lastSampleT = null;
  for (let i = trail.length - 1; i >= 0; i -= 1) {
    if (trail[i]?.sampled !== false && trail[i].t != null) {
      trail._lastSampleT = Number(trail[i].t);
      return;
    }
  }
}

function compactTrailByAge(idx, trail, now, force) {
  const settings = trajectorySettingsForBody(idx);
  if (!trail || trail.length < 3 || (!force && !settings.historyCompactEnabled)) return false;
  const nearAge = Math.max(0, num(settings.historyNearAge));
  const midAge = Math.max(nearAge, num(settings.historyMidAge, nearAge));
  const midInterval = Math.max(0, num(settings.historyMidInterval));
  const farInterval = Math.max(0, num(settings.historyFarInterval));
  const out = [];
  const lastKeys = {};
  let changed = false;
  const tail = trail[trail.length - 1];
  for (const point of trail) {
    if (!point) continue;
    if (point === tail || point.t == null || point.sampled === false) {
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
    trail.length = 0;
    trail.push(...out);
    refreshTrailSampleTime(trail);
  }
  return changed;
}

function compactHistory(force) {
  const now = num(state.simTime);
  let changed = false;
  for (const [idx, trail] of state.trails.entries()) {
    if (compactTrailByAge(idx, trail, now, force)) changed = true;
    trimTrail(idx, trail);
  }
  if (changed) {
    scheduleViewer(true);
    scheduleTable(true);
  }
}

function maybeCompactHistory(now) {
  const t = Number(now);
  if (!Number.isFinite(t)) return;
  if (t + 1.0e-9 < config.nextHistoryCompactT) return;
  compactHistory(false);
  const far = Math.max(1, num(config.defaultTrajectory.historyFarInterval, 1));
  config.nextHistoryCompactT = t + Math.min(60, Math.max(5, far * 0.25));
}

function upsertBodyMeta(raw) {
  if (raw == null || raw.idx == null) return null;
  const idx = raw.idx;
  const tags = raw.tags && typeof raw.tags === "object" ? raw.tags : {};
  const previous = bodyMetaByIdx(idx);
  const meta = {
    id: raw.display_name || raw.id || previous?.id || `body ${idx}`,
    idx,
    m: raw.m != null ? raw.m : (previous?.m || 0),
    r: raw.r != null ? raw.r : (previous?.r || 0),
    tags,
    visual: raw.visual && typeof raw.visual === "object" ? raw.visual : previous?.visual,
    group: raw.group || tags.group || previous?.group || classifyBody(num(raw.m != null ? raw.m : previous?.m), tags),
  };
  state.bodyMeta.set(String(idx), meta);
  if (!state.trails.has(String(idx))) state.trails.set(String(idx), []);
  return meta;
}

function rebuildBodiesFromMeta() {
  state.bodies = Array.from(state.bodyMeta.values()).sort((a, b) => num(a.idx) - num(b.idx));
}

function applyInit(packet) {
  state.streamInfo = {
    units: packet.units,
    G: packet.G,
    position_scale: packet.position_scale,
    radius_scale: packet.radius_scale,
  };
  state.G = num(packet.G, state.G);
  const previousFocus = config.focusBodyIdx;
  const previousReference = config.referenceBodyIdx;
  state.bodyMeta.clear();
  state.futureTrails.clear();
  for (const raw of packet.bodies || []) upsertBodyMeta(raw);
  rebuildBodiesFromMeta();
  const liveKeys = new Set(state.bodies.map((body) => String(body.idx)));
  for (const key of Array.from(state.bodyState.keys())) if (!liveKeys.has(key)) state.bodyState.delete(key);
  for (const key of Array.from(state.bodyOrbit.keys())) if (!liveKeys.has(key)) state.bodyOrbit.delete(key);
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

function applyState(packet) {
  state.simTime = num(packet.t, state.simTime);
  for (const raw of packet.bodies || []) {
    upsertBodyMeta(raw);
    state.bodyState.set(String(raw.idx), raw);
    if (raw.orbit) state.bodyOrbit.set(String(raw.idx), raw.orbit);
    const trail = state.trails.get(String(raw.idx)) || [];
    state.trails.set(String(raw.idx), trail);
    const point = point3D(raw);
    point.t = state.simTime;
    appendTrailPoint(raw.idx, trail, point);
  }
  rebuildBodiesFromMeta();
  maybeCompactHistory(state.simTime);
  if (packet.energy != null) {
    state.energyHistory.push({ t: state.simTime, energy: packet.energy });
    if (state.energyHistory.length > 500) state.energyHistory.shift();
  }
  state.version += 1;
  scheduleViewer(false);
  scheduleTable(false);
}

function applyFutureTrails(packet) {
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
    });
  }
  applyFutureMetadata(packet);
}

function applyManeuverPacket(packet) {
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
    const points = packet.trail.points.map((point, index) => {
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

function handleBinaryPacket(buffer) {
  if (!applyFutureTrailsBinary(buffer)) {
    self.postMessage({ type: "parse_error", error: "Unsupported binary stream packet" });
  }
}

function handlePacket(packet) {
  if (!packet || typeof packet !== "object") return;
  if (packet.type === "init") applyInit(packet);
  else if (packet.type === "state") applyState(packet);
  else if (packet.type === "future_trails") applyFutureTrails(packet);
  else if (packet.type === "maneuver_plan" || packet.type === "maneuver_commit" || packet.type === "maneuver_complete") applyManeuverPacket(packet);
  else if (packet.type === "collision" || packet.type === "command_ack") self.postMessage({ type: "event", event: packet });
  else if (packet.type === "end") {
    state.simTime = num(packet.t, state.simTime);
    scheduleTable(true);
  }
}

function ingestText(text) {
  try {
    handlePacket(JSON.parse(text));
  } catch (error) {
    self.postMessage({ type: "parse_error", error: error?.message || String(error) });
  }
}

function extentOfPoint(extent, point) {
  return Math.max(extent, Math.abs(point.x), Math.abs(point.y), Math.abs(point.z));
}

function computeFitExtent() {
  if (config.viewExtentOverride != null && config.viewExtentOverride > 0) return config.viewExtentOverride;
  let extent = 1;
  for (const meta of state.bodies) {
    const trail = state.trails.get(String(meta.idx)) || [];
    for (let i = 0; i < trail.length; i += 1) extent = extentOfPoint(extent, toViewPoint(trail[i], trail, i));
    for (const point of visibleFuturePoints(meta.idx)) extent = extentOfPoint(extent, toFutureViewPoint(point));
    const current = currentBodyPoint(meta.idx);
    if (current) extent = extentOfPoint(extent, toViewPoint(current));
  }
  return extent;
}

function writeVec(out, offset, point, scale) {
  out[offset] = point.x * scale;
  out[offset + 1] = point.z * scale;
  out[offset + 2] = -point.y * scale;
}

function buildLineArray(points, transform, scale) {
  const out = new Float32Array(points.length * 3);
  for (let i = 0; i < points.length; i += 1) writeVec(out, i * 3, transform(points[i], i), scale);
  return out;
}

function buildViewerFrame() {
  const fitExtent = computeFitExtent();
  const scale = 8 / Math.max(1.0e-30, fitExtent);
  const count = state.bodies.length;
  const bodyPositions = new Float32Array(count * 3);
  const bodyRadii = new Float32Array(count);
  const bodyVelocities = new Float32Array(count * 3);
  const bodyRelativePositions = new Float32Array(count * 3);
  const bodyIdx = new Array(count);
  const bodyIds = new Array(count);
  const bodyGroups = new Array(count);
  const bodyVisuals = new Array(count);
  const historySegments = [];
  const futureSegments = [];
  const maneuverSegments = [];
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
      writeVec(bodyPositions, i * 3, toViewPoint(point), scale);
      writeVec(bodyRelativePositions, i * 3, toReferencePoint(point), scale);
    }
    if (currentBody) {
      const motion = motionVectorFromTrail(point, trail) || relativeVelocityForBody(currentBody);
      writeVec(bodyVelocities, i * 3, motion, scale);
    }

    if (trail.length >= 2) {
      const points = buildLineArray(trail, (trailPoint, index) => toViewPoint(trailPoint, trail, index), scale);
      transfers.push(points.buffer);
      historySegments.push({ idx: meta.idx, group, points });
    }

    const futurePoints = visibleFuturePoints(meta.idx);
    if (futurePoints.length >= 2) {
      const points = buildLineArray(futurePoints, (futurePoint) => toFutureViewPoint(futurePoint), scale);
      transfers.push(points.buffer);
      futureSegments.push({ idx: meta.idx, group, points });
    }

    const maneuverPoints = visibleManeuverPoints(meta.idx);
    if (maneuverPoints.length >= 2) {
      const points = buildLineArray(maneuverPoints, (maneuverPoint) => toFutureViewPoint(maneuverPoint), scale);
      transfers.push(points.buffer);
      const maneuverTrail = maneuverTrailForBody(meta.idx);
      maneuverSegments.push({ idx: meta.idx, group, kind: maneuverTrail?.kind || "finite_burn_preview", points });
    }
  }

  const frame = {
    version: state.version,
    simTime: state.simTime,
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
    totalHistoryPoints: state.totalHistoryPoints,
    futureAvailableHorizon: state.futureAvailableHorizon || 0,
    futureDt: state.futureDt || 0,
  };
  return { frame, transfers };
}

function plainObjectFromMap(map) {
  const out = {};
  for (const [key, value] of map.entries()) out[key] = value;
  return out;
}

function exportTrailMap() {
  const out = {};
  for (const [key, trail] of state.trails.entries()) {
    out[key] = {
      points: Array.isArray(trail) ? trail.map((point) => ({ ...point })) : [],
      lastSampleT: trail?._lastSampleT ?? null,
    };
  }
  return out;
}

function exportFutureTrailMap() {
  const out = {};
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
    };
  }
  return out;
}

function exportManeuverTrailMap() {
  const out = {};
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

function exportState(requestId = null) {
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
      G: state.G,
      streamInfo: state.streamInfo,
      energyHistory: state.energyHistory.map((entry) => ({ ...entry })),
      futureAvailableHorizon: state.futureAvailableHorizon || 0,
      futureDt: state.futureDt || 0,
      futureSourceTime: state.futureSourceTime || state.simTime,
      version: state.version,
    },
  });
}

function importPlainMap(target, source) {
  target.clear();
  if (!source || typeof source !== "object") return;
  for (const [key, value] of Object.entries(source)) target.set(String(key), value);
}

function importTrails(source) {
  state.trails.clear();
  state.totalHistoryPoints = 0;
  if (!source || typeof source !== "object") return;
  for (const [key, encoded] of Object.entries(source)) {
    const points = Array.isArray(encoded) ? encoded : encoded?.points;
    const trail = (points || []).map((point) => ({ ...point }));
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

function importFutureTrails(source) {
  state.futureTrails.clear();
  if (!source || typeof source !== "object") return;
  for (const [key, trail] of Object.entries(source)) {
    state.futureTrails.set(String(key), {
      id: trail?.id || bodyName(key),
      kind: trail?.kind || "prediction",
      points: Array.isArray(trail?.points) ? trail.points.map((point) => ({ ...point })) : [],
    });
  }
}

function importManeuverTrails(source) {
  state.maneuverTrails.clear();
  if (!source || typeof source !== "object") return;
  for (const [key, trail] of Object.entries(source)) {
    state.maneuverTrails.set(String(key), {
      id: trail?.id || bodyName(key),
      kind: trail?.kind || "finite_burn_preview",
      burnId: trail?.burnId || null,
      points: Array.isArray(trail?.points) ? trail.points.map((point) => ({ ...point })) : [],
    });
  }
}

function importState(snapshot) {
  if (!snapshot || typeof snapshot !== "object") return;
  state.bodies = Array.isArray(snapshot.bodies) ? snapshot.bodies.map((body) => ({ ...body })) : [];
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
  state.G = num(snapshot.G, state.G);
  state.streamInfo = snapshot.streamInfo && typeof snapshot.streamInfo === "object" ? { ...snapshot.streamInfo } : {};
  state.energyHistory = Array.isArray(snapshot.energyHistory) ? snapshot.energyHistory.map((entry) => ({ ...entry })) : [];
  state.futureAvailableHorizon = num(snapshot.futureAvailableHorizon);
  state.futureDt = num(snapshot.futureDt);
  state.futureSourceTime = num(snapshot.futureSourceTime, state.simTime);
  state.version += 1;
  rebuildBodiesFromMeta();
  scheduleViewer(true);
  scheduleTable(true);
}

function postViewer(force = false) {
  if (viewerTimer != null) {
    clearTimeout(viewerTimer);
    viewerTimer = null;
  }
  const now = Date.now();
  if (!force && now - lastViewerPostAt < config.viewerIntervalMs) {
    scheduleViewer(false);
    return;
  }
  lastViewerPostAt = now;
  const { frame, transfers } = buildViewerFrame();
  self.postMessage({ type: "viewer_frame", frame }, transfers);
}

function postTable(force = false) {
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
  self.postMessage({
    type: "table_frame",
    bodies: state.bodies,
    bodyState: plainObjectFromMap(state.bodyState),
    bodyOrbit: plainObjectFromMap(state.bodyOrbit),
    simTime: state.simTime,
    G: state.G,
    streamInfo: state.streamInfo,
    totalHistoryPoints: state.totalHistoryPoints,
    futureAvailableHorizon: state.futureAvailableHorizon || 0,
    futureDt: state.futureDt || 0,
    futureSourceTime: state.futureSourceTime || state.simTime,
    energyHistory: state.energyHistory,
  });
}

function scheduleViewer(force = false) {
  if (force) {
    postViewer(true);
    return;
  }
  if (viewerTimer != null) return;
  const wait = Math.max(1, config.viewerIntervalMs - (Date.now() - lastViewerPostAt));
  viewerTimer = setTimeout(() => postViewer(false), wait);
}

function scheduleTable(force = false) {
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
    trail.length = 0;
    trail._lastSampleT = null;
  }
  state.totalHistoryPoints = 0;
  scheduleViewer(true);
  scheduleTable(true);
}

function configure(next) {
  if (next?.defaultTrajectory) config.defaultTrajectory = sanitizeTrajectorySettings(next.defaultTrajectory, config.defaultTrajectory);
  if (next?.bodyTrajectory && typeof next.bodyTrajectory === "object") {
    const nextBody = {};
    for (const [idx, settings] of Object.entries(next.bodyTrajectory)) nextBody[idx] = sanitizeTrajectorySettings(settings, config.defaultTrajectory);
    config.bodyTrajectory = nextBody;
  }
  if ("focusBodyIdx" in (next || {})) config.focusBodyIdx = next.focusBodyIdx;
  if ("referenceBodyIdx" in (next || {})) config.referenceBodyIdx = next.referenceBodyIdx;
  if ("viewExtentOverride" in (next || {})) config.viewExtentOverride = next.viewExtentOverride;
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
  if (message.type === "configure") configure(message.config || {});
  else if (message.type === "ingest") ingestText(message.text);
  else if (message.type === "ingest_binary") handleBinaryPacket(message.buffer);
  else if (message.type === "export_state") exportState(message.requestId || null);
  else if (message.type === "import_state") importState(message.snapshot);
  else if (message.type === "clear_history") clearHistory();
  else if (message.type === "compact_history") compactHistory(true);
  else if (message.type === "request_table") postTable(true);
  else if (message.type === "request_viewer") postViewer(true);
};
