<template>
  <section class="orbit-panel scene-layer" data-testid="scene-layer">
    <ThreeOrbitView
      ref="viewer"
      :viewer-frame="stream.viewerFrame"
      :visual-preview="visualPreview"
      :future-horizon="workspace.trajectoryDefault.futureHorizon"
      :future-samples="workspace.trajectoryDefault.futureSamples"
      :future-available-horizon="stream.tableFrame.futureAvailableHorizon"
      :future-dt="stream.tableFrame.futureDt"
      :palette="scenePalette"
      :safe-area="safeArea"
      :frame-inset-top="DOCK_CLEARANCE_PX"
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
      @tessellation-scale="workspace.tessellationUnitsPerPx = $event"
    />
    <div class="scene-viewport" data-testid="scene-viewport" :style="viewportStyle">
      <nav v-liquid-glass="{ chrome: true, elastic: 1, interactive: true }" class="scene-dock glass-chrome" data-scene-occluder aria-label="Orbit view controls">
        <span class="scene-dock__title">Orbit View</span>
        <button type="button" :aria-pressed="interaction.state.visual" @click="toggleManeuvers">机动编辑</button>
        <button v-if="!workspace.isViewerWindow" type="button" title="Reset tile layout" @click="emit('reset-layout')">Layout</button>
        <button type="button" title="Fit all bodies" @click="viewer?.fitAll()">All</button>
        <button v-if="!workspace.isViewerWindow" type="button" title="Open viewer window" @click="workspace.openPopout">Popout</button>
        <div class="segmented-control">
          <button v-for="projection in projections" :key="projection" type="button" :class="{ active: workspace.projection === projection }" @click="workspace.setProjection(projection)">{{ projection.toUpperCase() }}</button>
        </div>
      </nav>
      <ManeuverNodeCard v-if="interaction.state.visual" data-scene-occluder />
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import { vLiquidGlass } from "../domain/liquidGlass";
import { scenePalette } from "../appearance";
import { formatNumber } from "../domain/dashboard";
import type { SceneRect } from "../domain/sceneSafeArea";
import { useStreamStore } from "../stores/stream";
import { useWorkspaceStore } from "../stores/workspace";
import type { Projection } from "../types/dashboard";
import { sameBodyIndex } from "../types/dashboard";
import ThreeOrbitView from "./ThreeOrbitView.vue";
import ManeuverNodeCard from "./ManeuverNodeCard.vue";
import { useManeuverInteractionStore } from "../stores/maneuverInteraction";

// The floating view dock covers the top of the viewport; frame the scene below it.
const DOCK_CLEARANCE_PX = 50;

const props = withDefaults(defineProps<{ overlayActive?: boolean; safeArea?: SceneRect | null; dockArea?: SceneRect | null }>(), { overlayActive: false, safeArea: null, dockArea: null });
const emit = defineEmits<{ (event: "reset-layout"): void }>();
const stream = useStreamStore();
const workspace = useWorkspaceStore();
const visualPreview = computed(() => {
  const edit = workspace.visualPreview;
  if (!edit || (edit.streamId && edit.streamId !== stream.tableFrame.streamInfo.stream_instance_id)) return null;
  const body = stream.catalog.find(meta => sameBodyIndex(meta.idx, edit.idx));
  return body && (body.bodyId || body.id) === edit.bodyId ? edit : null;
});
const interaction = useManeuverInteractionStore();
function toggleManeuvers(): void { void interaction.port.execute({op:"visual",enabled:!interaction.state.visual}).catch((cause)=>{interaction.localError=String(cause);}); }
const projections: Projection[] = ["xy", "xz", "yz"];
const viewer = ref<{ fitAll: () => void } | null>(null);
const viewportStyle = computed(() => {
  const area = props.dockArea ?? props.safeArea;
  if (!area) return {};
  return { left: `${area.x}px`, top: `${area.y}px`, width: `${area.width}px`, height: `${area.height}px` };
});
</script>
