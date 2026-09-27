<template>
  <article v-liquid-glass class="op-process" :data-state="snapshot?.state || 'stopped'">
    <div class="op-process__icon">{{ short }}</div>
    <div class="op-process__text">
      <strong>{{ label }}</strong>
      <span>{{ stateLabel }}</span>
      <small v-if="snapshot?.message" :title="snapshot.message">{{ snapshot.message }}</small>
    </div>
    <div class="op-process__meta">
      <span v-if="snapshot?.pid">PID {{ snapshot.pid }}</span>
      <span v-if="snapshot?.exitCode !== undefined && snapshot?.exitCode !== null">exit {{ snapshot.exitCode }}</span>
    </div>
  </article>
</template>

<script setup lang="ts">
import { computed } from "vue";
import { useOperatorRuntimeStore } from "../stores/runtime";
import { vLiquidGlass } from "../../domain/liquidGlass";
const props = defineProps<{ processKey: string; label: string; short: string }>();
const runtime = useOperatorRuntimeStore();
const snapshot = computed(() => runtime.process(props.processKey));
const labels: Record<string, string> = { stopped: "已停止", starting: "启动中", ready: "已就绪", running: "运行中", stopping: "停止中", succeeded: "已完成", failed: "失败" };
const stateLabel = computed(() => labels[snapshot.value?.state || "stopped"] || snapshot.value?.state || "已停止");
</script>
