<template>
  <section class="panel energy-panel">
    <div class="panel-header"><span>Energy Drift</span><span class="muted">{{ points.length }} samples</span></div>
    <div class="energy-readout">E = {{ latestEnergy }} · source units</div>
    <div class="chart-body"><canvas ref="canvas" aria-label="Stream energy over relative simulation time"></canvas></div>
  </section>
</template>

<script setup lang="ts">
import { computed, markRaw, onBeforeUnmount, onMounted, ref, watch } from "vue";
import Chart from "chart.js/auto";
import { scenePalette } from "../appearance";
import { formatNumber } from "../domain/dashboard";
import { useStreamStore } from "../stores/stream";

const stream = useStreamStore();
const canvas = ref<HTMLCanvasElement | null>(null);
const points = computed(() => stream.tableFrame.energyHistory);
const latestEnergy = computed(() => points.value.length ? formatNumber(points.value.at(-1)!.energy, 5) : "--");
let chart: Chart<"line"> | null = null;

function update(): void {
  if (!chart) return;
  chart.data.datasets[0]!.data = points.value.map((entry) => ({ x: entry.t, y: entry.energy }));
  chart.update("none");
}

function applyChartColors(): void {
  if (!chart) return;
  const colors = scenePalette.value.chart;
  const scales = chart.options.scales as Record<string, { grid: { color: string }; ticks: { color: string }; title?: { color: string } }>;
  chart.data.datasets[0]!.borderColor = colors.line;
  for (const scale of Object.values(scales)) {
    scale.grid.color = colors.grid;
    scale.ticks.color = colors.tick;
    if (scale.title) scale.title.color = colors.tick;
  }
  chart.update("none");
}

onMounted(() => {
  if (!canvas.value) return;
  const colors = scenePalette.value.chart;
  chart = markRaw(new Chart(canvas.value, {
    type: "line",
    data: { datasets: [{ data: [], borderColor: colors.line, pointRadius: 0, borderWidth: 1.5 }] },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { type: "linear", grid: { color: colors.grid }, ticks: { color: colors.tick, font: { size: 11 }, maxTicksLimit: 5 }, title: { display: true, text: "t / s", color: colors.tick, font: { size: 11 } } },
        y: { grid: { color: colors.grid }, ticks: { color: colors.tick, font: { size: 11 }, maxTicksLimit: 4 } },
      },
    },
  }));
  update();
});
watch(points, update);
watch(scenePalette, applyChartColors);
onBeforeUnmount(() => chart?.destroy());
</script>
