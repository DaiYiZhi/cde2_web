import { defineStore } from "pinia";
import { getBootstrap, normalizeProcess, normalizeProcesses, OperatorApiError, sendAction } from "../transport";
import type { ActionResponse, EventEnvelope, OperatorAction, ProcessSnapshot } from "../types";
import { useOperatorConfigStore } from "./config";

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
  }),
  getters: {
    process: (state) => (key: string) => state.processes.find((item) => item.key === key),
    canStop: (state) => (key: string) => {
      const process = state.processes.find((item) => item.key === key);
      return Boolean(process?.runId && ["starting", "ready", "running"].includes(process.state));
    },
    anyRunning: (state) => state.processes.some((item) => ["starting", "ready", "running", "stopping"].includes(item.state)),
  },
  actions: {
    setProcesses(source: ProcessSnapshot[] | Record<string, ProcessSnapshot> | undefined) {
      this.processes = normalizeProcesses(source);
    },
    async bootstrap() {
      this.loading = true;
      this.error = "";
      try {
        const data = await getBootstrap();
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
        "process.stopDashboard", "process.stopStreamer", "process.stopJolt", "process.stopJoltBuild", "ephemeris.stop", "gmat.stop",
        "system.stopAll", "system.shutdown",
      ]);
      const isSafetyAction = safetyActions.has(action);
      if ((isSafetyAction && this.safetyActing) || (!isSafetyAction && (this.acting || this.safetyActing))) return null;
      const config = useOperatorConfigStore();
      const safeAgainstInvalidDraft = new Set<OperatorAction>([
        "process.stopDashboard", "process.stopStreamer", "process.stopJolt", "process.stopJoltBuild", "ephemeris.stop", "gmat.stop",
        "system.stopAll", "system.shutdown", "system.openDashboard", "gmat.openFolder", "gmat.openBatchOutput",
      ]);
      if (config.dirty && !safeAgainstInvalidDraft.has(action)) {
        const saved = await config.save();
        if (!saved) return null;
      }
      if (isSafetyAction) this.safetyActing = action;
      else this.acting = action;
      this.error = "";
      this.message = "";
      try {
        const stopSlots: Partial<Record<OperatorAction, string>> = {
          "process.stopDashboard": "dashboard", "process.stopStreamer": "streamer", "process.stopJolt": "jolt",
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
        if (response.dashboardUrl) config.dashboardUrl = response.dashboardUrl;
        if (response.config && typeof response.revision === "number") config.applyServerUpdate({ revision: response.revision, config: response.config, previews: response.previews, dashboardUrl: response.dashboardUrl });
        this.message = response.message || `${action} 已提交`;
        return response;
      } catch (error) {
        if (error instanceof OperatorApiError && error.status === 409) {
          const payload = (error.payload || {}) as {
            code?: string;
            message?: string;
            suggestedPort?: number;
            path?: string;
          };
          if (payload.code === "revision_conflict" || payload.code === "preview_conflict") {
            this.error = "配置或命令预览已变化，请重新载入后重试。";
          } else if (payload.code === "port_in_use" && payload.suggestedPort) {
            const field = payload.path ? `（${payload.path}）` : "";
            this.error = `端口已被占用${field}；建议改为 ${payload.suggestedPort}，保存后重试。`;
          } else if (payload.code === "restart_required" || payload.code === "resource_conflict" || payload.code === "process_stopping") {
            this.error = "对应组件已有不同命令运行或正在停止；请先停止并等待状态结束，再重新启动。";
          } else if (payload.code === "run_conflict" || payload.code === "run_id_required") {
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
      }
    },
  },
});
