export type OperatorRoute = "run" | "jolt" | "ephemeris" | "gmat" | "components";
export type ProcessState = "stopped" | "starting" | "ready" | "running" | "stopping" | "succeeded" | "failed";
export type ServiceState = "unknown" | "checking" | "online" | "degraded" | "offline";

export interface Availability {
  available: boolean;
  reason?: string;
}

export interface OperatorPlatform {
  os: "linux" | "windows" | "macos";
  environment: "wsl" | "native";
  pathStyle: "posix" | "windows";
  executableSuffix: "" | ".exe";
}

export interface RuntimeConfig {
  timeScale: string;
  outputFps: string;
  paused: boolean;
}

export interface DashboardConfig {
  source: "listen" | "connect" | "replay";
  listenHost: string;
  listenPort: string;
  connectEndpoint: string;
  replayPath: string;
  webPort: string;
  replaySpeed: string;
  gravityConstant: string;
  controlTargets: string[];
}

export interface StreamFutureConfig {
  horizon: string;
  samples: string;
  every: string;
  maxPoints: string;
  workers: string;
  backend: "native" | "gmat" | "auto";
  gmatCentralBody: string;
  gmatCentralIndex: string;
  gmatUnits: "auto" | "cm" | "m" | "km";
  gmatGroups: string[];
}

export interface StreamerConfig {
  source: "rebound" | "rails";
  inputPath: string;
  railsPath: string;
  snapshot: string;
  integrator: string;
  dt: string;
  epochUtcGregorian: string;
  tEnd: string;
  dtOut: string;
  future: StreamFutureConfig;
  dynamicBackend: "rebound" | "rk4" | "constant";
  positionScale: string;
  radiusScale: string;
  defaultRadius: string;
  objectLayer: string;
  includeStatic: boolean;
  realtime: boolean;
  timeScale: string;
  mode: "stdout" | "file" | "tcp" | "udp";
  outputPath: string;
  host: string;
  port: string;
  controlHost: string;
  controlPort: string;
}

export interface JoltConfig {
  binary: string;
  buildConfig: "Debug" | "Release" | "Distribution";
  mode: "rails" | "stream";
  railsPath: string;
  streamPort: string;
  streamTimeScale: string;
  controlPort: string;
  duration: string;
  physicsDt: string;
  timeScale: string;
  positionScale: string;
  radiusScale: string;
  originBody: string;
  threads: string;
  collisionSteps: string;
  realtime: boolean;
}

export interface EphemerisConfig {
  bspPaths: string[];
  downloadKernels: string[];
  tlsPath: string;
  bodyConfigPath: string;
  epoch: string;
  frame: string;
  bodies: string[];
  snapshotJsonPath: string;
  reboundOutputPath: string;
  writeRebound: boolean;
  railsOutputPath: string;
  writeRails: boolean;
  durationDays: string;
  sampleDtHours: string;
  railsUnits: "cm" | "m" | "km";
  moveToCom: boolean;
}

export interface GmatConfig {
  mode: "bridge" | "disabled";
  bridgeUrl: string;
  tokenFile: string;
  healthTimeoutS: string;
  futureTimeoutS: string;
  finiteBurnTimeoutS: string;
  futureFallback: "native" | "disabled";
  expectedVersion: string;
}

export interface OperatorConfig {
  runtimeProfile: "wsl";
  runtime: RuntimeConfig;
  dashboard: DashboardConfig;
  streamer: StreamerConfig;
  jolt: JoltConfig;
  ephemeris: EphemerisConfig;
  gmat: GmatConfig;
}

export interface ValidationIssue {
  path: string;
  code?: string;
  message: string;
}

export interface CommandSpec {
  kind: string;
  argv: string[];
  cwd?: string;
  display: string;
}

export interface PreviewBundle {
  commands: CommandSpec[];
  previewHash: string;
  issues: ValidationIssue[];
}

export interface ProcessSnapshot {
  key: string;
  label?: string;
  state: ProcessState;
  runId?: string;
  pid?: number;
  startedAt?: string;
  exitCode?: number | null;
  message?: string;
  activeConfigRevision?: number;
  activeCommand?: CommandSpec;
}

