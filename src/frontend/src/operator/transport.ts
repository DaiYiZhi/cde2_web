import type {
  ActionRequest, ActionResponse, BootstrapResponse, EventEnvelope, FilePickRequest, FilePickResponse,
  LogEntry, OperatorConfig, PreviewResponse, ProcessSnapshot, ServiceRefreshResponse, ValidationIssue,
} from "./types";

const API_ROOT = "/api/operator/v1";
const TOKEN_KEY = "cde2.operator.authToken.v1";
let authHeader = "X-CDE2-Operator-Token";

function tokenFromHash(): string {
  const raw = window.location.hash.slice(1);
  const match = raw.match(/(?:^|[?&])token=([^&]+)/);
  if (match) return decodeURIComponent(match[1] ?? "");
  if (raw && !["run", "jolt", "ephemeris", "gmat", "components"].includes(raw) && !raw.includes("=")) return decodeURIComponent(raw);
  return "";
}

export function initializeAuth(): string {
  const fromHash = tokenFromHash();
  if (fromHash) sessionStorage.setItem(TOKEN_KEY, fromHash);
  if (fromHash || !window.location.hash) window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}#run`);
  return fromHash || sessionStorage.getItem(TOKEN_KEY) || "";
}

export function getAuthToken(): string {
  return sessionStorage.getItem(TOKEN_KEY) || "";
}

export class OperatorApiError extends Error {
  status: number;
  issues: ValidationIssue[];
  payload: unknown;

  constructor(status: number, message: string, issues: ValidationIssue[] = [], payload?: unknown) {
    super(message);
    this.name = "OperatorApiError";
    this.status = status;
    this.issues = issues;
    this.payload = payload;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  if (init.body) headers.set("Content-Type", "application/json");
  const token = getAuthToken();
  if (token) headers.set(authHeader, token);
  const response = await fetch(`${API_ROOT}${path}`, { ...init, headers, cache: "no-store" });
  const text = await response.text();
  let payload: unknown = {};
  if (text) {
    try { payload = JSON.parse(text); } catch { payload = { error: text }; }
  }
  if (!response.ok) {
    const data = payload as { error?: string; message?: string; issues?: ValidationIssue[] };
    throw new OperatorApiError(response.status, data.error || data.message || `Operator request failed (${response.status})`, data.issues || [], payload);
  }
  return payload as T;
}

export async function getBootstrap(): Promise<BootstrapResponse> {
  const data = await request<BootstrapResponse>("/bootstrap");
  if (data.authHeader) authHeader = data.authHeader;
  return data;
}

export function previewConfig(config: OperatorConfig, signal?: AbortSignal): Promise<PreviewResponse> {
  return request<PreviewResponse>("/preview", { method: "POST", body: JSON.stringify({ config }), signal });
}

export function saveConfig(revision: number, config: OperatorConfig): Promise<BootstrapResponse> {
  return request<BootstrapResponse>("/config", { method: "PUT", body: JSON.stringify({ revision, config }) });
}

export function sendAction(body: ActionRequest): Promise<ActionResponse> {
  return request<ActionResponse>("/actions", { method: "POST", body: JSON.stringify(body) });
}

export function getGmatBridgeService(): Promise<ServiceRefreshResponse> {
  return request<ServiceRefreshResponse>("/services/gmat-bridge");
}

export function pickFiles(body: FilePickRequest): Promise<FilePickResponse> {
  return request<FilePickResponse>("/files/pick", { method: "POST", body: JSON.stringify(body) });
}

export async function getLogs(after?: number): Promise<{ entries: LogEntry[]; nextSeq: number; dropped?: number }> {
  const suffix = after === undefined ? "" : `?after=${encodeURIComponent(after)}`;
  const response = await request<{ entries?: unknown[]; nextSeq?: number; dropped?: number }>(`/logs${suffix}`);
  return {
    entries: (response.entries || []).map((entry) => normalizeLogEntry(entry)),
    nextSeq: Number(response.nextSeq || 0),
    dropped: Number(response.dropped || 0),
  };
}

export interface EventConnection {
  close: () => void;
}

export function connectEvents(options: {
  lastSeq: number;
  onEvent: (event: EventEnvelope) => void;
  onState: (state: "connecting" | "connected" | "disconnected") => void;
  onGap: () => void;
}): EventConnection {
  let stopped = false;
  let socket: WebSocket | null = null;
  let retryTimer = 0;
  let expected = options.lastSeq;

  const connect = () => {
    if (stopped) return;
    options.onState("connecting");
    const scheme = window.location.protocol === "https:" ? "wss:" : "ws:";
    socket = new WebSocket(`${scheme}//${window.location.host}${API_ROOT}/events`);
    socket.addEventListener("open", () => {
      options.onState("connected");
      socket?.send(JSON.stringify({ type: "auth", token: getAuthToken(), lastSeq: expected }));
    });
    socket.addEventListener("message", (message) => {
      try {
        const event = JSON.parse(String(message.data)) as EventEnvelope;
        if (!Number.isFinite(event.seq)) return;
        // A snapshot is not an event replay: it only contains current process
        // state. If its sequence moved past the bootstrap/reconnect cursor,
        // configuration or log events may have happened in that interval even
        // when the difference is exactly one.
        if (event.type === "snapshot") {
          if (event.seq > expected) options.onGap();
          expected = Math.max(expected, event.seq);
          options.onEvent(event);
          return;
        }
        if (expected > 0 && event.seq > expected + 1) options.onGap();
        if (event.seq <= expected) return;
        expected = event.seq;
        options.onEvent(event);
      } catch { /* malformed extension events are ignored */ }
    });
    socket.addEventListener("close", () => {
      options.onState("disconnected");
      if (!stopped) retryTimer = window.setTimeout(connect, 900);
    });
    socket.addEventListener("error", () => socket?.close());
  };
  connect();
  return {
    close: () => {
      stopped = true;
      window.clearTimeout(retryTimer);
      socket?.close();
    },
  };
}

export function normalizeProcesses(source: ProcessSnapshot[] | Record<string, ProcessSnapshot> | undefined): ProcessSnapshot[] {
  if (!source) return [];
  if (Array.isArray(source)) return source.map((value) => normalizeProcess(value));
  return Object.entries(source).map(([key, value]) => normalizeProcess(value, key));
}

export function normalizeProcess(value: ProcessSnapshot | Record<string, unknown>, fallbackKey = "unknown"): ProcessSnapshot {
  const source = value as ProcessSnapshot & { slot?: string };
  return { ...source, key: source.key || source.slot || fallbackKey };
}

export function normalizeLogEntry(value: unknown, fallbackSeq = 0): LogEntry {
  const source = (value || {}) as Partial<LogEntry> & { line?: unknown; slot?: unknown };
  return {
    ...source,
    seq: Number(source.seq || fallbackSeq),
    message: String(source.message ?? source.line ?? ""),
    process: source.process || (source.slot === undefined ? undefined : String(source.slot)),
  };
}
