<template>
  <header v-liquid-glass="{ refraction: 0.6 }" class="dashboard-toolbar glass-chrome" data-testid="dashboard-toolbar" data-scene-occluder>
    <div class="toolbar-brand-lane">
      <div class="dashboard-brand"><span class="brand-orbit" aria-hidden="true"></span><h1>CDE2</h1><span class="development-badge">INDEV</span><span class="mission-label">MISSION CONTROL</span></div>
      <span class="workspace-description">Development workspace · 开发工作台</span>
      <AppearanceControls>
        <div class="layout-settings" role="group" aria-label="Panel layout">
          <span class="layout-settings__label">Layout</span>
          <div class="segmented-control" data-testid="layout-mode">
            <button type="button" :class="{ active: workspace.layoutMode === 'tiles' }" @click="workspace.setLayoutMode('tiles')">Tiles</button>
            <button type="button" :class="{ active: workspace.layoutMode === 'windows' }" @click="workspace.setLayoutMode('windows')">Windows</button>
          </div>
          <label class="layout-settings__snap">
            <span>Snap grid</span>
            <select data-testid="snap-size" :value="workspace.snapSize" :disabled="workspace.layoutMode !== 'windows'" @change="changeSnapSize">
              <option v-for="size in SNAP_SIZES" :key="size" :value="size">{{ size ? `${size} px` : "Off" }}</option>
            </select>
          </label>
          <p class="layout-settings__hint">Windows: drag title bars to stack windows freely; edges and corners resize. Positions snap to the grid — hold Alt to place freely. Double-click a title bar to maximize.</p>
        </div>
      </AppearanceControls>
    </div>
    <div class="toolbar-lane status-lane">
      <span class="status-pill" :data-state="stream.status">{{ stream.status }}</span>
      <span class="sim-time-readout" :title="simTimeLabel"><span>{{ relativeTimeLabel }}</span><small>{{ absoluteTimeLabel }}</small></span>
      <span class="telemetry-readout body-info-readout" :title="bodyInfoLabel">{{ bodyInfoLabel }}</span>
      <span class="telemetry-readout timing-readout" :title="runtimeTimingLabel">{{ runtimeTimingLabel }}</span>
      <label class="compact-control">
        <span>Dist</span>
        <select data-testid="distance-unit" :value="workspace.distanceUnit" @change="changeDistanceUnit">
          <option v-for="unit in workspace.distanceUnits" :key="unit" :value="unit">{{ unit }}</option>
        </select>
      </label>
      <label class="compact-control">
        <span>Time</span>
        <select data-testid="time-unit" :value="workspace.timeUnit" @change="changeTimeUnit">
          <option v-for="unit in workspace.timeUnits" :key="unit" :value="unit">{{ unit }}</option>
        </select>
      </label>
      <span class="telemetry-readout muted">raw {{ workspace.sceneDistanceUnit }}</span>
    </div>

    <div class="toolbar-lane command-lane">
      <div class="command-group">
        <label class="compact-control number-control">
          <span>Speed</span>
          <NumericInput
            v-model="runtime.timingDraft.timeScale"
            min="0"
            step="any"
            @focus="runtime.timingEditing.timeScale = true"
            @blur="runtime.timingEditing.timeScale = false"
            @keydown.enter="runtime.sendRuntimeTiming"
          />
        </label>
        <label class="compact-control number-control">
          <span>FPS</span>
          <NumericInput
            v-model="runtime.timingDraft.outputFps"
            min="0.001"
            step="any"
            @focus="runtime.timingEditing.outputFps = true"
            @blur="runtime.timingEditing.outputFps = false"
            @keydown.enter="runtime.sendRuntimeTiming"
          />
        </label>
        <button class="primary" type="button" :class="{ active: runtime.paused }" @click="runtime.togglePaused">{{ runtime.paused ? "Resume" : "Pause" }}</button>
        <button type="button" @click="runtime.sendRuntimeTiming">Apply</button>
      </div>

      <div class="command-group step-group">
        <button v-for="step in steps" :key="step.seconds" type="button" @click="runtime.stepRuntime(step.seconds)">+{{ step.label }}</button>
      </div>

      <div class="command-group seek-group">
        <label class="compact-control seek-control">
          <span>Jump</span>
          <input v-model.trim="runtime.seekInput" type="text" placeholder="1h / t=3600 / UTCG" @input="runtime.refreshSeekPreview" @keydown.enter="runtime.jumpRuntime">
        </label>
        <button type="button" @click="runtime.jumpRuntime">Go</button>
      </div>

      <label class="compact-control search-control">
        <span>Find</span>
        <input v-model.trim="workspace.filterText" type="search" placeholder="Filter bodies">
      </label>
      <span class="seek-feedback" :class="{ error: runtime.seekPreview.error }" :title="seekPreviewLabel" aria-live="polite">{{ seekPreviewLabel || 'Timing controls → runtime' }}</span>
    </div>
  </header>
