<template>
  <section class="panel maneuver-panel">
    <div class="panel-header"><span>Maneuver</span><span class="muted">runtime-owned</span></div>
    <div class="panel-scroll compact-form">
      <label class="field wide-field"><span>Target</span><select v-model="runtime.maneuver.targetIdx"><option :value="null">dynamic body</option><option v-for="body in runtime.maneuverTargets" :key="body.idx" :value="body.idx">{{ body.id }}</option></select></label>
      <label class="field"><span>Central</span><select v-model="runtime.maneuver.centralBody"><option v-for="body in runtime.gmatCentralBodies" :key="body" :value="body">{{ body }}</option></select></label>
      <label class="field"><span>Axes</span><select v-model="runtime.maneuver.axes"><option>VNB</option><option>LVLH</option><option>MJ2000Eq</option></select></label>
      <label class="field"><span>Duration {{ workspace.timeUnit }}</span><NumericInput v-model="durationDisplay" min="0" step="any" /></label>
      <label class="field"><span>Thrust N</span><NumericInput v-model="runtime.maneuver.thrust" min="0" step="any" /></label>
      <label class="field"><span>Isp s</span><NumericInput v-model="runtime.maneuver.isp" min="0" step="any" /></label>
      <label class="field"><span>Dry kg</span><NumericInput v-model="runtime.maneuver.dryMass" min="0" step="any" /></label>
      <label class="field"><span>Fuel kg</span><NumericInput v-model="runtime.maneuver.fuelMass" min="0" step="any" /></label>
      <label class="field"><span>Dir X</span><NumericInput v-model="runtime.maneuver.direction.x" step="any" /></label>
      <label class="field"><span>Dir Y</span><NumericInput v-model="runtime.maneuver.direction.y" step="any" /></label>
      <label class="field"><span>Dir Z</span><NumericInput v-model="runtime.maneuver.direction.z" step="any" /></label>
      <label class="field"><span>Samples</span><NumericInput v-model="runtime.maneuver.samples" min="2" max="4096" step="1" /></label>
    </div>
    <div class="panel-actions">
      <button type="button" @click="runtime.useFocusForManeuver">Use Focus</button>
      <button type="button" :disabled="!runtime.canSendManeuver" @click="runtime.sendManeuver('plan_finite_burn')">Preview</button>
      <button class="primary" type="button" :disabled="!runtime.canCommitManeuver" @click="runtime.sendManeuver('commit_finite_burn')">Commit</button>
    </div>
    <div class="result-strip" :data-state="runtime.maneuverStatus">
      <span>{{ runtime.maneuverStatusText }}</span>
      <template v-if="runtime.maneuverLastResult?.ok !== false && runtime.maneuverLastResult">
        <span v-if="runtime.maneuverLastResult.burn_id">burn {{ runtime.maneuverLastResult.burn_id }}</span>
        <span v-if="runtime.maneuverLastResult.fuel_used_kg != null">fuel {{ formatNumber(runtime.maneuverLastResult.fuel_used_kg, 4) }} kg</span>
        <span>v {{ formatNumber(workspace.rawVelocityToDisplay(runtime.maneuverFinalSpeed), 4) }} {{ workspace.distanceUnit }}/{{ workspace.timeUnit }}</span>
      </template>
    </div>
    <div v-if="runtime.maneuverError" class="inline-error">{{ runtime.maneuverError }}</div>
  </section>
</template>

<script setup lang="ts">
import { computed } from "vue";
import { formatNumber } from "../domain/dashboard";
import NumericInput from "./NumericInput.vue";
import { useRuntimeStore } from "../stores/runtime";
import { useWorkspaceStore } from "../stores/workspace";

const runtime = useRuntimeStore();
const workspace = useWorkspaceStore();
const durationDisplay = computed({
  get: () => workspace.rawTimeToDisplay(runtime.maneuver.durationSeconds),
  set: (value: number) => { runtime.maneuver.durationSeconds = Math.max(0, workspace.displayTimeToRaw(value)); },
});
</script>
