import type {
  DistanceUnit,
  PanelDefinition,
  PanelLayoutNode,
  TimeUnit,
  TrajectorySettings,
  VisualMetadata,
} from "../types/dashboard";

export const DISTANCE_UNIT_KM: Record<DistanceUnit, number> = {
  cm: 1.0e-5,
  m: 1.0e-3,
  km: 1,
  Mm: 1.0e3,
  Gm: 1.0e6,
  AU: 149_597_870.7,
};

export const TIME_UNIT_SECONDS: Record<TimeUnit, number> = {
  s: 1,
  min: 60,
  h: 3_600,
  d: 86_400,
  wk: 604_800,
  mo: 2_629_800,
  yr: 31_557_600,
};

export const GROUP_COLORS: Record<string, string> = {
  star: "#a96c0b",
  planet: "#326cdb",
  dwarf_planet: "#737d90",
  moon: "#5474a4",
  asteroid: "#a16c32",
  kbo: "#087e99",
  ship: "#bd3b87",
  probe: "#22845a",
  debris: "#8952b6",
  unknown: "#758195",
};

export const GROUP_ORDER = [
  "star",
  "planet",
  "dwarf_planet",
  "moon",
  "asteroid",
  "kbo",
  "ship",
  "probe",
  "debris",
  "unknown",
] as const;

export const GROUP_LABELS: Record<string, string> = {
  star: "恒星 Star",
  planet: "行星 Planet",
  dwarf_planet: "矮行星 Dwarf Planet",
  moon: "卫星 Moon",
  asteroid: "小行星 Asteroid",
  kbo: "柯伊伯带 KBO",
  ship: "飞船 Ship",
  probe: "探测器 Probe",
  debris: "碎片 Debris",
  unknown: "未知 Unknown",
};

export const MANEUVER_GROUPS = new Set(["ship", "probe", "debris"]);
export const FUTURE_HORIZON_MAX = 31_536_000;
export const FUTURE_SAMPLES_MAX = 8_192;
export const FUTURE_REFRESH_MIN = 60;
export const FUTURE_MAX_POINTS_DEFAULT = 24_000;
export const FUTURE_MAX_POINTS_COMMAND_MAX = 500_000;
export const VIEWER_UPDATE_INTERVAL_MS = 50;
export const TABLE_REFRESH_HZ_DEFAULT = 4;
export const PANEL_LAYOUT_STORAGE_KEY = "cde2.panelLayout.v3";
export const SYNC_CHANNEL_NAME = "cde2.dashboard.sync.v1";

export const DEFAULT_TRAJECTORY: TrajectorySettings = {
  maxTrail: 300,
  trailSampleInterval: 1,
  historyCompactEnabled: true,
  historyNearAge: 300,
  historyMidAge: 3_600,
  historyMidInterval: 10,
  historyFarInterval: 60,
  futureHorizon: 86_400,
  futureSamples: 720,
};

// Only this exact former default is migrated; custom v3 workspaces remain intact.
export const LEGACY_DEFAULT_PANEL_LAYOUT: readonly PanelLayoutNode[] = [
  { id: "orbit", x: 0, y: 0, w: 8, h: 8 },
  { id: "trajectory", x: 8, y: 0, w: 4, h: 4 },
  { id: "maneuver", x: 8, y: 4, w: 4, h: 4 },
  { id: "bodies", x: 0, y: 8, w: 8, h: 7 },
  { id: "spawn", x: 8, y: 8, w: 4, h: 5 },
  { id: "events", x: 8, y: 13, w: 4, h: 3 },
  { id: "energy", x: 0, y: 15, w: 8, h: 3 },
];

export const PANEL_MANIFEST: readonly PanelDefinition[] = [
  { id: "objects", title: "Objects", component: "ObjectListPanel", group: "data", layout: { id: "objects", x: 0, y: 0, w: 2, h: 7 }, minW: 2, minH: 3 },
  { id: "orbit", title: "Orbit View", component: "OrbitPanel", group: "primary", layout: { id: "orbit", x: 2, y: 0, w: 6, h: 8 }, minW: 4, minH: 4 },
  { id: "trajectory", title: "Trajectories", component: "TrajectoryPanel", group: "trajectory", layout: { id: "trajectory", x: 8, y: 0, w: 4, h: 5 }, minW: 3, minH: 3 },
  { id: "maneuver", title: "Maneuver", component: "ManeuverPanel", group: "control", layout: { id: "maneuver", x: 8, y: 5, w: 4, h: 9 }, minW: 3, minH: 3 },
  { id: "bodies", title: "Bodies", component: "BodyTablePanel", group: "data", layout: { id: "bodies", x: 2, y: 8, w: 6, h: 6 }, minW: 4, minH: 4 },
  { id: "spawn", title: "Create Body", component: "SpawnPanel", group: "control", layout: { id: "spawn", x: 0, y: 7, w: 2, h: 7 }, minW: 2, minH: 4 },
  { id: "energy", title: "Energy Drift", component: "EnergyPanel", group: "data", layout: { id: "energy", x: 0, y: 14, w: 4, h: 4 }, minW: 3, minH: 2 },
  { id: "events", title: "Events", component: "EventsPanel", group: "events", layout: { id: "events", x: 4, y: 14, w: 8, h: 4 }, minW: 3, minH: 2 },
] as const;

