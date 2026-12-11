import { computed, markRaw, ref, shallowRef, watch } from "vue";
import { defineStore } from "pinia";
import {
  DEFAULT_TRAJECTORY,
  DISTANCE_UNIT_KM,
  FUTURE_MAX_POINTS_COMMAND_MAX,
  FUTURE_MAX_POINTS_DEFAULT,
  FUTURE_REFRESH_MIN,
  FUTURE_SAMPLES_MAX,
  LEGACY_DEFAULT_PANEL_LAYOUT,
  PANEL_LAYOUT_STORAGE_KEY,
  PANEL_MANIFEST,
  SYNC_CHANNEL_NAME,
  TABLE_REFRESH_HZ_DEFAULT,
  TIME_UNIT_SECONDS,
  VIEWER_UPDATE_INTERVAL_MS,
  clamp,
  formatUtcGregorianMillis,
  parseUtcGregorianMillis,
} from "../domain/dashboard";
import { useStreamStore } from "./stream";
import { fromSceneAxes } from "../domain/viewCoordinates";
import type {
  BodyIndex,
  BodyVisualPreview,
  CameraState,
  DashboardCommand,
  DisplayFrame,
  DistanceUnit,
  PanelLayoutNode,
  Projection,
  StreamInfo,
  TimeUnit,
  TrajectorySettings,
  UnknownRecord,
  WorkerConfig,
} from "../types/dashboard";
import { isRecord, plainClone, sameBodyIndex } from "../types/dashboard";
import { maneuverOwnerId, maneuverSessionId } from "../domain/maneuverSession";
import {
  DEFAULT_SNAP_SIZE,
  isLayoutMode,
  normalizeSnapSize,
  normalizeWindowLayout,
  type LayoutMode,
  type WindowRect,
} from "../domain/windowLayout";

const LAYOUT_MODE_STORAGE_KEY = "cde2.layoutMode";
const SNAP_SIZE_STORAGE_KEY = "cde2.snapSize";
const WINDOW_LAYOUT_STORAGE_KEY = "cde2.windowLayout.v1";

const SYNC_THROTTLE_MS = 80;
const SNAPSHOT_WAIT_MS = 1_500;

function cloneTrajectory(settings: TrajectorySettings): TrajectorySettings {
  return { ...settings };
}

function defaultLayout(): PanelLayoutNode[] {
  return PANEL_MANIFEST.map((panel) => ({ ...panel.layout }));
}

