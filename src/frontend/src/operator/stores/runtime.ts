import { defineStore } from "pinia";
import { getBootstrap, getGmatBridgeService, normalizeProcess, normalizeProcesses, OperatorApiError, sendAction } from "../transport";
import {
  DEFAULT_OPERATOR_CAPABILITIES,
  DEFAULT_OPERATOR_PLATFORM,
  UNKNOWN_OPERATOR_SERVICES,
  type ActionResponse,
  type Availability,
  type EventEnvelope,
  type GmatBridgeStatus,
  type OperatorAction,
  type OperatorCapabilities,
  type OperatorPlatform,
  type OperatorServices,
  type ProcessSnapshot,
} from "../types";
import { useOperatorConfigStore } from "./config";

const GMAT_BRIDGE_ACTIONS = new Set<OperatorAction>(["gmat.startConsole", "gmat.startBatch"]);
const GMAT_BRIDGE_ERROR_CODES = new Set([
  "gmat_bridge_offline", "gmat_bridge_timeout", "gmat_bridge_incompatible", "gmat_bridge_auth_failed",
]);

function capabilityFor(capabilities: OperatorCapabilities, action: OperatorAction): Availability {
  return capabilities.actions[action] || { available: true };
}

function serviceCheckedAt(status: GmatBridgeStatus): number | null {
  if (!status.checkedAt) return null;
  const value = Date.parse(status.checkedAt);
  return Number.isFinite(value) ? value : null;
}

function isStaleServiceStatus(current: GmatBridgeStatus, incoming: GmatBridgeStatus): boolean {
  const currentCheckedAt = serviceCheckedAt(current);
  const incomingCheckedAt = serviceCheckedAt(incoming);
  return currentCheckedAt !== null && incomingCheckedAt !== null && incomingCheckedAt < currentCheckedAt;
}

function isGmatBridgeReady(status: GmatBridgeStatus): boolean {
  // A degraded service is diagnostic-only even if an older backend happened
  // to forward health.ready=true alongside a version/source mismatch.
  return status.state === "online" && status.ready === true;
}

