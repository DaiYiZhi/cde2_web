<template>
  <section class="panel spawn-panel" :data-mode="runtime.spawn.mode">
    <div class="panel-header"><span>Create Body</span><span class="muted">streamer command</span></div>
    <div class="panel-scroll compact-form spawn-form">
      <label class="field wide-field"><span>ID</span><input v-model.trim="runtime.spawn.id" type="text"></label>
      <label class="field"><span>Kind</span><select v-model="runtime.spawn.group"><option>probe</option><option>ship</option><option>debris</option></select></label>
      <label class="field"><span>Mode</span><select v-model="runtime.spawn.mode"><option value="orbit">elements</option><option value="state">state</option></select></label>
      <label class="field"><span>Frame</span><select v-model="runtime.spawn.frame"><option value="reference">reference</option><option value="focus">focus</option><option value="primary">primary</option><option value="inertial">inertial</option></select></label>
      <label class="field"><span>Radius {{ workspace.distanceUnit }}</span><NumericInput v-model="radiusDisplay" min="0" step="any" /></label>

      <template v-if="runtime.spawn.mode === 'orbit'">
        <label class="field"><span>a {{ workspace.distanceUnit }}</span><NumericInput v-model="aDisplay" min="0" step="any" /></label>
        <label class="field"><span>e</span><NumericInput v-model="runtime.spawn.e" min="0" max="0.999999" step="any" /></label>
        <label class="field"><span>i deg</span><NumericInput v-model="runtime.spawn.inc" step="any" /></label>
        <label class="field"><span>RAAN deg</span><NumericInput v-model="runtime.spawn.raan" step="any" /></label>
        <label class="field"><span>argp deg</span><NumericInput v-model="runtime.spawn.argp" step="any" /></label>
        <label class="field"><span>phi deg</span><NumericInput v-model="runtime.spawn.phi" step="any" /></label>
        <label class="field"><span>T {{ workspace.timeUnit }}</span><NumericInput v-model="timeDisplay" step="any" /></label>
      </template>

      <template v-else>
        <label v-for="key in positionKeys" :key="key" class="field"><span>{{ key }} {{ workspace.distanceUnit }}</span><NumericInput v-model="positionDisplay[key].value" step="any" /></label>
        <label v-for="key in velocityKeys" :key="key" class="field"><span>{{ key }} {{ workspace.distanceUnit }}/{{ workspace.timeUnit }}</span><NumericInput v-model="velocityDisplay[key].value" step="any" /></label>
      </template>

      <div class="form-section-title">Appearance</div>
      <MapVisualFields v-model="runtime.spawn.visual" :group="runtime.spawn.group" />
      <template v-if="runtime.spawn.visual.icon_size_px == null">
        <label class="field"><span>Geometry</span><select :value="geometry" @change="setGeometry"><option v-for="item in VISUAL_GEOMETRIES" :key="item" :value="item">{{ item }}</option></select></label>
        <label v-for="field in visualFields" :key="field" class="field"><span>{{ field }} {{ workspace.distanceUnit }}</span><NumericInput :model-value="visualDimensionDisplay(field)" min="0" step="any" @update:model-value="setVisualDimension(field, $event)" /></label>
        <label class="field"><span>Orient</span><select v-model="orientationMode"><option v-for="item in VISUAL_ORIENTATION_MODES" :key="item" :value="item">{{ item }}</option></select></label>
        <label class="field"><span>Axis</span><select v-model="forwardAxis"><option v-for="item in VISUAL_FORWARD_AXES" :key="item" :value="item">{{ item }}</option></select></label>
        <template v-if="orientationMode === 'euler'">
          <label v-for="key in eulerKeys" :key="key" class="field"><span>{{ key }} deg</span><NumericInput :model-value="orientationNumber(key)" step="any" @update:model-value="setOrientationNumber(key, $event)" /></label>
        </template>
      </template>
    </div>
    <div class="panel-actions"><button class="primary" type="button" :disabled="!stream.isConnected" @click="runtime.sendAddBody">Create body</button></div>
  </section>
