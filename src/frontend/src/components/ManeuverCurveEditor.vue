<template>
  <div class="maneuver-curve">
    <svg viewBox="0 0 320 72" role="img" :aria-label="direction ? '方向曲线' : '推力曲线'">
      <path d="M 8 6 V 64 H 312" fill="none" stroke="currentColor" opacity=".25" />
      <polyline v-for="(line, axis) in lines" :key="axis" :points="line" fill="none" :stroke="colors[axis]" stroke-width="2" />
    </svg>
    <table><thead><tr><th>段内秒</th><template v-if="direction"><th>X</th><th>Y</th><th>Z</th></template><th v-else>推力 N</th><th></th></tr></thead>
      <tbody><tr v-for="(key, index) in keys" :key="index">
        <td><input v-model.number="key.t_s" type="number" min="0" :max="duration" step="any" :disabled="index === 0 || index === keys.length - 1" :aria-label="'关键帧时间 ' + index" /></td>
        <template v-if="'vector' in key"><td v-for="axis in axes" :key="axis"><input v-model.number="key.vector[axis]" type="number" step="any" :aria-label="'方向关键帧 ' + index + ' ' + axis" /></td></template>
        <td v-else><input v-model.number="key.thrust_n" type="number" min="0" step="any" :aria-label="'推力关键帧 ' + index" /></td>
        <td><button type="button" :disabled="index === 0 || index === keys.length - 1" @click="keys.splice(index, 1)" :aria-label="'删除关键帧 ' + index">×</button></td>
      </tr></tbody>
    </table>
    <button type="button" @click="addKey" :disabled="keys.length >= 256">添加关键帧</button>
  </div>
</template>
<script setup lang="ts">
import { computed } from "vue";
import type { ThrustKey, DirectionKey } from "../types/maneuvers";
const props = defineProps<{ keys: Array<ThrustKey | DirectionKey>; duration: number; direction?: boolean }>();
const axes = [0, 1, 2] as const;
const colors = ["#ffd166", "#7ee787", "#58a6ff"];
const lines = computed(() => {
  const maximum = props.direction ? 1 : Math.max(1, ...props.keys.map((k) => "thrust_n" in k ? k.thrust_n : 0));
  return (props.direction ? axes : [0]).map((axis) => props.keys.map((key) => {
    const value = "vector" in key ? key.vector[axis] ?? 0 : key.thrust_n;
    const x = 8 + 304 * key.t_s / Math.max(props.duration, 1e-9);
    const y = props.direction ? 36 - 28 * value : 64 - 56 * value / maximum;
    return x + "," + y;
  }).join(" "));
});
function addKey(): void {
  let index = 1;
  for (let i = 2; i < props.keys.length; i++) if (props.keys[i]!.t_s - props.keys[i-1]!.t_s > props.keys[index]!.t_s - props.keys[index-1]!.t_s) index = i;
  const previous = props.keys[index-1]!;
  const next = props.keys[index]!;
  const time = (previous.t_s + next.t_s) / 2;
  props.keys.splice(index, 0, "vector" in previous ? { t_s: time, vector: [...previous.vector] } : { t_s: time, thrust_n: previous.thrust_n });
}
</script>
<style scoped>
.maneuver-curve svg { width: 100%; height: 72px; color: var(--muted, #8996a8); }
table { width: 100%; table-layout: fixed; border-collapse: collapse; }
th { font-size: 10px; font-weight: 400; color: var(--muted, #8996a8); }
td { padding: 2px; } td:last-child { width: 24px; }
input { width: 100%; min-width: 0; box-sizing: border-box; font-size: 11px; padding: 4px; }
</style>