export const useOperatorRuntimeStore = defineStore("operatorRuntime", {
  state: () => ({
    processes: [] as ProcessSnapshot[],
    eventSeq: 0,
    socketState: "disconnected" as "connecting" | "connected" | "disconnected",
    loading: true,
    acting: "" as OperatorAction | "",
    safetyActing: "" as OperatorAction | "",
    message: "",
    error: "",
    platform: { ...DEFAULT_OPERATOR_PLATFORM },
    platformAdvertised: false,
    capabilities: {
      filePicker: { ...DEFAULT_OPERATOR_CAPABILITIES.filePicker },
      openExternal: { ...DEFAULT_OPERATOR_CAPABILITIES.openExternal },
      actions: {},
    } as OperatorCapabilities,
    capabilitiesAdvertised: false,
    services: { gmatBridge: { ...UNKNOWN_OPERATOR_SERVICES.gmatBridge } } as OperatorServices,
    servicesAdvertised: false,
    serviceRefreshing: false,
  }),
  getters: {
    process: (state) => (key: string) => state.processes.find((item) => item.key === key),
    canStop: (state) => (key: string) => {
      const process = state.processes.find((item) => item.key === key);
      return Boolean(process?.runId && ["starting", "ready", "running"].includes(process.state));
    },
    anyRunning: (state) => state.processes.some((item) => ["starting", "ready", "running", "stopping"].includes(item.state)),
    platformLabel: (state) => state.platform.environment === "wsl" ? `${state.platform.os.toUpperCase()} · WSL · ${state.platform.pathStyle.toUpperCase()}` : `${state.platform.os.toUpperCase()} · ${state.platform.pathStyle.toUpperCase()}`,
    actionAvailability: (state) => (action: OperatorAction): Availability => capabilityFor(state.capabilities, action),
    actionAvailable: (state) => (action: OperatorAction): boolean => capabilityFor(state.capabilities, action).available,
    actionReason: (state) => (action: OperatorAction): string => capabilityFor(state.capabilities, action).reason || "此操作在当前运行环境中不可用。",
    canExecute: (state) => (action: OperatorAction): boolean => {
      if (!capabilityFor(state.capabilities, action).available) return false;
      if (!state.servicesAdvertised || !GMAT_BRIDGE_ACTIONS.has(action)) return true;
      return isGmatBridgeReady(state.services.gmatBridge);
    },
    gmatBridgeReady: (state) => !state.servicesAdvertised || isGmatBridgeReady(state.services.gmatBridge),
  },
  actions: {
    setProcesses(source: ProcessSnapshot[] | Record<string, ProcessSnapshot> | undefined) {
      this.processes = normalizeProcesses(source);
    },
    applyEnvironment(data: { platform?: OperatorPlatform; capabilities?: OperatorCapabilities; services?: Partial<OperatorServices> }) {
      if (data.platform) {
        this.platform = { ...DEFAULT_OPERATOR_PLATFORM, ...data.platform };
        this.platformAdvertised = true;
      }
      if (data.capabilities) {
        this.capabilities = {
          filePicker: { ...DEFAULT_OPERATOR_CAPABILITIES.filePicker, ...data.capabilities.filePicker },
          openExternal: { ...DEFAULT_OPERATOR_CAPABILITIES.openExternal, ...data.capabilities.openExternal },
          actions: { ...(data.capabilities.actions || {}) },
        };
        this.capabilitiesAdvertised = true;
      }
      if (data.services) {
        this.applyServices(data.services);
        this.servicesAdvertised = true;
      }
    },
    applyServices(source: Partial<OperatorServices>) {
      if (source.gmatBridge && !isStaleServiceStatus(this.services.gmatBridge, source.gmatBridge)) {
        // HTTP action/config responses and WebSocket service events can finish
        // out of order. checkedAt is assigned by the Operator probe, so never
        // let an older response roll back a newer observed bridge state.
        this.services.gmatBridge = { ...UNKNOWN_OPERATOR_SERVICES.gmatBridge, ...source.gmatBridge };
        this.servicesAdvertised = true;
      }
    },
    applyGmatBridgeStatus(status: GmatBridgeStatus) {
      this.applyServices({ gmatBridge: status });
    },
    async refreshGmatService(options: { silent?: boolean } = {}) {
      if (this.serviceRefreshing) return null;
      this.serviceRefreshing = true;
      try {
        const data = await getGmatBridgeService();
        this.applyEnvironment(data);
        return data;
      } catch (error) {
        if (!options.silent) this.error = error instanceof Error ? error.message : String(error);
        return null;
      } finally {
        this.serviceRefreshing = false;
      }
    },
    async saveConfig() {
      const config = useOperatorConfigStore();
      const data = await config.save();
      if (!data) return false;
      this.applyEnvironment(data);
      this.setProcesses(data.processes);
      this.eventSeq = Math.max(this.eventSeq, data.eventSeq || 0);
      return true;
    },
    async bootstrap() {
      this.loading = true;
      this.error = "";
      try {
        const data = await getBootstrap();
        this.applyEnvironment(data);
        const config = useOperatorConfigStore();
        // Reconnect/gap recovery must never erase an in-progress form. Keep
        // the original revision as well, so a later save still receives the
        // server's normal revision-conflict protection instead of overwriting
        // another window's changes.
        if (config.hydrated && config.dirty) {
          if (data.revision !== config.revision) {
            config.error = "服务端配置已在其他窗口变化；当前未保存草稿已保留，请复制或重新载入后再提交。";
          }
        } else {
          config.hydrate(data);
        }
        this.setProcesses(data.processes);
        this.eventSeq = data.eventSeq || 0;
      } catch (error) {
        this.error = error instanceof Error ? error.message : String(error);
      } finally {
        this.loading = false;
      }
    },
    async execute(action: OperatorAction, options: { runId?: string; params?: Record<string, unknown> } = {}): Promise<ActionResponse | null> {
      const safetyActions = new Set<OperatorAction>([
        "process.stopDashboard", "process.stopStreamer", "process.stopJolt", "process.stopJoltStreamer", "process.stopJoltBuild", "ephemeris.stop", "gmat.stop",
        "system.stopAll", "system.shutdown",
      ]);
      const isSafetyAction = safetyActions.has(action);
      if ((isSafetyAction && this.safetyActing) || (!isSafetyAction && (this.acting || this.safetyActing))) return null;
      const availability = capabilityFor(this.capabilities, action);
      if (!availability.available) {
        this.error = availability.reason || "此操作在当前运行环境中不可用。";
        return null;
      }
      if (this.servicesAdvertised && GMAT_BRIDGE_ACTIONS.has(action) && !isGmatBridgeReady(this.services.gmatBridge)) {
        this.error = this.services.gmatBridge.message || "Windows GMAT bridge 当前离线，请先重新检测。";
        return null;
      }
      const config = useOperatorConfigStore();
      const safeAgainstInvalidDraft = new Set<OperatorAction>([
        "process.stopDashboard", "process.stopStreamer", "process.stopJolt", "process.stopJoltStreamer", "process.stopJoltBuild", "ephemeris.stop", "gmat.stop",
        "system.stopAll", "system.shutdown", "system.openDashboard", "gmat.validate", "gmat.openFolder", "gmat.openBatchOutput",
      ]);
      if (config.dirty && !safeAgainstInvalidDraft.has(action)) {
        const saved = await this.saveConfig();
        if (!saved) return null;
      }
      if (isSafetyAction) this.safetyActing = action;
      else this.acting = action;
      this.error = "";
      this.message = "";
      try {
        const stopSlots: Partial<Record<OperatorAction, string>> = {
          "process.stopDashboard": "dashboard", "process.stopStreamer": "streamer", "process.stopJolt": "jolt",
          "process.stopJoltStreamer": "jolt_streamer",
          "process.stopJoltBuild": "jolt_build",
          "ephemeris.stop": "ephemeris", "gmat.stop": "gmat",
        };
        const runId = options.runId || (stopSlots[action] ? this.process(stopSlots[action]!)?.runId : undefined);
        if (stopSlots[action] && !runId) {
          this.error = `${stopSlots[action]} 没有可停止的 active run`;
          return null;
        }
        const response = await sendAction({ action, configRevision: config.revision, previewHash: config.preview.previewHash, runId, params: options.params });
        if (response.processes) this.setProcesses(response.processes);
        if (response.services) this.applyServices(response.services);
        if (response.dashboardUrl) config.dashboardUrl = response.dashboardUrl;
        if (response.config && typeof response.revision === "number") config.applyServerUpdate({ revision: response.revision, config: response.config, previews: response.previews, dashboardUrl: response.dashboardUrl });
        this.message = response.message || `${action} 已提交`;
        return response;
      } catch (error) {
        if (error instanceof OperatorApiError) {
          const payload = (error.payload || {}) as {
            code?: string;
            message?: string;
            suggestedPort?: number;
            path?: string;
            service?: { key?: string; status?: GmatBridgeStatus };
          };
          if (payload.service?.key === "gmatBridge" && payload.service.status) this.applyGmatBridgeStatus(payload.service.status);
          else if (payload.code && GMAT_BRIDGE_ERROR_CODES.has(payload.code)) {
            this.applyGmatBridgeStatus({ state: "offline", ready: false, code: payload.code, message: payload.message || error.message });
          }
          if (error.status === 409 && (payload.code === "revision_conflict" || payload.code === "preview_conflict")) {
            this.error = "配置或命令预览已变化，请重新载入后重试。";
          } else if (error.status === 409 && payload.code === "port_in_use" && payload.suggestedPort) {
            const field = payload.path ? `（${payload.path}）` : "";
            this.error = `端口已被占用${field}；建议改为 ${payload.suggestedPort}，保存后重试。`;
          } else if (error.status === 409 && (payload.code === "restart_required" || payload.code === "resource_conflict" || payload.code === "process_stopping")) {
            this.error = "对应组件已有不同命令运行或正在停止；请先停止并等待状态结束，再重新启动。";
          } else if (error.status === 409 && (payload.code === "run_conflict" || payload.code === "run_id_required")) {
            this.error = "目标 run 已变化或结束；请按当前进程状态重新操作。";
          } else {
            this.error = payload.message || error.message;
          }
        } else this.error = error instanceof Error ? error.message : String(error);
        return null;
      } finally {
        if (isSafetyAction) this.safetyActing = "";
        else this.acting = "";
      }
    },
    async openDashboard() {
      // Native Windows launchers can open the default browser themselves. A
      // WSL-hosted Operator cannot reliably do that, so reserve a browser tab
      // during the click gesture and navigate it after the action returns the
      // authoritative URL.
      const openInClient = this.capabilitiesAdvertised && !this.capabilities.openExternal.available;
      const popup = openInClient ? window.open("about:blank", "_blank") : null;
      if (popup) popup.opener = null;
      const response = await this.execute("system.openDashboard");
      if (!openInClient) return response;
      const config = useOperatorConfigStore();
      const dashboardUrl = response?.dashboardUrl || config.dashboardUrl;
      if (!response || !dashboardUrl) {
        popup?.close();
        if (response && !dashboardUrl) this.error = "服务端未返回 Dashboard URL。";
        return response;
      }
      if (!popup) {
        this.error = "浏览器阻止了新窗口；请允许此站点弹出窗口后重试。";
        return response;
      }
      popup.location.replace(new URL(dashboardUrl, window.location.href).href);
      return response;
    },
    applyEvent(event: EventEnvelope) {
      this.eventSeq = Math.max(this.eventSeq, event.seq);
      const payload = event.payload as Record<string, unknown> | null;
      if (!payload) return;
      if (event.type === "processes" || event.type === "snapshot") {
        const source = (payload.processes || payload) as ProcessSnapshot[] | Record<string, ProcessSnapshot>;
        this.setProcesses(source);
      } else if (event.type === "process") {
        const item = normalizeProcess((payload.process || payload) as unknown as ProcessSnapshot);
        const index = this.processes.findIndex((process) => process.key === item.key);
        if (index >= 0) this.processes[index] = item;
        else this.processes.push(item);
      } else if (event.type === "message") {
        this.message = String(payload.message || "");
      } else if (event.type === "service" && payload.key === "gmatBridge" && payload.status) {
        this.applyGmatBridgeStatus(payload.status as GmatBridgeStatus);
      }
    },
  },
});
