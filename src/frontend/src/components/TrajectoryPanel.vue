<template>
  <section class="panel trajectory-panel">
    <div class="panel-header">
      <span>Trajectories</span>
      <span class="muted">{{ stream.tableFrame.totalHistoryPoints }} pts</span>
    </div>
    <div class="panel-scroll trajectory-form">
      <div class="form-section-title">Future</div>
      <template v-if="stream.tableFrame.streamInfo.sim_core_protocol">
        <label class="field"><span>Length (all trails)</span>
          <select v-model="futureMode"><option value="turns">Orbit turns</option><option value="horizon">Fixed duration</option></select>
        </label>
        <label v-if="futureMode === 'turns'" class="field"><span>Turns</span>
          <NumericInput v-model="futureTurns" min="0" max="20" step="any" />
        </label>
      </template>
      <label class="field wide-field"><span>Horizon {{ workspace.timeUnit }}</span><NumericInput v-model="futureHorizonDisplay" min="0" step="any" /></label>
      <label class="field"><span>Samples</span><NumericInput v-model="draft.futureSamples" min="2" max="8192" step="1" /></label>
      <label class="field"><span>Refresh {{ workspace.timeUnit }}</span><NumericInput v-model="futureRefreshDisplay" min="0" step="any" /></label>

      <div class="form-section-title">History</div>
      <label class="field"><span>Trail pts</span><NumericInput v-model="draft.maxTrail" min="1" max="20000" step="1" /></label>
      <label class="field"><span>Trail dt {{ workspace.timeUnit }}</span><NumericInput v-model="trailSampleDisplay" min="0" step="any" /></label>
      <label class="field"><span>Near {{ workspace.timeUnit }}</span><NumericInput v-model="historyNearDisplay" min="0" step="any" /></label>
      <label class="field"><span>Mid {{ workspace.timeUnit }}</span><NumericInput v-model="historyMidDisplay" min="0" step="any" /></label>
      <label class="field"><span>Mid dt {{ workspace.timeUnit }}</span><NumericInput v-model="historyMidIntervalDisplay" min="0" step="any" /></label>
      <label class="field"><span>Far dt {{ workspace.timeUnit }}</span><NumericInput v-model="historyFarIntervalDisplay" min="0" step="any" /></label>
      <label class="field"><span>Table Hz</span><NumericInput v-model="tableRefreshHz" min="0.2" max="60" step="0.1" /></label>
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
import NumericInput from "./NumericInput.vue";
import { useStreamStore } from "../stores/stream";
import { useWorkspaceStore } from "../stores/workspace";
import type { TrajectorySettings } from "../types/dashboard";

const stream = useStreamStore();
const workspace = useWorkspaceStore();
const { trajectoryDraft: draft } = storeToRefs(workspace);
const futureMode = computed({
  get: () => draft.value.futureMode ?? "turns",
  set: (value: "horizon" | "turns") => { draft.value.futureMode = value; },
});
const futureTurns = computed({
  get: () => draft.value.futureTurns ?? 1.25,
  set: (value: number) => { draft.value.futureTurns = clamp(value, 0, 20); },
});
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
  if (selectedIndices.value.length) {
    if (stream.tableFrame.streamInfo.sim_core_protocol) {
      workspace.trajectoryDefault.futureMode = futureMode.value;
      workspace.trajectoryDefault.futureTurns = futureTurns.value;
    }
    workspace.setTrajectoryOverrides(selectedIndices.value, settings);
  }
  else workspace.setTrajectoryDefault(settings);
  workspace.persist();
  workspace.broadcastSettings(true);
  workspace.sendFutureSettings();
}

function loadSelected(): void {
  const idx = selectedIndices.value[0];
  if (idx == null) return;
  Object.assign(draft.value, workspace.trajectoryOverrides[String(idx)] || workspace.trajectoryDefault);
  draft.value.futureMode = workspace.trajectoryDefault.futureMode;
  draft.value.futureTurns = workspace.trajectoryDefault.futureTurns;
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
