<template>
  <section v-if="ui.logsOpen" v-liquid-glass class="op-log-drawer" data-testid="operator-log-drawer" aria-label="Operator logs">
    <header class="op-log-drawer__header">
      <div><p class="op-eyebrow">PROCESS OUTPUT</p><h2>运行日志</h2></div>
      <div class="op-log-controls">
        <select v-model="logs.processFilter" aria-label="日志进程筛选"><option value="all">全部进程</option><option v-for="name in logs.processes" :key="name" :value="name">{{ name }}</option></select>
        <input v-model="logs.query" type="search" aria-label="搜索日志" placeholder="搜索日志…">
        <button type="button" class="op-button op-button--quiet" @click="logs.clear()">清空视图</button>
        <button type="button" class="op-icon-button" aria-label="关闭日志" @click="ui.toggleLogs(false)">×</button>
      </div>
    </header>
    <div ref="scroller" class="op-log-scroll">
      <p v-if="!logs.filtered.length" class="op-empty">{{ logs.loading ? "正在加载日志…" : "没有匹配的日志" }}</p>
      <div v-for="entry in logs.filtered" :key="entry.seq" class="op-log-line" :data-level="entry.level || 'info'">
        <time>{{ formatTime(entry.timestamp) }}</time><span class="op-log-line__process">{{ entry.process || "operator" }}</span><code>{{ entry.message }}</code>
      </div>
    </div>
    <footer v-if="logs.dropped" class="op-log-drawer__footer">后端已丢弃 {{ logs.dropped }} 条过量日志；当前显示最近 {{ logs.entries.length }} 条。</footer>
  </section>
</template>

<script setup lang="ts">
import { nextTick, ref, watch } from "vue";
import { useOperatorLogsStore } from "../stores/logs";
import { useOperatorUiStore } from "../stores/ui";
import { vLiquidGlass } from "../../domain/liquidGlass";
const logs = useOperatorLogsStore(); const ui = useOperatorUiStore(); const scroller = ref<HTMLElement | null>(null);
watch(() => logs.entries.length, async () => { await nextTick(); if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight; });
const formatTime = (value?: string) => { if (!value) return "--:--:--"; const date = new Date(value); return Number.isNaN(date.valueOf()) ? value : date.toLocaleTimeString([], { hour12: false }); };
</script>
