export type BodyIndex = number | string;
export type Projection = "xy" | "xz" | "yz";
export type ConnectionStatus = "connected" | "connecting" | "disconnected" | "error";
export type DistanceUnit = "cm" | "m" | "km" | "Mm" | "Gm" | "AU";
export type TimeUnit = "s" | "min" | "h" | "d" | "wk" | "mo" | "yr";

export interface UnknownRecord {
  [key: string]: unknown;
}

export interface VisualOrientation extends UnknownRecord {
  mode?: string;
  forward_axis?: string;
  forwardAxis?: string;
  yaw?: number;
  pitch?: number;
  roll?: number;
}

export interface VisualMetadata extends UnknownRecord {
  geometry?: string;
  geometry_color?: string;
  icon_size_px?: number;
  orbit_color?: string;
  dimensions?: Record<string, number>;
  orientation?: VisualOrientation;
}

export interface BodyVisualPreview {
  idx: BodyIndex;
  bodyId: string;
  streamId?: string;
  visual: VisualMetadata;
}

export interface BodyMetadata extends UnknownRecord {
  idx: BodyIndex;
  id: string;
  bodyId?: string;
  m?: number;
  r?: number;
  group?: string;
  tags?: UnknownRecord;
  visual?: VisualMetadata;
}

export interface BodyState extends UnknownRecord {
  idx?: BodyIndex;
  id?: string;
  m?: number;
  r?: number;
  x?: number;
  y?: number;
  z?: number;
  vx?: number;
  vy?: number;
  vz?: number;
  ax?: number;
  ay?: number;
  az?: number;
  ngax?: number;
  ngay?: number;
  ngaz?: number;
  visual?: VisualMetadata;
}

export interface OrbitState extends UnknownRecord {
  a?: number | null;
  e?: number | null;
  inc?: number | null;
  Omega?: number | null;
  omega?: number | null;
  f?: number | null;
  P?: number | null;
  n?: number | null;
  h?: number | null;
  h_orb?: number;
  d?: number | null;
  v?: number | null;
  r_peri?: number | null;
  r_apo?: number | null;
  rhill?: number | null;
}

export interface RuntimeTimingStatus extends UnknownRecord {
  time_scale: number;
  output_fps: number;
  dt_out: number;
  paused: boolean;
}

export interface TimeBasis extends UnknownRecord {
  type?: string;
  unit?: string;
  epoch_utcgregorian?: string;
  epoch_et_seconds_tdb?: number;
  source?: string;
}

export interface StreamInfo extends UnknownRecord {
  units?: string | UnknownRecord;
  G?: number;
  position_scale?: number;
  radius_scale?: number;
  time_basis?: TimeBasis;
}

export interface EnergyPoint {
  t: number;
  energy: number;
}

export interface DisplayFrame extends UnknownRecord {
  mode?: string;
  refIdx?: BodyIndex;
  refName?: string;
  source?: string;
}

export interface TableFrame {
  authoritativeTime?: number;
  catalogVersion: number;
  bodies?: BodyMetadata[];
  bodyState: Record<string, BodyState>;
  bodyOrbit: Record<string, OrbitState>;
  displayBodyState: Record<string, BodyState>;
  displayBodyOrbit: Record<string, OrbitState>;
  displayFrames: Record<string, DisplayFrame>;
  simTime: number;
  G: number;
  streamInfo: StreamInfo;
  runtimeTiming: RuntimeTimingStatus;
  totalHistoryPoints: number;
  futureAvailableHorizon: number;
  futureDt: number;
  futureSourceTime: number;
  energyHistory: EnergyPoint[];
}

export interface TrailSegment {
  part?: number;
  idx: BodyIndex;
  group: string;
  kind?: string;
  points: Float32Array;
}

/** On the ordered Worker port, points may replace a range of the preceding segment. */
export interface WireTrailSegment extends TrailSegment {
  patch?: { offset: number; length: number };
}

