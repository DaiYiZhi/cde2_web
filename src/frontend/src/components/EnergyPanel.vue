<template>
  <section class="panel energy-panel">
    <div class="panel-header"><span>Energy Drift</span><span class="muted">{{ points.length }} samples</span></div>
    <div class="energy-readout">E = {{ latestEnergy }} · source units</div>
    <div class="chart-body"><canvas ref="canvas" aria-label="Stream energy over relative simulation time"></canvas></div>
  </section>
</template>

<script setup lang="ts">
import { computed, markRaw, onBeforeUnmount, ref, watch } from "vue";
import { Chart, LineController, LineElement, LinearScale, PointElement, Tooltip } from "chart.js";
import { scenePalette } from "../appearance";
import { formatNumber } from "../domain/dashboard";
import { useStreamStore } from "../stores/stream";
import type { EnergyPoint } from "../types/dashboard";
import { usePanelVisibility } from "./usePanelVisibility";

Chart.register(LineController, LineElement, LinearScale, PointElement, Tooltip);
const stream = useStreamStore();
const canvas = ref<HTMLCanvasElement | null>(null);
const inView = usePanelVisibility(canvas);
const points = computed<EnergyPoint[]>(previous => {
  if (!inView.value && previous) return previous;
  const history = stream.tableFrame.energyHistory;
  // Worker table frames have fresh array identities even between energy samples.
  if (previous && previous.length === history.length
      && history.every((point, i) => point.t === previous[i]!.t && point.energy === previous[i]!.energy)) return previous;
  return history;
});
const latestEnergy = computed(() => points.value.length ? formatNumber(points.value.at(-1)!.energy, 5) : "--");
let chart: Chart<"line"> | null = null;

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

function createChart(element: HTMLCanvasElement): Chart<"line"> {
  const colors = scenePalette.value.chart;
  return markRaw(new Chart(element, {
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
}
watch([inView, points], ([visible, history]) => {
  if (!visible || !canvas.value) return;
  chart ??= createChart(canvas.value);
  chart.data.datasets[0]!.data = history.map(entry => ({ x: entry.t, y: entry.energy }));
  chart.update("none");
});
watch(scenePalette, applyChartColors);
onBeforeUnmount(() => chart?.destroy());
</script>