</template>

<script setup lang="ts">
import { computed } from "vue";
import AppearanceControls from "./AppearanceControls.vue";
import { vLiquidGlass } from "../domain/liquidGlass";
import NumericInput from "./NumericInput.vue";
import { SNAP_SIZES } from "../domain/windowLayout";
import { formatNumber } from "../domain/dashboard";
import { useRuntimeStore } from "../stores/runtime";
import { useStreamStore } from "../stores/stream";
import { useWorkspaceStore } from "../stores/workspace";
import type { DistanceUnit, TimeUnit } from "../types/dashboard";

const stream = useStreamStore();
const workspace = useWorkspaceStore();
const runtime = useRuntimeStore();
const steps = [
  { label: "1s", seconds: 1 },
  { label: "1m", seconds: 60 },
  { label: "1h", seconds: 3_600 },
  { label: "1d", seconds: 86_400 },
];

const simTimeLabel = computed(() => {
  const raw = stream.tableFrame.simTime;
  if (!Number.isFinite(raw)) return "t = --";
  const relative = `t = ${formatNumber(workspace.rawTimeToDisplay(raw), 4)} ${workspace.timeUnit}`;
  const absolute = workspace.utcGregorianAt(raw);
  return absolute ? `${absolute} UTCG | ${relative}` : relative;
});
const relativeTimeLabel = computed(() => {
  const raw = stream.tableFrame.simTime;
  return Number.isFinite(raw) ? `t = ${formatNumber(workspace.rawTimeToDisplay(raw), 4)} ${workspace.timeUnit}` : "t = --";
});
const absoluteTimeLabel = computed(() => {
  const absolute = workspace.utcGregorianAt(stream.tableFrame.simTime);
  return absolute ? `${absolute} UTCG` : "Relative time · no absolute epoch";
});

const bodyInfoLabel = computed(() => {
  const info = stream.tableFrame.streamInfo;
  if (info.sim_core_protocol) return `${info.displayed_entities} displayed · ${info.total_sim_entities} spacecraft`;
  return `${stream.catalog.length} bodies | G=${formatNumber(stream.tableFrame.G, 4)} | ${workspace.distanceUnit}/${workspace.timeUnit}`;
});
const runtimeTimingLabel = computed(() => {
  const timing = stream.tableFrame.runtimeTiming;
  return `${timing.paused ? "paused" : "run"} ${formatNumber(timing.time_scale, 4)}x @ ${formatNumber(timing.output_fps, 3)} fps`;
});
const seekPreviewLabel = computed(() => {
  const preview = runtime.seekPreview;
  if (preview.error) return `Preview: ${preview.error}`;
  if (preview.targetTime == null) return "";
  const target = `${formatNumber(workspace.rawTimeToDisplay(preview.targetTime), 4)} ${workspace.timeUnit}`;
  if (preview.pending || preview.count == null) return `Preview ${target}`;
  return preview.count > 0 ? `Preview ${target} · ${preview.count} bodies` : `Preview unavailable at ${target}`;
});

function changeDistanceUnit(event: Event): void {
  workspace.setDistanceUnit((event.target as HTMLSelectElement).value as DistanceUnit);
}

function changeTimeUnit(event: Event): void {
  workspace.setTimeUnit((event.target as HTMLSelectElement).value as TimeUnit);
}

function changeSnapSize(event: Event): void {
  workspace.setSnapSize(Number((event.target as HTMLSelectElement).value));
}
</script>