export interface ViewerFrame {
  focusOrigin?: [number, number, number];
  /** Scene-axis translation of the local Float32 positions and line vertices. */
  renderOrigin?: [number, number, number];
  version: number;
  simTime: number;
  G: number;
  fitExtent: number;
  scale: number;
  refName: string;
  focusName: string;
  bodyIdx: BodyIndex[];
  bodyIds: string[];
  bodyGroups: string[];
  bodyVisuals: Array<VisualMetadata | null>;
  bodyPositions: Float32Array;
  bodyRadii: Float32Array;
  bodyVelocities: Float32Array;
  bodyRelativePositions: Float32Array;
  historySegments: TrailSegment[];
  futureSegments: TrailSegment[];
  maneuverSegments: TrailSegment[];
  previewTargetTime: number | null;
  previewBodyCount: number;
  previewBodyIdx: BodyIndex[];
  previewBodyIds: string[];
  previewBodyGroups: string[];
  previewBodyVisuals: Array<VisualMetadata | null>;
  previewBodyPositions: Float32Array;
  previewBodyRadii: Float32Array;
  previewBodyVelocities: Float32Array;
  previewBodyRelativePositions: Float32Array;
  totalHistoryPoints: number;
  futureAvailableHorizon: number;
  futureDt: number;
}

export interface TrajectorySettings {
  maxTrail: number;
  trailSampleInterval: number;
  historyCompactEnabled: boolean;
  historyNearAge: number;
  historyMidAge: number;
  historyMidInterval: number;
  historyFarInterval: number;
  futureHorizon: number;
  futureSamples: number;
  futureMode?: "horizon" | "turns";
  futureTurns?: number;
}

export interface WorkerConfig {
  selectedTrails?: string[];
  defaultTrajectory: TrajectorySettings;
  bodyTrajectory: Record<string, TrajectorySettings>;
  focusBodyIdx: BodyIndex | null;
  referenceBodyIdx: BodyIndex | null;
  displayFrameOverrides: Record<string, DisplayFrame>;
  viewExtentOverride: number | null;
  seekPreviewTargetTime: number | null;
  tableIntervalMs: number;
  viewerIntervalMs: number;
}

export type WorkerRequest =
  | { type: "enable_trail_patches"; displayClock?: boolean }
  | { type: "viewer_frame_ack"; sequence: number }
  | { type: "set_maneuver_preview"; packet: UnknownRecord | null }
  | { type: "set_render_origin"; origin: [number, number, number] }
  | { type: "set_tessellation_scale"; unitsPerPx: number }
  | { type: "configure"; config: WorkerConfig }
  | { type: "ingest"; text: string }
  | { type: "ingest_binary"; buffer: ArrayBuffer }
  | { type: "export_state"; requestId: string | null }
  | { type: "import_state"; snapshot: UnknownRecord }
  | { type: "clear_history" }
  | { type: "compact_history" }
  | { type: "set_seek_preview"; targetTime: number | null }
  | { type: "request_table" }
  | { type: "request_viewer" };

export type WorkerResponse =
  | { type: "viewer_frame"; frame: ViewerFrame; sequence?: number }
  | ({ type: "table_frame" } & TableFrame)
  | { type: "event"; event: InboundPacket }
  | { type: "parse_error"; error: string }
  | { type: "export_state"; requestId: string | null; snapshot: UnknownRecord };

export interface InboundPacket extends UnknownRecord {
  type: string;
  ok?: boolean;
  command?: string;
  error?: string;
  t?: number;
}

export interface DashboardCommand extends UnknownRecord {
  type: "command";
  target: "streamer" | "runtime" | string;
  command: string;
}

export interface CommandDispatchResult {
  ok: boolean;
  command: string;
  error?: string;
}

export interface UiEvent {
  id: number;
  type: string;
  label: string;
  detail: string;
  ok?: boolean;
}

