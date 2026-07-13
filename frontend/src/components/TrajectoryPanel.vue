<template>
  <section class="panel trajectory-panel">
    <div class="panel-header">
      <span>Trajectories</span>
      <span class="muted">{{ stream.tableFrame.totalHistoryPoints }} pts</span>
    </div>
    <div class="panel-scroll trajectory-form">
      <div class="form-section-title">Future</div>
      <label class="field wide-field"><span>Horizon {{ workspace.timeUnit }}</span><input v-model.number="futureHorizonDisplay" type="number" min="0" step="any"></label>
      <label class="field"><span>Samples</span><input v-model.number="draft.futureSamples" type="number" min="2" max="8192" step="1"></label>
      <label class="field"><span>Refresh {{ workspace.timeUnit }}</span><input v-model.number="futureRefreshDisplay" type="number" min="0" step="any"></label>

      <div class="form-section-title">History</div>
      <label class="field"><span>Trail pts</span><input v-model.number="draft.maxTrail" type="number" min="1" max="20000" step="1"></label>
      <label class="field"><span>Trail dt {{ workspace.timeUnit }}</span><input v-model.number="trailSampleDisplay" type="number" min="0" step="any"></label>
      <label class="field"><span>Near {{ workspace.timeUnit }}</span><input v-model.number="historyNearDisplay" type="number" min="0" step="any"></label>
      <label class="field"><span>Mid {{ workspace.timeUnit }}</span><input v-model.number="historyMidDisplay" type="number" min="0" step="any"></label>
      <label class="field"><span>Mid dt {{ workspace.timeUnit }}</span><input v-model.number="historyMidIntervalDisplay" type="number" min="0" step="any"></label>
      <label class="field"><span>Far dt {{ workspace.timeUnit }}</span><input v-model.number="historyFarIntervalDisplay" type="number" min="0" step="any"></label>
      <label class="field"><span>Table Hz</span><input v-model.number="tableRefreshHz" type="number" min="0.2" max="60" step="0.1"></label>
      <label class="toggle-field"><input v-model="draft.historyCompactEnabled" type="checkbox"><span>Auto compact</span></label>

      <div class="panel-actions trajectory-actions">
        <button type="button" @click="selectAll">All</button>
        <button type="button" @click="clearSelection">Clear</button>
        <button type="button" :disabled="selectedIndices.length !== 1" @click="loadSelected">Load</button>
        <button type="button" :disabled="!selectedIndices.length" @click="resetSelected">Reset</button>
        <button class="primary" type="button" @click="apply">Apply {{ selectedIndices.length ? `(${selectedIndices.length})` : "Default" }}</button>
      </div>
      <div class="panel-actions">
        <button type="button" @click="stream.compactHistory">Compact</button>
        <button type="button" @click="workspace.broadcastClearHistory">Clear history</button>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { storeToRefs } from "pinia";
import { computed } from "vue";
import { FUTURE_SAMPLES_MAX, clamp } from "../domain/dashboard";
import { useStreamStore } from "../stores/stream";
import { useWorkspaceStore } from "../stores/workspace";
import type { TrajectorySettings } from "../types/dashboard";

const stream = useStreamStore();
const workspace = useWorkspaceStore();
const { trajectoryDraft: draft } = storeToRefs(workspace);
const tableRefreshHz = computed({
  get: () => workspace.tableRefreshHz,
  set: (value: number) => { workspace.tableRefreshHz = clamp(Number(value) || 4, 0.2, 60); },
});
const futureRefreshDisplay = computed({
  get: () => workspace.rawTimeToDisplay(workspace.futureRefresh),
  set: (value: number) => { workspace.futureRefresh = Math.max(0, workspace.displayTimeToRaw(value)); },
});
const futureHorizonDisplay = timeAdapter("futureHorizon");
const trailSampleDisplay = timeAdapter("trailSampleInterval");
const historyNearDisplay = timeAdapter("historyNearAge");
const historyMidDisplay = timeAdapter("historyMidAge");
const historyMidIntervalDisplay = timeAdapter("historyMidInterval");
const historyFarIntervalDisplay = timeAdapter("historyFarInterval");
const selectedIndices = computed(() => Object.entries(workspace.trajectorySelection).filter(([, selected]) => selected).map(([idx]) => Number(idx)));

function timeAdapter(key: keyof Pick<TrajectorySettings, "futureHorizon" | "trailSampleInterval" | "historyNearAge" | "historyMidAge" | "historyMidInterval" | "historyFarInterval">) {
  return computed({
    get: () => workspace.rawTimeToDisplay(draft.value[key]),
    set: (value: number) => { draft.value[key] = Math.max(0, workspace.displayTimeToRaw(value)); },
  });
}

function normalizedDraft(): TrajectorySettings {
  return {
    ...draft.value,
    maxTrail: clamp(Math.round(Number(draft.value.maxTrail) || 300), 1, 20_000),
    futureSamples: clamp(Math.round(Number(draft.value.futureSamples) || 720), 2, FUTURE_SAMPLES_MAX),
  };
}

function apply(): void {
  const settings = normalizedDraft();
  if (selectedIndices.value.length) workspace.setTrajectoryOverrides(selectedIndices.value, settings);
  else workspace.setTrajectoryDefault(settings);
  workspace.persist();
  workspace.broadcastSettings(true);
  workspace.sendFutureSettings();
}

function loadSelected(): void {
  const idx = selectedIndices.value[0];
  if (idx == null) return;
  Object.assign(draft.value, workspace.trajectoryOverrides[String(idx)] || workspace.trajectoryDefault);
}

function resetSelected(): void {
  workspace.resetTrajectoryOverrides(selectedIndices.value);
}

function selectAll(): void {
  for (const body of stream.catalog) workspace.toggleTrajectory(body.idx, true);
}

function clearSelection(): void {
  workspace.trajectorySelection = {};
}

</script>
