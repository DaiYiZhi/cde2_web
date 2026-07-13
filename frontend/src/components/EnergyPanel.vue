<template>
  <section class="panel energy-panel">
    <div class="panel-header"><span>Energy Drift</span><span class="muted">{{ points.length }} samples</span></div>
    <div class="chart-body"><canvas ref="canvas"></canvas></div>
  </section>
</template>

<script setup lang="ts">
import { computed, markRaw, onBeforeUnmount, onMounted, ref, watch } from "vue";
import Chart from "chart.js/auto";
import { useStreamStore } from "../stores/stream";

const stream = useStreamStore();
const canvas = ref<HTMLCanvasElement | null>(null);
const points = computed(() => stream.tableFrame.energyHistory);
let chart: Chart<"line"> | null = null;

function update(): void {
  if (!chart) return;
  chart.data.datasets[0]!.data = points.value.map((entry) => ({ x: entry.t, y: entry.energy }));
  chart.update("none");
}

onMounted(() => {
  if (!canvas.value) return;
  chart = markRaw(new Chart(canvas.value, {
    type: "line",
    data: { datasets: [{ data: [], borderColor: "#58a6ff", pointRadius: 0, borderWidth: 1 }] },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { type: "linear", grid: { color: "#263241" }, ticks: { color: "#8494a7", font: { size: 10 } } },
        y: { grid: { color: "#263241" }, ticks: { color: "#8494a7", font: { size: 10 } } },
      },
    },
  }));
  update();
});
watch(points, update);
onBeforeUnmount(() => chart?.destroy());
</script>