export interface CameraState {
  position: number[];
  target: number[];
  zoom: number;
  up: number[];
}

export interface PanelLayoutNode {
  id: string;
  x: number;
  y: number;
  w: number;
  h: number;
}

export type TabletPanelGroup = "data" | "trajectory" | "control" | "events";

export interface PanelDefinition {
  id: "objects" | "trajectory" | "maneuver" | "bodies" | "spawn" | "events" | "energy";
  title: string;
  component: string;
  group: TabletPanelGroup;
  layout: PanelLayoutNode;
  minW: number;
  minH: number;
}

export interface SpawnDraft {
  id: string;
  group: string;
  mode: "orbit" | "state";
  frame: "reference" | "focus" | "primary" | "inertial";
  radius: number;
  a: number;
  e: number;
  inc: number;
  raan: number;
  argp: number;
  phi: number;
  time: number;
  x: number;
  y: number;
  z: number;
  vx: number;
  vy: number;
  vz: number;
  visual: VisualMetadata;
}

export function isRecord(value: unknown): value is UnknownRecord {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function isInboundPacket(value: unknown): value is InboundPacket {
  return isRecord(value) && typeof value.type === "string";
}

function isFloat32Array(value: unknown): value is Float32Array {
  return value instanceof Float32Array;
}

function hasViewerArrays(value: UnknownRecord): boolean {
  if (value.renderOrigin !== undefined && !(Array.isArray(value.renderOrigin) &&
      value.renderOrigin.length === 3 && value.renderOrigin.every(Number.isFinite))) return false;
  const arrays = [
    "bodyIdx",
    "bodyIds",
    "bodyGroups",
    "bodyVisuals",
    "historySegments",
    "futureSegments",
    "maneuverSegments",
    "previewBodyIdx",
    "previewBodyIds",
    "previewBodyGroups",
    "previewBodyVisuals",
  ];
  const typedArrays = [
    "bodyPositions",
    "bodyRadii",
    "bodyVelocities",
    "bodyRelativePositions",
    "previewBodyPositions",
    "previewBodyRadii",
    "previewBodyVelocities",
    "previewBodyRelativePositions",
  ];
  if (!arrays.every((key) => Array.isArray(value[key]))) return false;
  if (!typedArrays.every((key) => isFloat32Array(value[key]))) return false;
  for (const key of ["historySegments", "futureSegments", "maneuverSegments"]) {
    const segments = value[key] as unknown[];
    if (!segments.every((segment) => isRecord(segment) && isFloat32Array(segment.points))) return false;
  }
  return typeof value.version === "number" && typeof value.scale === "number" && typeof value.fitExtent === "number";
}

export function isWorkerResponse(value: unknown): value is WorkerResponse {
  if (!isRecord(value) || typeof value.type !== "string") return false;
  if (value.type === "viewer_frame") return isRecord(value.frame) && hasViewerArrays(value.frame);
  if (value.type === "table_frame") {
    return typeof value.simTime === "number"
      && isRecord(value.bodyState)
      && isRecord(value.bodyOrbit)
      && isRecord(value.displayBodyState)
      && isRecord(value.displayBodyOrbit)
      && isRecord(value.displayFrames)
      && isRecord(value.streamInfo)
      && isRecord(value.runtimeTiming)
      && Array.isArray(value.energyHistory)
      && (value.bodies == null || Array.isArray(value.bodies));
  }
  if (value.type === "event") return isInboundPacket(value.event);
  if (value.type === "parse_error") return typeof value.error === "string";
  return value.type === "export_state" && isRecord(value.snapshot);
}

export function sameBodyIndex(a: BodyIndex | null | undefined, b: BodyIndex | null | undefined): boolean {
  if (a == null || b == null || a === "" || b === "") return false;
  const left = Number(a);
  const right = Number(b);
  return Number.isFinite(left) && Number.isFinite(right) ? left === right : String(a) === String(b);
}

export function plainClone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}
