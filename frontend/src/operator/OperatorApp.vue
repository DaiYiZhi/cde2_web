<template>
  <div class="op-shell">
    <OperatorHeader />
    <main class="op-main">
      <div v-if="runtime.loading" class="op-loading"><span></span><strong>正在连接本地 Operator…</strong></div>
      <div v-else-if="runtime.error && !config.hydrated" class="op-fatal">
        <p class="op-eyebrow">CONNECTION FAILED</p><h1>无法连接本地 Operator</h1><p>{{ runtime.error }}</p><button type="button" class="op-button op-button--primary" @click="reload">重试</button>
      </div>
      <div v-else class="op-workspace">
        <div class="op-workspace__scroll"><component :is="pageComponent" /></div>
        <CommandPreview :kinds="previewKinds" />
      </div>
    </main>
    <LogDrawer />
  </div>
</template>

<script setup lang="ts">
import { computed, markRaw, onBeforeUnmount, onMounted, watch, type Component } from "vue";
import CommandPreview from "./components/CommandPreview.vue";
import LogDrawer from "./components/LogDrawer.vue";
import OperatorHeader from "./components/OperatorHeader.vue";
import ComponentsPage from "./pages/ComponentsPage.vue";
import EphemerisPage from "./pages/EphemerisPage.vue";
import GmatPage from "./pages/GmatPage.vue";
import JoltPage from "./pages/JoltPage.vue";
import RunPage from "./pages/RunPage.vue";
import { useOperatorConfigStore } from "./stores/config";
import { useOperatorLogsStore } from "./stores/logs";
import { useOperatorRuntimeStore } from "./stores/runtime";
import { useOperatorUiStore } from "./stores/ui";
import { connectEvents, type EventConnection } from "./transport";
import type { OperatorRoute } from "./types";

const config = useOperatorConfigStore(); const runtime = useOperatorRuntimeStore(); const logs = useOperatorLogsStore(); const ui = useOperatorUiStore();
const pages: Record<OperatorRoute, Component> = { run: markRaw(RunPage), jolt: markRaw(JoltPage), ephemeris: markRaw(EphemerisPage), gmat: markRaw(GmatPage), components: markRaw(ComponentsPage) };
const kinds: Record<OperatorRoute, string[]> = { run: ["workflow"], jolt: ["jolt"], ephemeris: ["ephemeris", "kernel"], gmat: ["gmat"], components: ["dashboard", "streamer"] };
const pageComponent = computed(() => pages[ui.route]); const previewKinds = computed(() => kinds[ui.route]);
let events: EventConnection | null = null;
let refreshTask: Promise<void> | null = null;
let refreshQueued = false;
const refresh = (): Promise<void> => {
  if (refreshTask) { refreshQueued = true; return refreshTask; }
  refreshTask = (async () => {
    try {
      do {
        refreshQueued = false;
        await runtime.bootstrap();
        await logs.load();
      } while (refreshQueued);
    } finally {
      refreshTask = null;
    }
  })();
  return refreshTask;
};
const reload = () => refresh();
const onHash = () => ui.syncRoute();

watch(() => config.draft, () => config.changed(), { deep: true });

onMounted(async () => {
  window.addEventListener("hashchange", onHash);
  await refresh();
  events = connectEvents({
    lastSeq: runtime.eventSeq,
    onState: (state) => { runtime.socketState = state; },
    onEvent: (event) => {
      runtime.applyEvent(event); logs.applyEvent(event);
      if (event.type === "config" && !config.dirty) void refresh();
    },
    onGap: () => { void refresh(); },
  });
});

onBeforeUnmount(() => { window.removeEventListener("hashchange", onHash); events?.close(); });
</script>
