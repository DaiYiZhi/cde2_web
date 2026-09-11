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

onMounted(() => {
  if (!canvas.value) return;
  chart = markRaw(new Chart(canvas.value, {
    type: "line",
    data: { datasets: [{ data: [], borderColor: "#326cdb", pointRadius: 0, borderWidth: 1.5 }] },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { type: "linear", grid: { color: "#e7edf4" }, ticks: { color: "#617087", font: { size: 11 }, maxTicksLimit: 5 }, title: { display: true, text: "t / s", color: "#617087", font: { size: 11 } } },
        y: { grid: { color: "#e7edf4" }, ticks: { color: "#617087", font: { size: 11 }, maxTicksLimit: 4 } },
      },
    },
  }));
  update();
});
watch(points, update);
onBeforeUnmount(() => chart?.destroy());
</script>