function finiteNumber(value: unknown, fallback: number): number {
  if (value == null || (typeof value === "string" && value.trim() === "")) return fallback;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function makeWindowId(): string {
  return `win_${Date.now().toString(36)}_${Math.random().toString(36).slice(2)}`;
}

function sameRecord<T>(left: Record<string, T>, right: Record<string, T>): boolean {
  const leftKeys = Object.keys(left);
  const rightKeys = Object.keys(right);
  return leftKeys.length === rightKeys.length && leftKeys.every((key) => left[key] === right[key]);
}

function isDistanceUnit(value: unknown): value is DistanceUnit {
  return typeof value === "string" && value in DISTANCE_UNIT_KM;
}

function isTimeUnit(value: unknown): value is TimeUnit {
  return typeof value === "string" && value in TIME_UNIT_SECONDS;
}

function isCameraState(value: unknown): value is CameraState {
  if (!isRecord(value) || !Number.isFinite(Number(value.zoom)) || Number(value.zoom) <= 0) return false;
  return [value.position, value.target, value.up].every((vector) => Array.isArray(vector)
    && vector.length >= 3
    && vector.slice(0, 3).every((entry) => Number.isFinite(Number(entry))));
}

export const useWorkspaceStore = defineStore("workspace", () => {
  const stream = useStreamStore();
  const distanceUnit = ref<DistanceUnit>("km");
  const timeUnit = ref<TimeUnit>("s");
  const sceneDistanceUnit = ref<DistanceUnit>("km");
  const projection = ref<Projection>("xy");
  const focusBodyIdx = ref<BodyIndex | null>(null);
  const referenceBodyIdx = ref<BodyIndex | null>(null);
  const viewExtentOverride = ref<number | null>(null);
  const displayFrameOverrides = ref<Record<string, DisplayFrame>>({});
  const trajectoryDefault = ref<TrajectorySettings>(cloneTrajectory(DEFAULT_TRAJECTORY));
  const trajectoryDraft = ref<TrajectorySettings>(cloneTrajectory(DEFAULT_TRAJECTORY));
  const trajectoryOverrides = ref<Record<string, TrajectorySettings>>({});
  const trajectorySelection = ref<Record<string, boolean>>({});
  const tableRefreshHz = ref(TABLE_REFRESH_HZ_DEFAULT);
  const futureRefresh = ref(3_600);
  const filterText = ref("");
  const sortColumn = ref<string | null>(null);
  const sortAscending = ref(true);
  const groupCollapsed = ref<Record<string, boolean>>({});
  const panelLayout = ref<PanelLayoutNode[]>(defaultLayout());
  const layoutMode = ref<LayoutMode>("tiles");
  const snapSize = ref(DEFAULT_SNAP_SIZE);
  // null until the user first enters window mode; then derived from the tiles.
  const windowLayout = ref<WindowRect[] | null>(null);
  const cameraState = shallowRef<CameraState | null>(null);
  const tessellationUnitsPerPx = ref(1/32);
  const visualPreview = ref<BodyVisualPreview | null>(null);
  const isViewerWindow = new URLSearchParams(window.location.search).get("viewer") === "1";

  let channel: BroadcastChannel | null = null;
  const windowId = makeWindowId();
  let syncVersion = 0;
  const peerVersions = new Map<string, number>();
  let settingsTimer: number | null = null;
  let cameraTimer: number | null = null;
  let snapshotTimer: number | null = null;
  let pendingSnapshotRequestId: string | null = null;
  let pendingSnapshotResponderId: string | null = null;
  let applyingRemote = false;

  const distanceUnits = computed(() => Object.keys(DISTANCE_UNIT_KM) as DistanceUnit[]);
  const timeUnits = computed(() => Object.keys(TIME_UNIT_SECONDS) as TimeUnit[]);
  const selectedTimeSeconds = computed(() => TIME_UNIT_SECONDS[timeUnit.value]);
  const sceneKmPerRaw = computed(() => DISTANCE_UNIT_KM[sceneDistanceUnit.value]);
  const displayKmPerUnit = computed(() => DISTANCE_UNIT_KM[distanceUnit.value]);

  function rawDistanceToDisplay(value: unknown): number {
    return Number(value) * sceneKmPerRaw.value / displayKmPerUnit.value;
  }

  function displayDistanceToRaw(value: unknown): number {
    return Number(value) * displayKmPerUnit.value / sceneKmPerRaw.value;
  }

  function rawVelocityToDisplay(value: unknown): number {
    return rawDistanceToDisplay(value) * selectedTimeSeconds.value;
  }

  function displayVelocityToRaw(value: unknown): number {
    return displayDistanceToRaw(value) / selectedTimeSeconds.value;
  }

  function rawAccelerationToDisplay(value: unknown): number {
    return rawDistanceToDisplay(value) * selectedTimeSeconds.value ** 2;
  }

  function rawTimeToDisplay(value: unknown): number {
    return Number(value) / selectedTimeSeconds.value;
  }

  function displayTimeToRaw(value: unknown): number {
    return Number(value) * selectedTimeSeconds.value;
  }

  function rawAngularMomentumToDisplay(value: unknown): number {
    return Number(value) * sceneKmPerRaw.value ** 2 * selectedTimeSeconds.value / displayKmPerUnit.value ** 2;
  }

  function utcGregorianAt(rawSeconds: number): string {
    const basis = stream.tableFrame.streamInfo.time_basis;
    const epoch = parseUtcGregorianMillis(basis?.epoch_utcgregorian);
    return epoch == null ? "" : formatUtcGregorianMillis(epoch + rawSeconds * 1_000);
  }

  function persist(): void {
    localStorage.setItem("cde2.distanceUnit", distanceUnit.value);
    localStorage.setItem("cde2.timeUnit", timeUnit.value);
    localStorage.setItem("cde2.trailLength", String(trajectoryDefault.value.maxTrail));
    localStorage.setItem("cde2.trailSampleInterval", String(trajectoryDefault.value.trailSampleInterval));
    localStorage.setItem("cde2.tableRefreshHz", String(tableRefreshHz.value));
    localStorage.setItem("cde2.historyCompactEnabled", trajectoryDefault.value.historyCompactEnabled ? "1" : "0");
    localStorage.setItem("cde2.historyNearAge", String(trajectoryDefault.value.historyNearAge));
    localStorage.setItem("cde2.historyMidAge", String(trajectoryDefault.value.historyMidAge));
    localStorage.setItem("cde2.historyMidInterval", String(trajectoryDefault.value.historyMidInterval));
    localStorage.setItem("cde2.historyFarInterval", String(trajectoryDefault.value.historyFarInterval));
    localStorage.setItem("cde2.futureHorizon", String(trajectoryDefault.value.futureHorizon));
    localStorage.setItem("cde2.futureSamples", String(trajectoryDefault.value.futureSamples));
    localStorage.setItem("cde2.futureMode", trajectoryDefault.value.futureMode ?? "turns");
    localStorage.setItem("cde2.futureTurns", String(trajectoryDefault.value.futureTurns ?? 1.25));
    localStorage.setItem("cde2.futureRefresh", String(futureRefresh.value));
  }

  function restore(): void {
    const savedDistance = localStorage.getItem("cde2.distanceUnit");
    const savedTime = localStorage.getItem("cde2.timeUnit");
    if (isDistanceUnit(savedDistance)) distanceUnit.value = savedDistance;
    if (isTimeUnit(savedTime)) timeUnit.value = savedTime;
    trajectoryDefault.value = {
      maxTrail: clamp(Math.round(finiteNumber(localStorage.getItem("cde2.trailLength"), DEFAULT_TRAJECTORY.maxTrail)), 1, 20_000),
      trailSampleInterval: clamp(finiteNumber(localStorage.getItem("cde2.trailSampleInterval"), DEFAULT_TRAJECTORY.trailSampleInterval), 0, 31_536_000),
      historyCompactEnabled: localStorage.getItem("cde2.historyCompactEnabled") == null || localStorage.getItem("cde2.historyCompactEnabled") === "1",
      historyNearAge: Math.max(0, finiteNumber(localStorage.getItem("cde2.historyNearAge"), DEFAULT_TRAJECTORY.historyNearAge)),
      historyMidAge: Math.max(0, finiteNumber(localStorage.getItem("cde2.historyMidAge"), DEFAULT_TRAJECTORY.historyMidAge)),
      historyMidInterval: Math.max(0, finiteNumber(localStorage.getItem("cde2.historyMidInterval"), DEFAULT_TRAJECTORY.historyMidInterval)),
      historyFarInterval: Math.max(0, finiteNumber(localStorage.getItem("cde2.historyFarInterval"), DEFAULT_TRAJECTORY.historyFarInterval)),
      futureHorizon: Math.max(0, finiteNumber(localStorage.getItem("cde2.futureHorizon"), DEFAULT_TRAJECTORY.futureHorizon)),
      futureSamples: clamp(Math.round(finiteNumber(localStorage.getItem("cde2.futureSamples"), DEFAULT_TRAJECTORY.futureSamples)), 2, FUTURE_SAMPLES_MAX),
      futureMode: localStorage.getItem("cde2.futureMode") === "horizon" ? "horizon" : "turns",
      futureTurns: clamp(finiteNumber(localStorage.getItem("cde2.futureTurns"), 1.25), 0, 20),
    };
    trajectoryDraft.value = cloneTrajectory(trajectoryDefault.value);
    futureRefresh.value = Math.max(0, finiteNumber(localStorage.getItem("cde2.futureRefresh"), 3_600));
    tableRefreshHz.value = clamp(finiteNumber(localStorage.getItem("cde2.tableRefreshHz"), TABLE_REFRESH_HZ_DEFAULT), 0.2, 60);
    const savedLayout = localStorage.getItem(PANEL_LAYOUT_STORAGE_KEY);
    if (savedLayout) {
      try {
        setPanelLayout(JSON.parse(savedLayout));
      } catch {
        panelLayout.value = defaultLayout();
      }
    }
    const savedMode = localStorage.getItem(LAYOUT_MODE_STORAGE_KEY);
    if (isLayoutMode(savedMode)) layoutMode.value = savedMode;
    snapSize.value = normalizeSnapSize(localStorage.getItem(SNAP_SIZE_STORAGE_KEY) ?? DEFAULT_SNAP_SIZE);
    const savedWindows = localStorage.getItem(WINDOW_LAYOUT_STORAGE_KEY);
    if (savedWindows) {
      try {
        windowLayout.value = normalizeWindowLayout(JSON.parse(savedWindows), PANEL_MANIFEST.map((panel) => panel.id));
      } catch {
        windowLayout.value = null;
      }
    }
  }

  function setDistanceUnit(unit: DistanceUnit): void {
    if (!isDistanceUnit(unit)) return;
    distanceUnit.value = unit;
    persist();
    broadcastSettings();
  }

  function setTimeUnit(unit: TimeUnit): void {
    if (!isTimeUnit(unit)) return;
    timeUnit.value = unit;
    persist();
    broadcastSettings();
  }

  function applyStreamInfo(info: StreamInfo): void {
    const units = isRecord(info.units) ? info.units : {};
    const sourceUnit = units.position;
    const sourceKm = isDistanceUnit(sourceUnit) ? DISTANCE_UNIT_KM[sourceUnit] : NaN;
    const scale = Number(info.position_scale ?? 1);
    if (!Number.isFinite(sourceKm) || !Number.isFinite(scale) || scale <= 0) return;
    const kmPerRaw = sourceKm / scale;
    for (const [unit, target] of Object.entries(DISTANCE_UNIT_KM) as Array<[DistanceUnit, number]>) {
      if (Math.abs(Math.log(kmPerRaw / target)) < 1.0e-8) sceneDistanceUnit.value = unit;
    }
  }

  function setFocus(idx: BodyIndex | null): void {
    focusBodyIdx.value = idx;
    sendDisplayInterest();
    if (stream.tableFrame.streamInfo.sim_core_protocol) sendFutureSettings();
    broadcastSettings();
  }

  function setReference(idx: BodyIndex | null): void {
    referenceBodyIdx.value = idx;
    if (stream.tableFrame.streamInfo.sim_core_protocol) sendFutureSettings();
    broadcastSettings();
  }

  function setProjection(next: Projection): void {
    projection.value = next;
    broadcastSettings();
  }

  function toggleTrajectory(idx: BodyIndex, selected: boolean): void {
    trajectorySelection.value = { ...trajectorySelection.value, [String(idx)]: selected };
  }

  function setTrajectoryDefault(settings: TrajectorySettings): void {
    trajectoryDefault.value = cloneTrajectory(settings);
    persist();
    broadcastSettings();
  }

  function setTrajectoryOverrides(indices: BodyIndex[], settings: TrajectorySettings): void {
    const next = { ...trajectoryOverrides.value };
    for (const idx of indices) next[String(idx)] = cloneTrajectory(settings);
    trajectoryOverrides.value = next;
    persist();
    broadcastSettings();
  }

  function resetTrajectoryOverrides(indices: BodyIndex[]): void {
    const next = { ...trajectoryOverrides.value };
    for (const idx of indices) delete next[String(idx)];
    trajectoryOverrides.value = next;
    broadcastSettings();
  }

  function pruneCatalogState(): void {
    const live = new Set(stream.catalog.map((body) => String(body.idx)));
    const nextSelection = Object.fromEntries(Object.entries(trajectorySelection.value).filter(([idx]) => live.has(idx)));
    const nextTrajectory = Object.fromEntries(Object.entries(trajectoryOverrides.value).filter(([idx]) => live.has(idx)));
    const nextDisplayFrames = Object.fromEntries(Object.entries(displayFrameOverrides.value).filter(([idx]) => live.has(idx)));
    if (!sameRecord(trajectorySelection.value, nextSelection)) trajectorySelection.value = nextSelection;
    if (!sameRecord(trajectoryOverrides.value, nextTrajectory)) trajectoryOverrides.value = nextTrajectory;
    if (!sameRecord(displayFrameOverrides.value, nextDisplayFrames)) displayFrameOverrides.value = nextDisplayFrames;
    if (!stream.catalog.some((body) => sameBodyIndex(body.idx, focusBodyIdx.value))) focusBodyIdx.value = null;
    if (!stream.catalog.some((body) => sameBodyIndex(body.idx, referenceBodyIdx.value))) referenceBodyIdx.value = null;
  }

  function workerConfig(seekPreviewTargetTime: number | null): WorkerConfig {
    return {
      defaultTrajectory: cloneTrajectory(trajectoryDefault.value),
      bodyTrajectory: Object.fromEntries(Object.entries(trajectoryOverrides.value).map(([idx, settings]) => [idx, cloneTrajectory(settings)])),
      selectedTrails: Object.keys(trajectorySelection.value).filter(idx => trajectorySelection.value[idx]),
      focusBodyIdx: focusBodyIdx.value,
      referenceBodyIdx: referenceBodyIdx.value,
      displayFrameOverrides: plainClone(displayFrameOverrides.value),
      viewExtentOverride: viewExtentOverride.value,
      seekPreviewTargetTime,
      tableIntervalMs: Math.max(16, Math.round(1_000 / tableRefreshHz.value)),
      viewerIntervalMs: VIEWER_UPDATE_INTERVAL_MS,
    };
  }

  function effectiveFutureRequest(): { horizon: number; samples: number } {
    const settings = [trajectoryDefault.value, ...Object.values(trajectoryOverrides.value)];
    const horizon = settings.reduce((maximum, current) => Math.max(maximum, Number(current.futureHorizon) || 0), 0);
    let samples = 2;
    for (const current of settings) {
      const requested = Math.max(2, Number(current.futureSamples) || 2);
      if (horizon > 0 && current.futureHorizon > 0) samples = Math.max(samples, Math.ceil((requested - 1) * horizon / current.futureHorizon + 1));
      else samples = Math.max(samples, requested);
    }
    return { horizon, samples: clamp(Math.round(samples), 2, FUTURE_SAMPLES_MAX) };
  }

  function futurePriorityIndices(): number[] {
    const indices = new Set<number>();
    const add = (value: unknown): void => {
      if (value == null && stream.tableFrame.streamInfo.sim_core_protocol) return;
      const idx = Number(value);
      if (Number.isFinite(idx)) indices.add(idx);
    };
    Object.keys(trajectoryOverrides.value).forEach(add);
    Object.entries(trajectorySelection.value).forEach(([idx, selected]) => { if (selected) add(idx); });
    add(focusBodyIdx.value);
    add(referenceBodyIdx.value);
    const live = new Set(stream.catalog.map((body) => String(Number(body.idx))));
    return [...indices].filter((idx) => live.has(String(idx)));
  }

  function sendFutureSettings(): void {
    if (isViewerWindow) return;
    const request = effectiveFutureRequest();
    const priority = futurePriorityIndices();
    const reference = stream.catalog.find(b => sameBodyIndex(b.idx, referenceBodyIdx.value));
    const bodyCount = Math.max(1, stream.catalog.length);
    const priorityCount = priority.length;
    const requestedPoints = priorityCount > 0
      ? request.samples * priorityCount + Math.max(0, bodyCount - priorityCount) * 2
      : request.samples * bodyCount;
    const maxPoints = Math.min(FUTURE_MAX_POINTS_COMMAND_MAX, Math.max(FUTURE_MAX_POINTS_DEFAULT, requestedPoints));
    const command: DashboardCommand = {
      type: "command",
      target: "streamer",
      command: "future_settings",
      future_horizon: request.horizon,
      future_samples: request.samples,
      future_every: request.horizon > 0 ? Math.max(FUTURE_REFRESH_MIN, futureRefresh.value || 3_600) : 0,
      future_max_points: maxPoints,
      future_priority_indices: priority,
      ...(stream.tableFrame.streamInfo.sim_core_protocol ? {
        future_mode: trajectoryDefault.value.futureMode === "horizon" ? "adaptive_horizon" : "adaptive_turns",
        future_turns: trajectoryDefault.value.futureTurns ?? 1.25,
        reference_body_id: reference?.bodyId || reference?.id,
        future_priority_body_ids: stream.catalog.filter(b => priority.includes(Number(b.idx))).map(b => b.bodyId || b.id),
      } : {}),
    };
    stream.sendCommand(command);
  }

  function normalizeLayout(value: unknown): PanelLayoutNode[] {
    if (!Array.isArray(value)) return defaultLayout();
    const byId = new Map(value.filter(isRecord).map((entry) => [String(entry.id), entry]));
    if (value.length === LEGACY_DEFAULT_PANEL_LAYOUT.length && LEGACY_DEFAULT_PANEL_LAYOUT.every((node) => {
      const saved = byId.get(node.id);
      return saved && (["x", "y", "w", "h"] as const).every((key) => Number(saved[key]) === node[key]);
    })) return defaultLayout();
    const normalized = defaultLayout().filter((node) => byId.has(node.id)).map((fallback) => {
      const saved = byId.get(fallback.id);
      if (!saved) return fallback;
      return {
        id: fallback.id,
        x: Math.max(0, Math.round(finiteNumber(saved.x, fallback.x))),
        y: Math.max(0, Math.round(finiteNumber(saved.y, fallback.y))),
        w: clamp(Math.round(finiteNumber(saved.w, fallback.w)), 1, 12),
        h: Math.max(1, Math.round(finiteNumber(saved.h, fallback.h))),
      };
    });
    if (!normalized.length) return defaultLayout();
    // Append newly introduced panels below saved ones so GridStack cannot move
    // a user's custom tiles to resolve an overlap with a new default position.
    let bottom = Math.max(...normalized.map((node) => node.y + node.h));
    for (const fallback of defaultLayout()) {
      if (byId.has(fallback.id)) continue;
      normalized.push({ ...fallback, y: bottom });
      bottom += fallback.h;
    }
    return normalized;
  }

  function setPanelLayout(value: unknown): void {
    panelLayout.value = normalizeLayout(value);
    localStorage.setItem(PANEL_LAYOUT_STORAGE_KEY, JSON.stringify(panelLayout.value));
  }

  function setLayoutMode(mode: LayoutMode): void {
    if (!isLayoutMode(mode)) return;
    layoutMode.value = mode;
    localStorage.setItem(LAYOUT_MODE_STORAGE_KEY, mode);
  }

  function setSnapSize(size: number): void {
    snapSize.value = normalizeSnapSize(size);
    localStorage.setItem(SNAP_SIZE_STORAGE_KEY, String(snapSize.value));
  }

  /** Stores the floating windows; array order is the stacking order (last is frontmost). */
  function setWindowLayout(value: unknown): void {
    windowLayout.value = normalizeWindowLayout(value, PANEL_MANIFEST.map((panel) => panel.id));
    if (windowLayout.value) localStorage.setItem(WINDOW_LAYOUT_STORAGE_KEY, JSON.stringify(windowLayout.value));
    else localStorage.removeItem(WINDOW_LAYOUT_STORAGE_KEY);
  }

  function resetWindowLayout(): void {
    windowLayout.value = null;
    localStorage.removeItem(WINDOW_LAYOUT_STORAGE_KEY);
  }

  function resetPanelLayout(): void {
    panelLayout.value = defaultLayout();
    localStorage.removeItem(PANEL_LAYOUT_STORAGE_KEY);
  }

  function setCameraState(next: CameraState | null, shouldBroadcast = true): void {
    if (next && !isCameraState(next)) return;
    cameraState.value = next ? markRaw({ position: [...next.position], target: [...next.target], zoom: next.zoom, up: [...next.up] }) : null;
    sendDisplayInterest();
    if (shouldBroadcast) broadcastCamera();
  }

  function sendDisplayInterest(): void {
    const info = stream.tableFrame.streamInfo, frame = stream.viewerFrame;
    if (isViewerWindow || !info.sim_core_protocol || !frame || !stream.isConnected) return;
    const focus = stream.catalog.find(b => sameBodyIndex(b.idx, focusBodyIdx.value));
    const reference = stream.tableFrame.bodyState[String(referenceBodyIdx.value)];
    const camera = cameraState.value;
    const target = fromSceneAxes([camera?.target[0] ?? 0, camera?.target[1] ?? 0, camera?.target[2] ?? 0]);
    const meters = 1 / Number(info.position_scale || 1);
    const origin = focus ? [0, 0, 0] : [reference?.x ?? 0, reference?.y ?? 0, reference?.z ?? 0];
    const center = target.map((v, i) => (v / frame.scale + Number(origin[i])) * meters);
    stream.sendCommand({ type: "command", command: "sim_core.focus", target: "streamer", body_id: focus?.bodyId,
      follow_focus: !!focus, center_m: center, radius_m: frame.fitExtent * meters / (camera?.zoom || 1) });
  }

  function sharedSettings(): UnknownRecord {
    return {
      distanceUnit: distanceUnit.value,
      timeUnit: timeUnit.value,
      sceneDistanceUnit: sceneDistanceUnit.value,
      projection: projection.value,
      focusBodyIdx: focusBodyIdx.value,
      referenceBodyIdx: referenceBodyIdx.value,
      viewExtentOverride: viewExtentOverride.value,
      displayFrameOverrides: plainClone(displayFrameOverrides.value),
      globalTrajectory: cloneTrajectory(trajectoryDefault.value),
      trajectoryOverrides: plainClone(trajectoryOverrides.value),
      tableRefreshHz: tableRefreshHz.value,
      futureRefresh: futureRefresh.value,
      cameraState: cameraState.value ? { ...cameraState.value } : null,
    };
  }

  function applySharedSettings(value: unknown): void {
    if (!isRecord(value)) return;
    applyingRemote = true;
    try {
      if (isDistanceUnit(value.distanceUnit)) distanceUnit.value = value.distanceUnit;
      if (isTimeUnit(value.timeUnit)) timeUnit.value = value.timeUnit;
      if (isDistanceUnit(value.sceneDistanceUnit)) sceneDistanceUnit.value = value.sceneDistanceUnit;
      if (["xy", "xz", "yz"].includes(String(value.projection))) projection.value = value.projection as Projection;
      focusBodyIdx.value = value.focusBodyIdx as BodyIndex | null;
      referenceBodyIdx.value = value.referenceBodyIdx as BodyIndex | null;
      viewExtentOverride.value = Number.isFinite(Number(value.viewExtentOverride)) ? Number(value.viewExtentOverride) : null;
      if (isRecord(value.displayFrameOverrides)) displayFrameOverrides.value = plainClone(value.displayFrameOverrides) as Record<string, DisplayFrame>;
      const globalTrajectory = isRecord(value.globalTrajectory) ? value.globalTrajectory : value.trajectoryDefault;
      if (isRecord(globalTrajectory)) trajectoryDefault.value = { ...DEFAULT_TRAJECTORY, ...globalTrajectory } as TrajectorySettings;
      if (isRecord(value.trajectoryOverrides)) trajectoryOverrides.value = plainClone(value.trajectoryOverrides) as Record<string, TrajectorySettings>;
      tableRefreshHz.value = clamp(finiteNumber(value.tableRefreshHz, tableRefreshHz.value), 0.2, 60);
      futureRefresh.value = Math.max(0, finiteNumber(value.futureRefresh, futureRefresh.value));
      if (isCameraState(value.cameraState)) setCameraState(value.cameraState, false);
      persist();
    } finally {
      applyingRemote = false;
    }
  }

  function postSync(message: UnknownRecord): void {
    if (!channel) return;
    channel.postMessage({
      ...message,
      sourceWindowId: windowId,
      sourceIsViewer: isViewerWindow,
      sentAt: Date.now(),
    });
  }

  function broadcastSettings(immediate = false): void {
    if (applyingRemote || !channel) return;
    const send = (): void => {
      settingsTimer = null;
      syncVersion += 1;
      postSync({ kind: "shared_settings", syncVersion, settings: sharedSettings() });
    };
    if (immediate) {
      if (settingsTimer != null) window.clearTimeout(settingsTimer);
      settingsTimer = null;
      send();
    }
    else if (settingsTimer == null) settingsTimer = window.setTimeout(send, SYNC_THROTTLE_MS);
  }

  function broadcastCamera(immediate = false): void {
    if (applyingRemote || !channel || !cameraState.value) return;
    const send = (): void => {
      cameraTimer = null;
      syncVersion += 1;
      postSync({ kind: "camera_state", syncVersion, cameraState: cameraState.value });
    };
    if (immediate) {
      if (cameraTimer != null) window.clearTimeout(cameraTimer);
      cameraTimer = null;
      send();
    }
    else if (cameraTimer == null) cameraTimer = window.setTimeout(send, SYNC_THROTTLE_MS);
  }

  function broadcastVisualPreview(preview: BodyVisualPreview | null, targetWindowId?: string): void {
    if (isViewerWindow || !channel) return;
    postSync({ kind: "visual_preview", session: maneuverSessionId, syncVersion: ++syncVersion,
      targetWindowId, preview: preview ? plainClone(preview) : null });
  }

  function releaseVisualPreview(): void {
    if (visualPreview.value) broadcastVisualPreview(null);
  }

  watch(visualPreview, (preview) => broadcastVisualPreview(preview), { deep: true });

  function acceptPeerMessage(message: UnknownRecord): boolean {
    const source = String(message.sourceWindowId || "");
    if (!source || source === windowId) return false;
    const version = Number(message.syncVersion) || 0;
    if (version <= (peerVersions.get(source) || 0)) return false;
    peerVersions.set(source, version);
    return true;
  }

  async function handleSnapshotRequest(message: UnknownRecord): Promise<void> {
    try {
      const snapshot = await stream.exportState();
      syncVersion += 1;
      postSync({
        kind: "snapshot_response",
        targetWindowId: message.sourceWindowId,
        requestId: message.requestId,
        syncVersion,
        workerSnapshot: snapshot,
        settings: sharedSettings(),
      });
    } catch {
      // A peer can retry; a failed snapshot must not affect the live dashboard.
    }
  }

  function handleSyncMessage(value: unknown): void {
    if (!isRecord(value) || value.sourceWindowId === windowId) return;
    if (value.targetWindowId && value.targetWindowId !== windowId) return;
    const kind = String(value.kind || "");
    if (kind === "visual_preview_request") {
      if (value.session === maneuverSessionId && visualPreview.value)
        broadcastVisualPreview(visualPreview.value, String(value.sourceWindowId));
      return;
    }
    if (kind === "snapshot_request") {
      void handleSnapshotRequest(value);
      return;
    }
    if (kind === "snapshot_response") {
      if (!pendingSnapshotRequestId || value.requestId !== pendingSnapshotRequestId) return;
      if (pendingSnapshotResponderId && value.sourceIsViewer) return;
      pendingSnapshotResponderId = String(value.sourceWindowId || "");
      if (!value.sourceIsViewer) {
        if (snapshotTimer != null) window.clearTimeout(snapshotTimer);
        snapshotTimer = null;
        pendingSnapshotRequestId = null;
      }
      applySharedSettings(value.settings);
      stream.importState(value.workerSnapshot);
      if (acceptPeerMessage(value)) peerVersions.set(String(value.sourceWindowId), Number(value.syncVersion) || 0);
      return;
    }
    if (!acceptPeerMessage(value)) return;
    if (kind === "visual_preview" && isViewerWindow && !value.sourceIsViewer && value.session === maneuverSessionId) {
      const edit = value.preview;
      if (edit == null) visualPreview.value = null;
      else if (isRecord(edit) && (typeof edit.idx === "number" || typeof edit.idx === "string")
        && typeof edit.bodyId === "string" && isRecord(edit.visual)) {
        visualPreview.value = { idx: edit.idx, bodyId: edit.bodyId, visual: edit.visual,
          streamId: typeof edit.streamId === "string" ? edit.streamId : undefined };
      }
    }
    else if (kind === "shared_settings") applySharedSettings(value.settings);
    else if (kind === "camera_state" && isCameraState(value.cameraState)) setCameraState(value.cameraState, false);
    else if (kind === "clear_history") stream.clearHistory();
  }

  function initializeSync(): void {
    if (!("BroadcastChannel" in window) || channel) return;
    channel = markRaw(new BroadcastChannel(SYNC_CHANNEL_NAME));
    channel.onmessage = (event: MessageEvent<unknown>) => handleSyncMessage(event.data);
    window.addEventListener("pagehide", releaseVisualPreview);
    postSync({ kind: "hello" });
    if (isViewerWindow) {
      postSync({ kind: "visual_preview_request", session: maneuverSessionId });
      const requestId = `snapshot_${Date.now().toString(36)}_${Math.random().toString(36).slice(2)}`;
      pendingSnapshotRequestId = requestId;
      pendingSnapshotResponderId = null;
      postSync({ kind: "snapshot_request", requestId });
      snapshotTimer = window.setTimeout(() => {
        snapshotTimer = null;
        pendingSnapshotRequestId = null;
        pendingSnapshotResponderId = null;
      }, SNAPSHOT_WAIT_MS);
    }
  }

  function broadcastClearHistory(): void {
    stream.clearHistory();
    syncVersion += 1;
    postSync({ kind: "clear_history", syncVersion });
  }

  function openPopout(): void {
    const url = new URL(window.location.href);
    url.searchParams.set("viewer", "1");
    url.searchParams.set("maneuverOwner", maneuverOwnerId);
    url.searchParams.set("maneuverSession", maneuverSessionId);
    url.searchParams.set("v", String(Date.now()));
    window.open(url.toString(), "cde2_orbit_viewer", "popup=yes,width=1100,height=760");
  }

  function dispose(): void {
    releaseVisualPreview();
    window.removeEventListener("pagehide", releaseVisualPreview);
    if (settingsTimer != null) window.clearTimeout(settingsTimer);
    if (cameraTimer != null) window.clearTimeout(cameraTimer);
    if (snapshotTimer != null) window.clearTimeout(snapshotTimer);
    settingsTimer = null;
    cameraTimer = null;
    snapshotTimer = null;
    pendingSnapshotRequestId = null;
    pendingSnapshotResponderId = null;
    channel?.close();
    channel = null;
  }

  return {
    distanceUnit,
    timeUnit,
    sceneDistanceUnit,
    distanceUnits,
    timeUnits,
    projection,
    focusBodyIdx,
    referenceBodyIdx,
    viewExtentOverride,
    displayFrameOverrides,
    trajectoryDefault,
    trajectoryDraft,
    trajectoryOverrides,
    trajectorySelection,
    tableRefreshHz,
    futureRefresh,
    filterText,
    sortColumn,
    sortAscending,
    groupCollapsed,
    panelLayout,
    layoutMode,
    snapSize,
    windowLayout,
    cameraState,
    tessellationUnitsPerPx,
    visualPreview,
    isViewerWindow,
    selectedTimeSeconds,
    restore,
    persist,
    setDistanceUnit,
    setTimeUnit,
    applyStreamInfo,
    rawDistanceToDisplay,
    displayDistanceToRaw,
    rawVelocityToDisplay,
    displayVelocityToRaw,
    rawAccelerationToDisplay,
    rawTimeToDisplay,
    displayTimeToRaw,
    rawAngularMomentumToDisplay,
    utcGregorianAt,
    setFocus,
    setReference,
    setProjection,
    toggleTrajectory,
    setTrajectoryDefault,
    setTrajectoryOverrides,
    resetTrajectoryOverrides,
    pruneCatalogState,
    workerConfig,
    sendFutureSettings,
    setPanelLayout,
    resetPanelLayout,
    setLayoutMode,
    setSnapSize,
    setWindowLayout,
    resetWindowLayout,
    setCameraState,
    initializeSync,
    broadcastSettings,
    broadcastClearHistory,
    openPopout,
    dispose,
  };
});
