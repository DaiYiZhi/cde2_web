import type { ManeuverDirection, ManeuverPlan, ManeuverSegment, Vector3 } from "../types/maneuvers";

export function newSegment(kind: "burn" | "impulse" = "burn", start = 0): ManeuverSegment {
  return { id: crypto.randomUUID(), kind, start_s: start, duration_s: kind === "burn" ? 60 : 0,
    isp_s: 300, delta_v_m_s: 10, thrust_curve: [{ t_s: 0, thrust_n: 100 }, { t_s: 60, thrust_n: 100 }],
    direction: { mode: "vector", frame: "inertial", reference_body_id: "", vector: [1, 0, 0], point_m: [0, 0, 0],
      keys: [{ t_s: 0, vector: [1, 0, 0] }, { t_s: 60, vector: [1, 0, 0] }] } };
}

export function newPlan(): ManeuverPlan {
  return { schema: "cde2.maneuver-plan.v1", id: crypto.randomUUID(), name: "机动方案", revision: 1,
    body_id: "", scene_frame: "simulation_inertial", segments: [newSegment()] };
}

export function clonePlan<T>(value: T): T { return JSON.parse(JSON.stringify(value)) as T; }

/** Validate imported structure before exposing it to numeric editors. The
 * authoritative runtime additionally checks fuel, coverage and orbital axes. */
export function importDraft(value: unknown): ManeuverPlan {
  const object = (v: unknown): Record<string, unknown> => {
    if (!v || typeof v !== "object" || Array.isArray(v)) throw new Error("方案字段必须是对象");
    return v as Record<string, unknown>;
  };
  const numeric = (v: unknown): number => {
    if (typeof v !== "number" || !Number.isFinite(v)) throw new Error("方案参数必须是有限数值");
    return v;
  };
  const vector = (v: unknown): Vector3 => {
    if (!Array.isArray(v) || v.length !== 3) throw new Error("向量必须包含三个分量");
    return v.map(numeric) as Vector3;
  };
  const text = (v: unknown): string => {
    if (typeof v !== "string" || v.length > 200) throw new Error("方案标识或名称无效");
    return v;
  };
  const p = object(value);
  if (p.schema !== "cde2.maneuver-plan.v1" || !Array.isArray(p.segments) || !p.segments.length || p.segments.length > 128) throw new Error("不支持的方案文件");
  const result: ManeuverPlan = { schema: p.schema, id: text(p.id), name: text(p.name ?? "机动方案"), revision: numeric(p.revision),
    body_id: text(p.body_id), scene_frame: text(p.scene_frame ?? "simulation_inertial"), segments: p.segments.map((v) => {
      const raw = object(v), d = object(raw.direction);
      if (raw.kind !== "burn" && raw.kind !== "impulse") throw new Error("未知机动段类型");
      if (!["frame", "vector", "target", "curve"].includes(String(d.mode))) throw new Error("未知方向模式");
      const s = newSegment(raw.kind);
      Object.assign(s, { id: text(raw.id), start_s: numeric(raw.start_s), duration_s: numeric(raw.duration_s ?? 0),
        isp_s: numeric(raw.isp_s), delta_v_m_s: numeric(raw.delta_v_m_s ?? 0) });
      s.direction = { ...s.direction, mode: d.mode as ManeuverDirection["mode"], frame: text(d.frame ?? "inertial") as ManeuverDirection["frame"],
        reference_body_id: text(d.reference_body_id ?? ""), vector: vector(d.vector ?? [1, 0, 0]), point_m: vector(d.point_m ?? [0, 0, 0]) };
      const thrust = raw.thrust_curve ?? [], directions = d.keys ?? [];
      if (!Array.isArray(thrust) || !Array.isArray(directions) || thrust.length > 256 || directions.length > 256) throw new Error("曲线格式无效");
      if (s.kind === "burn" && thrust.length < 2 || s.direction.mode === "curve" && directions.length < 2) throw new Error("曲线至少需要两个关键帧");
      s.thrust_curve = thrust.map((k) => { const key = object(k); return { t_s: numeric(key.t_s), thrust_n: numeric(key.thrust_n) }; });
      s.direction.keys = directions.map((k) => { const key = object(k); return { t_s: numeric(key.t_s), vector: vector(key.vector) }; });
      return s;
    }) };
  return result;
}

export function unitVector(value: Vector3): Vector3 {
  const norm = Math.hypot(...value);
  if (!Number.isFinite(norm) || norm <= 1e-14) throw new Error("方向向量不能为零");
  return value.map((v) => v / norm) as Vector3;
}

export function interpolateDirection(a: Vector3, b: Vector3, f: number): Vector3 {
  a = unitVector(a); b = unitVector(b);
  const dot = Math.max(-1, Math.min(1, a.reduce((sum, v, i) => sum + v * (b[i] ?? 0), 0)));
  if (dot < -1 + 1e-10) throw new Error("反向关键帧需要增加中间方向点");
  if (dot > 1 - 1e-10) return unitVector(a.map((v, i) => v * (1 - f) + (b[i] ?? 0) * f) as Vector3);
  const angle = Math.acos(dot);
  return a.map((v, i) => (v * Math.sin((1 - f) * angle) + (b[i] ?? 0) * Math.sin(f * angle)) / Math.sin(angle)) as Vector3;
}