</template>

<script setup lang="ts">
import { computed } from "vue";
import NumericInput from "./NumericInput.vue";
import MapVisualFields from "./MapVisualFields.vue";
import {
  VISUAL_DIMENSION_FIELDS,
  VISUAL_FORWARD_AXES,
  VISUAL_GEOMETRIES,
  VISUAL_ORIENTATION_MODES,
  defaultForwardAxis,
} from "../domain/dashboard";
import { useRuntimeStore } from "../stores/runtime";
import { useStreamStore } from "../stores/stream";
import { useWorkspaceStore } from "../stores/workspace";

type PositionKey = "x" | "y" | "z";
type VelocityKey = "vx" | "vy" | "vz";
type EulerKey = "yaw" | "pitch" | "roll";

const runtime = useRuntimeStore();
const stream = useStreamStore();
const workspace = useWorkspaceStore();
const positionKeys: PositionKey[] = ["x", "y", "z"];
const velocityKeys: VelocityKey[] = ["vx", "vy", "vz"];
const eulerKeys: EulerKey[] = ["yaw", "pitch", "roll"];

const radiusDisplay = distanceAdapter("radius");
const aDisplay = distanceAdapter("a");
const timeDisplay = computed({
  get: () => workspace.rawTimeToDisplay(runtime.spawn.time),
  set: (value: number) => { runtime.spawn.time = workspace.displayTimeToRaw(value); },
});
const positionDisplay = Object.fromEntries(positionKeys.map((key) => [key, distanceAdapter(key)])) as Record<PositionKey, ReturnType<typeof distanceAdapter>>;
const velocityDisplay = Object.fromEntries(velocityKeys.map((key) => [key, velocityAdapter(key)])) as Record<VelocityKey, ReturnType<typeof velocityAdapter>>;
const geometry = computed(() => String(runtime.spawn.visual.geometry || "sphere"));
const visualFields = computed(() => VISUAL_DIMENSION_FIELDS[geometry.value] || ["radius"]);
const orientationMode = computed({
  get: () => String(runtime.spawn.visual.orientation?.mode || "velocity"),
  set: (value: string) => { ensureOrientation().mode = value; },
});
const forwardAxis = computed({
  get: () => String(runtime.spawn.visual.orientation?.forward_axis || defaultForwardAxis(geometry.value)),
  set: (value: string) => { ensureOrientation().forward_axis = value; },
});

function distanceAdapter(key: "radius" | "a" | PositionKey) {
  return computed({
    get: () => workspace.rawDistanceToDisplay(runtime.spawn[key]),
    set: (value: number) => { runtime.spawn[key] = workspace.displayDistanceToRaw(value); },
  });
}

function velocityAdapter(key: VelocityKey) {
  return computed({
    get: () => workspace.rawVelocityToDisplay(runtime.spawn[key]),
    set: (value: number) => { runtime.spawn[key] = workspace.displayVelocityToRaw(value); },
  });
}

function ensureDimensions(): Record<string, number> {
  if (!runtime.spawn.visual.dimensions) runtime.spawn.visual.dimensions = {};
  return runtime.spawn.visual.dimensions;
}

function ensureOrientation() {
  if (!runtime.spawn.visual.orientation) runtime.spawn.visual.orientation = {};
  return runtime.spawn.visual.orientation;
}

function setGeometry(event: Event): void {
  const next = (event.target as HTMLSelectElement).value;
  runtime.spawn.visual.geometry = next;
  ensureOrientation().forward_axis = defaultForwardAxis(next);
}

function visualDimensionDisplay(field: string): number {
  return workspace.rawDistanceToDisplay(ensureDimensions()[field] || 0);
}

function setVisualDimension(field: string, value: number): void {
  ensureDimensions()[field] = Math.max(0, workspace.displayDistanceToRaw(value));
}

function orientationNumber(key: EulerKey): number {
  return Number(ensureOrientation()[key] || 0);
}

function setOrientationNumber(key: EulerKey, value: number): void {
  ensureOrientation()[key] = value;
}
</script>