export interface LogEntry {
  seq: number;
  timestamp?: string;
  runId?: string;
  process?: string;
  level?: "debug" | "info" | "warning" | "error" | string;
  message: string;
}

export interface BootstrapResponse {
  schemaVersion: number;
  revision: number;
  config: OperatorConfig;
  previews: PreviewBundle;
  processes: ProcessSnapshot[] | Record<string, ProcessSnapshot>;
  eventSeq: number;
  dashboardUrl?: string;
  authHeader?: string;
  platform?: OperatorPlatform;
  capabilities?: OperatorCapabilities;
  services?: OperatorServices;
  operatorInstance?: { id: string; rootFingerprint: string };
}

export interface PreviewResponse extends PreviewBundle {
  config: OperatorConfig;
}

export interface FilePickRequest {
  kind: "open" | "openMultiple" | "save" | "directory";
  title?: string;
  initialPath?: string;
  filters?: Array<{ name: string; patterns: string[] }>;
  defaultExtension?: string;
}

export interface FilePickResponse {
  cancelled: boolean;
  paths: string[];
}

export type OperatorAction =
  | "workflow.startRealtime" | "workflow.startDemo"
  | "process.startDashboard" | "process.stopDashboard"
  | "process.startStreamer" | "process.stopStreamer"
  | "process.startJolt" | "process.stopJolt" | "process.stopJoltStreamer" | "process.buildJolt" | "process.stopJoltBuild"
  | "ephemeris.downloadKernels" | "ephemeris.listKernels" | "ephemeris.convert" | "ephemeris.stop"
  | "ephemeris.useDownloadKeys" | "ephemeris.useReboundOutput" | "ephemeris.useRailsOutput"
  | "gmat.validate" | "gmat.download" | "gmat.startGui" | "gmat.startConsole" | "gmat.startBatch"
  | "gmat.stop" | "gmat.openFolder" | "gmat.openBatchOutput"
  | "runtime.applyTiming" | "system.stopAll" | "system.shutdown" | "system.openDashboard";

export interface OperatorCapabilities {
  filePicker: Availability;
  openExternal: Availability;
  actions: Partial<Record<OperatorAction, Availability>>;
}

export interface GmatBridgeStatus {
  state: ServiceState;
  ready: boolean;
  code?: string;
  message?: string;
  checkedAt?: string;
  endpoint?: string;
  bridgeVersion?: string;
  runtimeVersion?: string;
  sourceCommit?: string;
  localSourceCommit?: string;
  sourceDirty?: boolean;
  localSourceDirty?: boolean;
  capabilities?: string[];
  queueDepth?: number;
  generation?: number;
}

export interface OperatorServices {
  gmatBridge: GmatBridgeStatus;
}

export interface ServiceRefreshResponse {
  capabilities?: OperatorCapabilities;
  services: Partial<OperatorServices>;
}

export interface ActionRequest {
  action: OperatorAction;
  configRevision: number;
  previewHash: string;
  runId?: string;
  params?: Record<string, unknown>;
}

export interface ActionResponse {
  ok: boolean;
  action: OperatorAction;
  processes?: ProcessSnapshot[] | Record<string, ProcessSnapshot>;
  dashboardUrl?: string;
  message?: string;
  config?: OperatorConfig;
  revision?: number;
  previews?: PreviewBundle;
  services?: Partial<OperatorServices>;
  [key: string]: unknown;
}

export interface EventEnvelope {
  type: string;
  seq: number;
  payload: unknown;
}

export const DEFAULT_OPERATOR_PLATFORM: OperatorPlatform = {
  os: "linux",
  environment: "wsl",
  pathStyle: "posix",
  executableSuffix: "",
};

export const DEFAULT_OPERATOR_CAPABILITIES: OperatorCapabilities = {
  filePicker: { available: false, reason: "WSL Operator 使用手工输入的 POSIX 路径。" },
  openExternal: { available: false, reason: "网页由当前浏览器打开。" },
  actions: {},
};

export const UNKNOWN_OPERATOR_SERVICES: OperatorServices = {
  gmatBridge: { state: "unknown", ready: false },
};