export function resizeSegment(segment: ManeuverSegment, duration: number): void {
  if (!Number.isFinite(duration) || duration < .001) throw new Error("燃烧时长必须至少为 0.001 秒");
  const previous = segment.duration_s || duration;
  const curves = [segment.thrust_curve, segment.direction.keys];
  // Runtime requires exact endpoints. Multiplying the old endpoint by a ratio
  // can put it one ULP beyond duration, especially over successive drag updates.
  const times = curves.map(keys => keys.map((key, index) => index === 0 ? 0
    : index === keys.length - 1 ? duration : key.t_s / previous * duration));
  for (const curve of times) {
    if (curve.some((time, index) => !Number.isFinite(time) || time < 0 || time > duration
      || index > 0 && time <= curve[index - 1]!)) throw new Error("缩放后曲线关键帧时间重合或超出燃烧区间，请调整关键帧或时长");
  }
  // Validate both curves before changing either, including precision collapse
  // between adjacent interior keys when shortening a burn.
  curves.forEach((keys, curve) => keys.forEach((key, index) => { key.t_s = times[curve]![index]!; }));
  segment.duration_s = duration;
}

/** Check the entire occupied interval before applying an edit to the shared draft. */
export function validatePlacement(segments: ManeuverSegment[], candidate: ManeuverSegment): void {
  const { start_s: start, duration_s: duration } = candidate;
  if (!Number.isFinite(start) || start < 0 || !Number.isFinite(duration)
    || (candidate.kind === "burn" ? duration < .001 : duration !== 0)) throw new Error("无效的机动开始时刻或持续时间");
  const index = segments.findIndex(segment => segment.id === candidate.id);
  if (index >= 0) {
    const previous = segments[index-1], next = segments[index+1];
    if (previous && (start < previous.start_s+previous.duration_s || start === previous.start_s)
      || next && (start+duration > next.start_s || start === next.start_s)) throw new Error("机动段必须位于相邻节点之间，燃烧期间不能重叠其他节点");
  } else if (segments.some(segment => start === segment.start_s
    || start < segment.start_s+segment.duration_s && start+duration > segment.start_s
    || segment.kind === "impulse" && segment.start_s > start && segment.start_s < start+duration)) {
    throw new Error("此时段已有机动，请选择相邻节点之间的空闲时段");
  }
}

/** A revision describes only what will execute after its effective boundary. */
export function remainingPlan(plan: ManeuverPlan, oldStart: number, effectiveTime: number, allowEmpty = false): ManeuverPlan {
  const result = clonePlan(plan);
  result.revision += 1;
  const elapsed = effectiveTime - oldStart;
  result.segments = result.segments.filter((s) => s.kind === "impulse" ? s.start_s >= elapsed : s.start_s + s.duration_s > elapsed);
  for (const segment of result.segments) {
    const cut = Math.max(0, elapsed - segment.start_s);
    segment.start_s = Math.max(0, segment.start_s - elapsed);
    if (cut > 0 && segment.kind === "burn") {
      const keys = segment.thrust_curve;
      const upper = keys.findIndex((key) => key.t_s >= cut);
      const a = keys[Math.max(0, upper - 1)]!;
      const b = keys[Math.max(0, upper)]!;
      const value = a.thrust_n + (b.thrust_n - a.thrust_n) * (cut - a.t_s) / (b.t_s - a.t_s || 1);
      segment.thrust_curve = [{ t_s: 0, thrust_n: value }, ...keys.filter((k) => k.t_s > cut).map((k) => ({ ...k, t_s: k.t_s - cut }))];
      const direction = segment.direction;
      if (direction.mode === "curve") {
        const upper = direction.keys.findIndex((key) => key.t_s >= cut);
        const a = direction.keys[Math.max(0, upper - 1)]!;
        const b = direction.keys[Math.max(0, upper)]!;
        const value = interpolateDirection(a.vector, b.vector, (cut - a.t_s) / (b.t_s - a.t_s || 1));
        direction.keys = [{ t_s: 0, vector: value }, ...direction.keys.filter((k) => k.t_s > cut).map((k) => ({ ...k, t_s: k.t_s - cut }))];
      }
      segment.duration_s -= cut;
    }
  }
  if (!result.segments.length && !allowEmpty) result.segments = [newSegment()];
  return result;
}

export function setDirectionMode(segment: ManeuverSegment, mode: ManeuverDirection["mode"]): void {
  segment.direction.mode = mode;
  if (mode === "frame") segment.direction.frame = "RTN";
  if (mode === "target" || mode === "vector") segment.direction.frame = "inertial";
  if (mode === "curve" && segment.kind === "impulse") throw new Error("脉冲机动不使用方向曲线");
  if (mode === "curve") segment.direction.keys = [{ t_s: 0, vector: [...segment.direction.vector] }, { t_s: segment.duration_s, vector: [...segment.direction.vector] }];
}
