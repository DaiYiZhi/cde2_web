import { computed, reactive, ref, shallowRef } from "vue";
import { defineStore } from "pinia";
import {
  GMAT_CENTRAL_BODIES,
  MANEUVER_GROUPS,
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
  ManeuverDraft,
  SpawnDraft,
  UnknownRecord,
  ViewerFrame,
  VisualMetadata,
} from "../types/dashboard";
import { isRecord, plainClone, sameBodyIndex } from "../types/dashboard";

type ManeuverStatus = "idle" | "pending" | "ready" | "active" | "complete" | "error";

interface SeekPreview {
  targetTime: number | null;
  count: number | null;
  error: string;
  pending: boolean;
}

function bodyGroup(meta: BodyMetadata | undefined): string {
  const tags = isRecord(meta?.tags) ? meta.tags : {};
  return String(meta?.group || tags.group || "unknown");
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

  const maneuver = reactive<ManeuverDraft>({
    targetIdx: null,
    centralBody: "Earth",
    axes: "VNB",
    durationSeconds: 60,
    thrust: 1_000,
    isp: 300,
    dryMass: 850,
    fuelMass: 100,
    direction: { x: 1, y: 0, z: 0 },
    samples: 64,
  });
  const maneuverStatus = ref<ManeuverStatus>("idle");
  const maneuverError = ref("");
  const maneuverLastResult = shallowRef<InboundPacket | null>(null);
  const maneuverPendingCommand = ref("");
  let pendingManeuverSignature = "";
  const previewSignature = ref("");

  const maneuverTargets = computed(() => stream.catalog.filter((meta) => {
    const tags = isRecord(meta.tags) ? meta.tags : {};
    return MANEUVER_GROUPS.has(bodyGroup(meta)) && tags.dynamic === true && tags.rail_overlay === true;
  }));

  const selectedManeuverTarget = computed(() => maneuverTargets.value.find((body) => sameBodyIndex(body.idx, maneuver.targetIdx)) || null);
  const currentManeuverSignature = computed(() => JSON.stringify({
    targetIdx: maneuver.targetIdx,
    centralBody: maneuver.centralBody,
    axes: maneuver.axes,
    durationSeconds: maneuver.durationSeconds,
    thrust: maneuver.thrust,
    isp: maneuver.isp,
    dryMass: maneuver.dryMass,
    fuelMass: maneuver.fuelMass,
    direction: maneuver.direction,
    samples: maneuver.samples,
  }));
  const canSendManeuver = computed(() => Boolean(selectedManeuverTarget.value && stream.isConnected && maneuverStatus.value !== "pending"));
  const canCommitManeuver = computed(() => canSendManeuver.value
    && maneuverLastResult.value?.ok !== false
    && maneuverLastResult.value?.type === "maneuver_plan"
    && previewSignature.value === currentManeuverSignature.value);

  const maneuverFinalSpeed = computed(() => {
    const final = isRecord(maneuverLastResult.value?.final_state) ? maneuverLastResult.value.final_state : {};
    const [vx, vy, vz] = [finite(final.vx), finite(final.vy), finite(final.vz)];
    return Math.sqrt(vx * vx + vy * vy + vz * vz);
  });

  const maneuverStatusText = computed(() => {
    if (maneuverStatus.value === "pending") return `pending ${maneuverPendingCommand.value || "maneuver"}`;
    if (maneuverStatus.value === "active") return "burn active";
    if (maneuverStatus.value === "complete") return "burn complete";
    if (maneuverStatus.value === "error") return "maneuver failed";
    if (canCommitManeuver.value) return "preview ready";
    if (maneuverLastResult.value?.type === "maneuver_plan" && previewSignature.value !== currentManeuverSignature.value) return "preview stale — run again";
    return selectedManeuverTarget.value ? "ready" : "select dynamic body";
  });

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

  function ensureManeuverTarget(): void {
    if (selectedManeuverTarget.value) return;
    maneuver.targetIdx = maneuverTargets.value.find((body) => sameBodyIndex(body.idx, workspace.focusBodyIdx))?.idx ?? maneuverTargets.value[0]?.idx ?? null;
  }

  function useFocusForManeuver(): void {
    const focused = maneuverTargets.value.find((body) => sameBodyIndex(body.idx, workspace.focusBodyIdx));
    if (focused) {
      maneuver.targetIdx = focused.idx;
      maneuverError.value = "";
    } else {
      maneuverError.value = "focused body is not a dynamic overlay";
    }
  }

  function buildManeuverCommand(command: "plan_finite_burn" | "commit_finite_burn"): DashboardCommand {
    const target = selectedManeuverTarget.value;
    if (!target) throw new Error("select a dynamic overlay target first");
    const direction = [Number(maneuver.direction.x), Number(maneuver.direction.y), Number(maneuver.direction.z)];
    const magnitude = Math.sqrt(direction.reduce((sum, value) => sum + value * value, 0));
    if (!(maneuver.durationSeconds > 0)) throw new Error("duration must be positive");
    if (!(maneuver.thrust > 0)) throw new Error("thrust must be positive");
    if (!(maneuver.isp > 0)) throw new Error("Isp must be positive");
    if (!(maneuver.dryMass > 0)) throw new Error("dry mass must be positive");
    if (!(maneuver.fuelMass >= 0)) throw new Error("fuel mass must be non-negative");
    if (!(magnitude > 0)) throw new Error("direction must be non-zero");
    return {
      type: "command",
      target: "streamer",
      command,
      idx: target.idx,
      source_index: target.idx,
      body_id: target.id,
      duration_s: maneuver.durationSeconds,
      thrust_n: maneuver.thrust,
      isp_s: maneuver.isp,
      dry_mass_kg: maneuver.dryMass,
      fuel_mass_kg: maneuver.fuelMass,
      direction,
      axes: maneuver.axes || "VNB",
      central_body: maneuver.centralBody || "Earth",
      samples: clamp(Math.round(maneuver.samples || 64), 2, 4_096),
    };
  }

  function sendManeuver(command: "plan_finite_burn" | "commit_finite_burn"): void {
    if (command === "commit_finite_burn" && !canCommitManeuver.value) {
      maneuverStatus.value = "error";
      maneuverError.value = "preview is missing or stale";
      return;
    }
    try {
      const signature = currentManeuverSignature.value;
      if (!send(buildManeuverCommand(command))) throw new Error("websocket is not connected");
      maneuverStatus.value = "pending";
      maneuverPendingCommand.value = command;
      maneuverError.value = "";
      pendingManeuverSignature = signature;
    } catch (error: unknown) {
      maneuverStatus.value = "error";
      maneuverError.value = error instanceof Error ? error.message : String(error);
    }
  }

  function syncManeuverMass(packet: InboundPacket): void {
    const remaining = Number(packet.remaining_fuel_kg);
    if (Number.isFinite(remaining)) maneuver.fuelMass = Math.max(0, remaining);
    const final = isRecord(packet.final_state) ? packet.final_state : {};
    const finalMass = Number(final.mass_kg);
    if (Number.isFinite(finalMass)) maneuver.dryMass = Math.max(1, finalMass - maneuver.fuelMass);
  }

  function handleManeuverEvent(packet: InboundPacket): void {
    if (packet.type === "command_ack" && maneuverStatus.value === "pending" && packet.command === maneuverPendingCommand.value && packet.ok === false) {
      maneuverStatus.value = "error";
      maneuverPendingCommand.value = "";
      maneuverError.value = String(packet.error || "command was not accepted");
      return;
    }
    if (!["maneuver_plan", "maneuver_commit", "maneuver_complete"].includes(packet.type)) return;
    maneuverLastResult.value = packet;
    maneuverPendingCommand.value = "";
    if (packet.ok === false) {
      maneuverStatus.value = "error";
      maneuverError.value = String(packet.error || "maneuver failed");
    } else if (packet.type === "maneuver_commit") {
      maneuverStatus.value = "active";
      maneuverError.value = "";
      syncManeuverMass(packet);
    } else if (packet.type === "maneuver_complete") {
      maneuverStatus.value = "complete";
      maneuverError.value = "";
      syncManeuverMass(packet);
    } else {
      maneuverStatus.value = "ready";
      maneuverError.value = "";
      previewSignature.value = pendingManeuverSignature;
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

  function sendSetVisual(idx: BodyIndex, bodyId: string, visual: VisualMetadata): boolean {
    return send({
      type: "command",
      target: "streamer",
      command: "set_visual",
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
    handleManeuverEvent(packet);
  }

  return {
    timingDraft,
    timingEditing,
    paused,
    seekInput,
    seekPreview,
    spawn,
    maneuver,
    maneuverStatus,
    maneuverError,
    maneuverLastResult,
    maneuverTargets,
    selectedManeuverTarget,
    canSendManeuver,
    canCommitManeuver,
    maneuverFinalSpeed,
    maneuverStatusText,
    gmatCentralBodies: GMAT_CENTRAL_BODIES,
    applyTimingStatus,
    sendRuntimeTiming,
    togglePaused,
    refreshSeekPreview,
    updateSeekPreviewFromFrame,
    stepRuntime,
    jumpRuntime,
    ensureManeuverTarget,
    useFocusForManeuver,
    sendManeuver,
    sendAddBody,
    sendSetVisual,
    handleEvent,
  };
});
