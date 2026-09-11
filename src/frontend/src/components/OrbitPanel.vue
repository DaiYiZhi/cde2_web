<template>
  <section class="panel orbit-panel">
    <div class="panel-header orbit-header">
      <span>Orbit View</span>
      <div class="panel-actions inline-actions">
        <button type="button" :aria-pressed="interaction.state.visual" @click="toggleManeuvers">机动编辑</button>
        <button type="button" title="Reset tile layout" @click="emit('reset-layout')">Layout</button>
        <button type="button" title="Fit all bodies" @click="viewer?.fitAll()">All</button>
        <button v-if="!workspace.isViewerWindow" type="button" title="Open viewer window" @click="workspace.openPopout">Popout</button>
        <div class="segmented-control">
          <button v-for="projection in projections" :key="projection" type="button" :class="{ active: workspace.projection === projection }" @click="workspace.setProjection(projection)">{{ projection.toUpperCase() }}</button>
        </div>
      </div>
    </div>
    <ThreeOrbitView
      ref="viewer"
      :viewer-frame="stream.viewerFrame"
      :future-horizon="workspace.trajectoryDefault.futureHorizon"
      :future-samples="workspace.trajectoryDefault.futureSamples"
      :future-available-horizon="stream.tableFrame.futureAvailableHorizon"
      :future-dt="stream.tableFrame.futureDt"
      :colors="GROUP_COLORS"
      :distance-unit="workspace.distanceUnit"
      :time-unit="workspace.timeUnit"
      :raw-distance-to-display="workspace.rawDistanceToDisplay"
      :raw-time-to-display="workspace.rawTimeToDisplay"
      :fmt="formatNumber"
      :camera-state="workspace.cameraState"
      :projection="workspace.projection"
      :overlay-active="overlayActive"
      :controls-enabled="!overlayActive"
      :maneuver-port="interaction.port"
      @maneuver-error="interaction.localError = $event"
      @camera-change="workspace.setCameraState"
    />
    <ManeuverNodeCard v-if="interaction.state.visual" />
  </section>
</template>

<script setup lang="ts">
import { ref } from "vue";
import { GROUP_COLORS, formatNumber } from "../domain/dashboard";
import { useStreamStore } from "../stores/stream";
import { useWorkspaceStore } from "../stores/workspace";
import type { Projection } from "../types/dashboard";
import ThreeOrbitView from "./ThreeOrbitView.vue";
import ManeuverNodeCard from "./ManeuverNodeCard.vue";
import { useManeuverInteractionStore } from "../stores/maneuverInteraction";

withDefaults(defineProps<{ overlayActive?: boolean }>(), { overlayActive: false });
const emit = defineEmits<{ (event: "reset-layout"): void }>();
const stream = useStreamStore();
const workspace = useWorkspaceStore();
const interaction = useManeuverInteractionStore();
function toggleManeuvers(): void { void interaction.port.execute({op:"visual",enabled:!interaction.state.visual}).catch((cause)=>{interaction.localError=String(cause);}); }
const projections: Projection[] = ["xy", "xz", "yz"];
const viewer = ref<{ fitAll: () => void } | null>(null);
</script>