export const VISUAL_GEOMETRIES = ["sphere", "box", "cone", "cylinder", "capsule", "disk"] as const;
export const VISUAL_ORIENTATION_MODES = ["velocity", "velocity_reverse", "orbit_normal", "orbit_normal_reverse", "euler"] as const;
export const VISUAL_FORWARD_AXES = ["+z", "-z", "+x", "-x", "+y", "-y"] as const;
export const VISUAL_DIMENSION_FIELDS: Record<string, string[]> = {
  sphere: ["radius"],
  box: ["width", "height", "depth"],
  cone: ["radius", "height"],
  cylinder: ["radius", "height"],
  capsule: ["radius", "height"],
  disk: ["radius", "thickness"],
};

export function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}

export function defaultForwardAxis(geometry: string): string {
  return geometry === "cone" ? "-z" : "+z";
}

export function defaultVisual(radius = 0.02): VisualMetadata {
  return {
    geometry: "sphere",
    dimensions: {
      radius,
      width: radius * 2,
      height: radius * 4,
      depth: radius * 2,
      thickness: radius * 0.2,
    },
    orientation: { mode: "velocity", forward_axis: "+z", yaw: 0, pitch: 0, roll: 0 },
  };
}

export function cloneVisual(visual: VisualMetadata | undefined, fallbackRadius = 0.02): VisualMetadata {
  const base = defaultVisual(fallbackRadius);
  const geometry = String(visual?.geometry || base.geometry);
  return {
    ...base,
    ...visual,
    geometry,
    dimensions: { ...base.dimensions, ...(visual?.dimensions || {}) },
    orientation: {
      ...base.orientation,
      ...(visual?.orientation || {}),
      forward_axis: String(visual?.orientation?.forward_axis || defaultForwardAxis(geometry)),
    },
  };
}

export function formatNumber(value: unknown, digits = 4): string {
  const number = Number(value);
  if (!Number.isFinite(number)) return "--";
  if (number === 0) return "0";
  if (Math.abs(number) >= 1.0e6 || Math.abs(number) < 1.0e-2) return number.toExponential(Math.max(0, digits - 1));
  return number.toFixed(digits).replace(/\.?0+$/, "");
}

const UTCG_MONTH_LABELS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const UTCG_MONTHS = Object.freeze(Object.fromEntries(UTCG_MONTH_LABELS.map((label, index) => [label.toLowerCase(), index])));

export function parseUtcGregorianMillis(value: unknown): number | null {
  const match = String(value || "").trim().match(/^(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4})\s+(\d{1,2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?$/);
  if (!match) return null;
  const month = UTCG_MONTHS[match[2]!.slice(0, 3).toLowerCase()];
  if (month == null) return null;
  const [day, year, hour, minute, second] = [match[1], match[3], match[4], match[5], match[6]].map(Number);
  const millis = Number(`${match[7] || ""}000`.slice(0, 3));
  const stamp = Date.UTC(year!, month, day!, hour!, minute!, second!, millis);
  const date = new Date(stamp);
  return date.getUTCFullYear() === year && date.getUTCMonth() === month && date.getUTCDate() === day && date.getUTCHours() === hour && date.getUTCMinutes() === minute && date.getUTCSeconds() === second ? stamp : null;
}

export function formatUtcGregorianMillis(value: number): string {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "";
  return `${String(date.getUTCDate()).padStart(2, "0")} ${UTCG_MONTH_LABELS[date.getUTCMonth()]} ${date.getUTCFullYear()} ${String(date.getUTCHours()).padStart(2, "0")}:${String(date.getUTCMinutes()).padStart(2, "0")}:${String(date.getUTCSeconds()).padStart(2, "0")}.${String(date.getUTCMilliseconds()).padStart(3, "0")}`;
}

export function parseAbsoluteMillis(value: unknown): number | null {
  const text = String(value || "").trim();
  if (!text) return null;
  const utcGregorian = parseUtcGregorianMillis(text.replace(/\s+UTC$/i, ""));
  if (utcGregorian != null) return utcGregorian;
  let raw = text.replace(/\s+UTC$/i, "");
  if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) raw = `${raw}T00:00:00Z`;
  else {
    if (!raw.includes("T") && raw.includes(" ")) raw = raw.replace(" ", "T");
    if (!/(z|[+-]\d{2}:?\d{2})$/i.test(raw)) raw = `${raw}Z`;
  }
  const stamp = Date.parse(raw);
  return Number.isFinite(stamp) ? stamp : null;
}

export function parseDurationSeconds(value: unknown): number | null {
  const match = String(value || "").trim().toLowerCase().match(/^\+?\s*(-?\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)?$/);
  if (!match) return null;
  const amount = Number(match[1]);
  if (!Number.isFinite(amount)) return null;
  const unit = match[2] || "s";
  return amount * (unit.startsWith("d") ? 86_400 : unit.startsWith("h") ? 3_600 : unit.startsWith("m") ? 60 : 1);
}