export const EMPTY_CONFIG: OperatorConfig = {
  runtimeProfile: "wsl",
  runtime: { timeScale: "1.0", outputFps: "30", paused: false },
  dashboard: {
    source: "listen", listenHost: "127.0.0.1", listenPort: "7777", connectEndpoint: "127.0.0.1:7777",
    replayPath: "examples/replays/dashboard_sample.jsonl", webPort: "8788", replaySpeed: "1", gravityConstant: "1.0",
    controlTargets: ["127.0.0.1:7778", "127.0.0.1:7779"],
  },
  streamer: {
    source: "rebound", inputPath: "examples/inputs/many_body_100.bin", railsPath: "temp/ephemeris/rails/solar_system_de440.trk",
    snapshot: "-1", integrator: "", dt: "", epochUtcGregorian: "", tEnd: "3600", dtOut: "0.1",
    future: { horizon: "3600", samples: "720", every: "60", maxPoints: "24000", workers: "1", backend: "native", gmatCentralBody: "Earth", gmatCentralIndex: "-1", gmatUnits: "auto", gmatGroups: ["ship", "probe", "debris"] },
    dynamicBackend: "rebound", positionScale: "1.0", radiusScale: "1.0", defaultRadius: "0.02",
    objectLayer: "MOVING", includeStatic: true, realtime: true, timeScale: "1.0", mode: "tcp",
    outputPath: "temp/ephemeris/outputs/rebound_jolt.jsonl", host: "127.0.0.1", port: "7777", controlHost: "127.0.0.1", controlPort: "7778",
  },
  jolt: {
    binary: "bin/JoltConsumer", buildConfig: "Release", mode: "rails",
    railsPath: "temp/ephemeris/rails/solar_system_de440.trk", streamPort: "7777", streamTimeScale: "1.0", controlPort: "7779",
    duration: "3600", physicsDt: "0.0166667", timeScale: "1.0", positionScale: "1e-11", radiusScale: "1e-11",
    originBody: "earth", threads: "", collisionSteps: "1", realtime: true,
  },
  ephemeris: {
    bspPaths: [], downloadKernels: ["de440", "naif0012", "mars_moons", "jupiter_moons", "saturn_moons", "asteroids_300", "pluto_moons"],
    tlsPath: "third_party/ephemeris/kernels/naif0012.tls", bodyConfigPath: "resources/ephemeris/body_constants.json", epoch: "2026-05-21 00:00:00 UTC",
    frame: "ECLIPJ2000", bodies: [], snapshotJsonPath: "temp/ephemeris/outputs/solar_system_de440.json",
    reboundOutputPath: "temp/ephemeris/outputs/solar_system_de440.bin", writeRebound: true, railsOutputPath: "temp/ephemeris/rails/solar_system_de440.trk",
    writeRails: true, durationDays: "365", sampleDtHours: "1", railsUnits: "cm", moveToCom: false,
  },
  gmat: {
    mode: "bridge", bridgeUrl: "http://127.0.0.1:8791", tokenFile: "",
    healthTimeoutS: "2.0", futureTimeoutS: "120.0", finiteBurnTimeoutS: "180.0", futureFallback: "native", expectedVersion: "R2026a",
  },
};

export function cloneConfig(config: OperatorConfig): OperatorConfig {
  return JSON.parse(JSON.stringify(config)) as OperatorConfig;
}

function normalizeEditable(template: unknown, value: unknown): unknown {
  if (typeof template === "string") return value === null || value === undefined ? template : String(value);
  if (typeof template === "boolean") return typeof value === "boolean" ? value : template;
  if (Array.isArray(template)) return Array.isArray(value) ? value.map((item) => String(item ?? "")) : [...template];
  if (template && typeof template === "object") {
    const source = value && typeof value === "object" ? value as Record<string, unknown> : {};
    return Object.fromEntries(Object.entries(template as Record<string, unknown>).map(([key, child]) => [key, normalizeEditable(child, source[key])]));
  }
  return value ?? template;
}

/** Keep numeric editor drafts as strings even when the Python DTO emits numbers/null. */
export function normalizeConfig(value: unknown): OperatorConfig {
  return normalizeEditable(EMPTY_CONFIG, value) as OperatorConfig;
}
