import { computed, reactive, ref } from "vue";
import { defineStore } from "pinia";
import {
  clamp,
  cloneVisual,
  defaultVisual,
  parseAbsoluteMillis,
  parseDurationSeconds,
} from "../domain/dashboard";
import { useEventsStore } from "./events";
import { useStreamStore } from "./stream";
import { useWorkspaceStore } from "./workspace";
import type {
  BodyIndex,
  BodyMetadata,
  BodyState,
  DashboardCommand,
  InboundPacket,
  SpawnDraft,
  UnknownRecord,
  ViewerFrame,
  VisualMetadata,
} from "../types/dashboard";
import { isRecord, plainClone, sameBodyIndex } from "../types/dashboard";

interface SeekPreview {
  targetTime: number | null;
  count: number | null;
  error: string;
  pending: boolean;
}

function finite(value: unknown, fallback = 0): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

export const useRuntimeStore = defineStore("runtime", () => {
  const stream = useStreamStore();
  const workspace = useWorkspaceStore();
  const events = useEventsStore();

  const timingDraft = reactive({ timeScale: 1, outputFps: 30 });
  const timingEditing = reactive({ timeScale: false, outputFps: false });
  const paused = ref(false);
  const lastPositiveScale = ref(1);
  const seekInput = ref("");
  const seekPreview = reactive<SeekPreview>({ targetTime: null, count: null, error: "", pending: false });
  let lastSeekPreviewTarget: number | null = null;

  const spawn = reactive<SpawnDraft>({
    id: "probe_1",
    group: "probe",
    mode: "orbit",
    frame: "reference",
    radius: 0.02,
    a: 1,
    e: 0,
    inc: 0,
    raan: 0,
    argp: 0,
    phi: 0,
    time: 0,
    x: 0,
    y: 0,
    z: 0,
    vx: 0,
    vy: 0,
    vz: 0,
    visual: defaultVisual(0.02),
  });
  let spawnCounter = 1;

  function send(command: DashboardCommand): boolean {
    const result = stream.sendCommand(command);
    if (!result.ok) events.appendDispatch(result);
    return result.ok;
  }

  function applyTimingStatus(packet: UnknownRecord, syncDraft = true): void {
    const scale = finite(packet.time_scale, stream.tableFrame.runtimeTiming.time_scale);
    const fps = finite(packet.output_fps, stream.tableFrame.runtimeTiming.output_fps);
    paused.value = Boolean(packet.paused);
    if (scale > 0) {
      lastPositiveScale.value = scale;
      if (syncDraft && !timingEditing.timeScale) timingDraft.timeScale = scale;
    }
    if (fps > 0 && syncDraft && !timingEditing.outputFps) timingDraft.outputFps = fps;
  }

  function sendRuntimeTiming(): void {
    const requestedScale = Number(timingDraft.timeScale);
    const shouldPause = paused.value || requestedScale <= 0;
    const scale = requestedScale > 0 ? requestedScale : lastPositiveScale.value || 1;
    if (scale > 0) lastPositiveScale.value = scale;
    const outputFps = Math.max(0.001, Number(timingDraft.outputFps) || 30);
    send({ type: "command", target: "runtime", command: "runtime_timing", time_scale: scale, output_fps: outputFps, paused: shouldPause });
  }

  function togglePaused(): void {
    paused.value = !paused.value;
    if (!paused.value && timingDraft.timeScale <= 0) timingDraft.timeScale = lastPositiveScale.value || 1;
    sendRuntimeTiming();
  }

  function resolveRuntimeJump(raw: unknown): { fields: UnknownRecord; targetTime: number } {
    const text = String(raw || "").trim();
    if (!text) throw new Error("jump input is blank");
    const targetMatch = text.match(/^t\s*=\s*(-?\d+(?:\.\d+)?)\s*$/i);
    const current = stream.tableFrame.simTime;
    if (targetMatch) {
      const target = Number(targetMatch[1]);
      if (!Number.isFinite(target)) throw new Error("target time is invalid");
      if (target < current - 1.0e-9) throw new Error("target time is before current time");
      return { fields: { target_time: target }, targetTime: target };
    }
    const duration = parseDurationSeconds(text);
    if (duration != null) {
      if (duration < -1.0e-9) throw new Error("duration cannot move backward");
      const delta = Math.max(0, duration);
      return { fields: { delta_seconds: delta }, targetTime: current + delta };
    }
    const targetStamp = parseAbsoluteMillis(text);
    if (targetStamp == null) throw new Error("use a duration, t=<seconds>, ISO date, or UTCGregorian date");
    const epochStamp = parseAbsoluteMillis(stream.tableFrame.streamInfo.time_basis?.epoch_utcgregorian);
    if (epochStamp == null) throw new Error("absolute date jump requires stream time_basis");
    const target = (targetStamp - epochStamp) / 1_000;
    if (target < current - 1.0e-9) throw new Error("target date is before current time");
    return { fields: { target_time: target }, targetTime: target };
  }

  function samePreviewTarget(a: number | null, b: number | null): boolean {
    if (a == null || b == null) return a == null && b == null;
    const scale = Math.max(1, Math.abs(a), Math.abs(b));
    return Math.abs(a - b) <= scale * 1.0e-9;
  }

  function clearSeekPreview(error = ""): void {
    if (lastSeekPreviewTarget != null) stream.setSeekPreview(null);
    lastSeekPreviewTarget = null;
    Object.assign(seekPreview, { targetTime: null, count: null, error, pending: false });
  }

  function refreshSeekPreview(): void {
    if (!seekInput.value.trim()) {
      clearSeekPreview();
      return;
    }
    try {
      const resolved = resolveRuntimeJump(seekInput.value);
      const changed = !samePreviewTarget(lastSeekPreviewTarget, resolved.targetTime);
      Object.assign(seekPreview, { targetTime: resolved.targetTime, count: changed ? null : seekPreview.count, error: "", pending: changed || seekPreview.pending });
      if (changed) {
        lastSeekPreviewTarget = resolved.targetTime;
        stream.setSeekPreview(resolved.targetTime);
      }
    } catch (error: unknown) {
      clearSeekPreview(error instanceof Error ? error.message : String(error));
    }
  }

  function updateSeekPreviewFromFrame(frame: ViewerFrame | null): void {
    if (!frame || seekPreview.targetTime == null || !samePreviewTarget(Number(frame.previewTargetTime), seekPreview.targetTime)) return;
    seekPreview.count = Math.max(0, Math.floor(Number(frame.previewBodyCount) || 0));
    seekPreview.pending = false;
  }

  function sendRuntimeSeek(fields: UnknownRecord): void {
    send({ type: "command", target: "runtime", command: "runtime_seek", pause_after: true, ...fields });
  }

  function stepRuntime(deltaSeconds: number): void {
    sendRuntimeSeek({ delta_seconds: deltaSeconds });
  }

  function jumpRuntime(): void {
    try {
      sendRuntimeSeek(resolveRuntimeJump(seekInput.value).fields);
    } catch (error: unknown) {
      events.appendDispatch({ ok: false, command: "runtime_seek", error: error instanceof Error ? error.message : String(error) });
    }
  }

  function bodyMeta(idx: BodyIndex): BodyMetadata | undefined {
    return stream.catalog.find((body) => sameBodyIndex(body.idx, idx));
  }

  function bodyState(idx: BodyIndex): BodyState {
    return stream.tableFrame.bodyState[String(idx)] || {};
  }

  function primaryBodyIdx(): number {
    const idx = Number(stream.catalog[0]?.idx);
    return Number.isFinite(idx) ? idx : -1;
  }

  function selectedSpawnFrameIndex(): number {
    if (spawn.frame === "primary") return primaryBodyIdx();
    if (spawn.frame === "reference") return Number(bodyMeta(workspace.referenceBodyIdx ?? "")?.idx ?? -1);
    if (spawn.frame === "focus") return Number(bodyMeta(workspace.focusBodyIdx ?? "")?.idx ?? -1);
    return -1;
  }

  function validateSpawnFrame(frameIdx: number): void {
    if (spawn.frame === "reference" && frameIdx < 0) throw new Error("Frame is reference, but no reference body is set");
    if (spawn.frame === "focus" && frameIdx < 0) throw new Error("Frame is focus, but no focused body is set");
    if (spawn.frame === "primary" && frameIdx < 0) throw new Error("Frame is primary, but no primary body is available");
    if (spawn.mode === "orbit" && spawn.frame === "inertial") throw new Error("elements mode needs a body frame");
    if (spawn.mode === "orbit" && frameIdx < 0) throw new Error("elements mode needs a valid central body frame");
  }

  function positiveBodyValue(idx: BodyIndex, key: "m" | "r"): number {
    const value = Number(bodyState(idx)[key] ?? bodyMeta(idx)?.[key]);
    return Number.isFinite(value) && value > 0 ? value : 0;
  }

  function solveKeplerEllipse(meanAnomaly: number, eccentricity: number): number {
    const twoPi = Math.PI * 2;
    const mean = ((meanAnomaly % twoPi) + twoPi) % twoPi;
    let eccentric = eccentricity < 0.8 ? mean : Math.PI;
    for (let iteration = 0; iteration < 12; iteration += 1) {
      const derivative = 1 - eccentricity * Math.cos(eccentric);
      if (Math.abs(derivative) < 1.0e-14) break;
      const delta = (eccentric - eccentricity * Math.sin(eccentric) - mean) / derivative;
      eccentric -= delta;
      if (Math.abs(delta) < 1.0e-12) break;
    }
    return eccentric;
  }

  function eccentricAnomalyFromTrue(trueAnomaly: number, eccentricity: number): number {
    const cosine = Math.cos(trueAnomaly);
    const sine = Math.sin(trueAnomaly);
    const denominator = 1 + eccentricity * cosine;
    if (Math.abs(denominator) < 1.0e-15) return Math.PI;
    const root = Math.sqrt(Math.max(0, 1 - eccentricity * eccentricity));
    return Math.atan2(root * sine / denominator, (eccentricity + cosine) / denominator);
  }

  function rotatePerifocal(x: number, y: number, inclination: number, raan: number, argp: number): { x: number; y: number; z: number } {
    const [cosO, sinO, cosI, sinI, cosW, sinW] = [Math.cos(raan), Math.sin(raan), Math.cos(inclination), Math.sin(inclination), Math.cos(argp), Math.sin(argp)];
    return {
      x: (cosO * cosW - sinO * sinW * cosI) * x + (-cosO * sinW - sinO * cosW * cosI) * y,
      y: (sinO * cosW + cosO * sinW * cosI) * x + (-sinO * sinW + cosO * cosW * cosI) * y,
      z: sinW * sinI * x + cosW * sinI * y,
    };
  }

  function orbitalElementsToState(frameIdx: number): Pick<SpawnDraft, "x" | "y" | "z" | "vx" | "vy" | "vz"> {
    const mu = stream.tableFrame.G * positiveBodyValue(frameIdx, "m");
    if (!(mu > 0)) throw new Error("central body has no positive GM");
    if (!(spawn.a > 0)) throw new Error("a must be positive");
    if (!(spawn.e >= 0 && spawn.e < 1)) throw new Error("e must be in [0, 1)");
    const centralRadius = positiveBodyValue(frameIdx, "r");
    if (centralRadius > 0 && spawn.a * (1 - spawn.e) <= centralRadius) throw new Error("periapsis is inside the central body");
    const toRadians = (degrees: number): number => degrees * Math.PI / 180;
    const [inclination, raan, argp, phi] = [spawn.inc, spawn.raan, spawn.argp, spawn.phi].map(toRadians);
    const meanMotion = Math.sqrt(mu / spawn.a ** 3);
    const initialEccentric = eccentricAnomalyFromTrue(phi!, spawn.e);
    const initialMean = initialEccentric - spawn.e * Math.sin(initialEccentric);
    const eccentric = solveKeplerEllipse(initialMean + meanMotion * spawn.time, spawn.e);
    const root = Math.sqrt(Math.max(0, 1 - spawn.e ** 2));
    const denominator = Math.max(1.0e-15, 1 - spawn.e * Math.cos(eccentric));
    const position = rotatePerifocal(spawn.a * (Math.cos(eccentric) - spawn.e), spawn.a * root * Math.sin(eccentric), inclination!, raan!, argp!);
    const velocity = rotatePerifocal(-spawn.a * meanMotion * Math.sin(eccentric) / denominator, spawn.a * meanMotion * root * Math.cos(eccentric) / denominator, inclination!, raan!, argp!);
    return { x: position.x, y: position.y, z: position.z, vx: velocity.x, vy: velocity.y, vz: velocity.z };
  }

  function nextSpawnId(): string {
    do spawnCounter += 1;
    while (stream.catalog.some((body) => body.id === `probe_${spawnCounter}`));
    return `probe_${spawnCounter}`;
  }

  function sendAddBody(): void {
    const frameIdx = selectedSpawnFrameIndex();
    try {
      validateSpawnFrame(frameIdx);
      const vector = spawn.mode === "orbit" ? orbitalElementsToState(frameIdx) : { x: spawn.x, y: spawn.y, z: spawn.z, vx: spawn.vx, vy: spawn.vy, vz: spawn.vz };
      const id = spawn.id || nextSpawnId();
      const frameMeta = bodyMeta(frameIdx);
      if (send({
        type: "command",
        target: "streamer",
        command: "add_body",
        body_id: id,
        display_name: id,
        group: spawn.group,
        frame_mode: spawn.frame,
        frame_idx: frameIdx,
        frame_body_id: frameMeta?.id ?? null,
        radius: Math.max(0, spawn.radius),
        visual: plainClone(spawn.visual),
        ...vector,
      })) spawn.id = nextSpawnId();
    } catch (error: unknown) {
      events.appendDispatch({ ok: false, command: "add_body", error: error instanceof Error ? error.message : String(error) });
    }
  }

  function sendSetVisual(idx: BodyIndex, bodyId: string, visual: VisualMetadata, requestId: string): boolean {
    return send({
      type: "command",
      target: "streamer",
      command: "set_visual",
      request_id: requestId,
      idx,
      source_index: idx,
      body_id: bodyId,
      visual: plainClone(cloneVisual(visual)),
    });
  }

  function handleEvent(packet: InboundPacket): void {
    if (packet.type === "runtime_timing") applyTimingStatus(packet);
    if (packet.type === "runtime_seek" && packet.ok !== false) {
      clearSeekPreview();
      if ("paused" in packet) paused.value = Boolean(packet.paused);
    }
  }

  return {
    timingDraft,
    timingEditing,
    paused,
    seekInput,
    seekPreview,
    spawn,
    applyTimingStatus,
    sendRuntimeTiming,
    togglePaused,
    refreshSeekPreview,
    updateSeekPreviewFromFrame,
    stepRuntime,
    jumpRuntime,
    sendAddBody,
    sendSetVisual,
    handleEvent,
  };
});
