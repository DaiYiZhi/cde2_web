<template>
  <header class="op-header" data-testid="operator-header">
    <div class="op-header__primary">
      <a class="op-brand" href="#run" @click.prevent="ui.setRoute('run')">
        <span class="op-brand__mark">C2</span>
        <span><strong>CDE2 Operator</strong><small>LOCAL RUNTIME CONTROL</small></span>
      </a>
      <nav class="op-nav" aria-label="Operator workspace">
        <button v-for="item in routes" :key="item.id" type="button" :class="{ active: ui.route === item.id }" @click="ui.setRoute(item.id)">{{ item.label }}</button>
      </nav>
      <div class="op-header__actions">
        <span class="op-connection" :data-state="runtime.socketState"><i></i>{{ connectionLabel }}</span>
        <button type="button" class="op-button op-button--quiet" :disabled="!config.dirty || config.saving" @click="runtime.saveConfig()">{{ config.saving ? "保存中…" : config.dirty ? "保存草稿" : "配置已保存" }}</button>
        <button type="button" class="op-button op-button--quiet" @click="ui.toggleLogs()">日志 <span v-if="logs.entries.length" class="op-count">{{ logs.entries.length }}</span></button>
        <button type="button" class="op-button op-button--danger" :disabled="Boolean(runtime.safetyActing)" title="停止 Dashboard、Streamer 与 Jolt 等运行组件；保留 Operator 和外部 Windows GMAT bridge" @click="runtime.execute('system.stopAll')">停止运行组件</button>
        <button type="button" class="op-button op-button--quiet" :disabled="Boolean(runtime.safetyActing)" title="停止受管进程并关闭本地 Operator" @click="runtime.execute('system.shutdown')">关闭</button>
      </div>
    </div>
    <div class="op-header__status" aria-label="Runtime status">
      <span v-if="runtime.platformAdvertised" class="op-platform" data-testid="operator-platform">{{ runtime.platformLabel }}</span>
      <span v-for="item in statusItems" :key="item.key" class="op-mini-status" :data-state="runtime.process(item.key)?.state || 'stopped'">
        <i></i><b>{{ item.label }}</b><span>{{ stateLabel(runtime.process(item.key)?.state) }}</span>
      </span>
      <span v-if="runtime.servicesAdvertised" class="op-mini-status" data-testid="gmat-bridge-mini-status" :data-state="runtime.services.gmatBridge.state">
        <i></i><b>GMAT BRIDGE</b><span>{{ bridgeLabel }}</span>
      </span>
      <span v-if="runtime.message" class="op-header__message">{{ runtime.message }}</span>
      <span v-if="runtime.error || config.error" class="op-header__message op-header__message--error">{{ runtime.error || config.error }}</span>
    </div>
  </header>
</template>

<script setup lang="ts">
import { computed } from "vue";
import { useOperatorConfigStore } from "../stores/config";
import { useOperatorLogsStore } from "../stores/logs";
import { useOperatorRuntimeStore } from "../stores/runtime";
import { useOperatorUiStore } from "../stores/ui";
import type { OperatorRoute, ProcessState } from "../types";
const config = useOperatorConfigStore(); const runtime = useOperatorRuntimeStore(); const ui = useOperatorUiStore(); const logs = useOperatorLogsStore();
const routes: Array<{ id: OperatorRoute; label: string }> = [{ id: "run", label: "运行" }, { id: "jolt", label: "Jolt" }, { id: "ephemeris", label: "星历" }, { id: "gmat", label: "GMAT" }, { id: "components", label: "组件" }];
const statusItems = [{ key: "dashboard", label: "DB" }, { key: "streamer", label: "JSONL" }, { key: "jolt", label: "JOLT" }, { key: "jolt_streamer", label: "BIN" }];
const stateLabels: Record<string, string> = { stopped: "停止", starting: "启动中", ready: "就绪", running: "运行", stopping: "停止中", succeeded: "完成", failed: "失败" };
const stateLabel = (state?: ProcessState) => stateLabels[state || "stopped"] || state || "停止";
const connectionLabel = computed(() => ({ connected: "事件在线", connecting: "连接中", disconnected: "事件离线" }[runtime.socketState]));
const bridgeLabel = computed(() => ({ unknown: "未知", checking: "检测中", online: "在线", degraded: "降级", offline: "离线" }[runtime.services.gmatBridge.state]));
</script>
