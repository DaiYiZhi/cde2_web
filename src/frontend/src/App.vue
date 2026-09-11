<template>
  <div class="dashboard-shell" :class="{ 'viewer-shell': workspace.isViewerWindow }">
    <DashboardToolbar v-if="!workspace.isViewerWindow" />

    <main ref="mainElement" class="dashboard-main">
      <OrbitPanel
        v-if="workspace.isViewerWindow"
        class="viewer-only-panel"
        :overlay-active="overlayActive"
        @reset-layout="resetPanelLayout"
      />

      <section v-else-if="desktop" ref="gridElement" class="grid-stack dashboard-grid" aria-label="Dashboard panels">
        <div
          v-for="panel in panels"
          :key="panel.id"
          class="grid-stack-item"
          :gs-id="panel.id"
          :gs-x="layoutFor(panel.id).x"
          :gs-y="layoutFor(panel.id).y"
          :gs-w="layoutFor(panel.id).w"
          :gs-h="layoutFor(panel.id).h"
          :gs-min-w="panel.minW"
          :gs-min-h="panel.minH"
        >
          <div class="grid-stack-item-content">
            <component
              :is="componentFor(panel.component)"
              :overlay-active="overlayActive"
              @reset-layout="resetPanelLayout"
              @overlay-change="setOverlayActive"
            />
          </div>
        </div>
      </section>

      <section v-else class="tablet-workspace">
        <OrbitPanel :overlay-active="overlayActive || drawerOpen" @reset-layout="resetPanelLayout" />
        <nav class="tablet-tools" aria-label="Dashboard tools">
          <button v-for="group in tabletGroups" :key="group.id" type="button" @click="openDrawer(group.id)">{{ group.label }}</button>
        </nav>
        <dialog ref="drawer" class="tablet-drawer" @close="handleDrawerClosed" @cancel="handleDrawerClosed">
          <div class="drawer-card">
            <div class="drawer-header">
              <strong>{{ activeGroupLabel }}</strong>
              <button type="button" @click="closeDrawer">Close</button>
            </div>
            <nav class="drawer-tabs" aria-label="Tool categories">
              <button v-for="group in tabletGroups" :key="group.id" type="button" :class="{ active: activeGroup === group.id }" @click="activeGroup = group.id">{{ group.label }}</button>
            </nav>
            <div class="drawer-panels">
              <component
                :is="componentFor(panel.component)"
                v-for="panel in tabletPanels"
                :key="panel.id"
                :overlay-active="true"
                @reset-layout="resetPanelLayout"
                @overlay-change="setOverlayActive"
              />
            </div>
          </div>
        </dialog>
      </section>
    </main>
  </div>
</template>

<script setup lang="ts">
import { computed, markRaw, nextTick, onBeforeUnmount, onMounted, ref, watch, type Component } from "vue";
import { GridStack, type GridStackNode } from "gridstack";
import "gridstack/dist/gridstack.min.css";
import { PANEL_MANIFEST } from "./domain/dashboard";
import { useEventsStore } from "./stores/events";
import { useRuntimeStore } from "./stores/runtime";
import { useStreamStore } from "./stores/stream";
import { useManeuverInteractionStore } from "./stores/maneuverInteraction";
import { useWorkspaceStore } from "./stores/workspace";
import type { PanelDefinition, PanelLayoutNode, TabletPanelGroup } from "./types/dashboard";
import BodyTablePanel from "./components/BodyTablePanel.vue";
import DashboardToolbar from "./components/DashboardToolbar.vue";
import EnergyPanel from "./components/EnergyPanel.vue";
import EventsPanel from "./components/EventsPanel.vue";
import ManeuverPanel from "./components/ManeuverPanel.vue";
import OrbitPanel from "./components/OrbitPanel.vue";
import ObjectListPanel from "./components/ObjectListPanel.vue";
import SpawnPanel from "./components/SpawnPanel.vue";
import TrajectoryPanel from "./components/TrajectoryPanel.vue";

const stream = useStreamStore();
const maneuverInteraction = useManeuverInteractionStore();
const workspace = useWorkspaceStore();
const runtime = useRuntimeStore();
const events = useEventsStore();
const panels = PANEL_MANIFEST;
const componentMap: Record<string, Component> = {
  BodyTablePanel,
  EnergyPanel,
  EventsPanel,
  ManeuverPanel,
  OrbitPanel,
  ObjectListPanel,
  SpawnPanel,
  TrajectoryPanel,
};
const tabletGroups: Array<{ id: TabletPanelGroup; label: string }> = [
  { id: "data", label: "Data" },
  { id: "trajectory", label: "Trajectory" },
  { id: "control", label: "Control" },
  { id: "events", label: "Events" },
];

const gridElement = ref<HTMLElement | null>(null);
const mainElement = ref<HTMLElement | null>(null);
const drawer = ref<HTMLDialogElement | null>(null);
const desktop = ref(window.matchMedia("(min-width: 1024px)").matches);
const drawerOpen = ref(false);
const overlayActive = ref(false);
const activeGroup = ref<TabletPanelGroup>("data");
let mediaQuery: MediaQueryList | null = null;
let grid: GridStack | null = null;
let layoutSaveTimer: number | null = null;
let workspaceResize: ResizeObserver | null = null;

function gridCellHeight(): number {
  return Math.max(36, Math.floor(((mainElement.value?.clientHeight || 760) - 12) / 18));
}

workspace.restore();

const tabletPanels = computed(() => panels.filter((panel) => panel.group === activeGroup.value));
const activeGroupLabel = computed(() => tabletGroups.find((group) => group.id === activeGroup.value)?.label || "Tools");

function componentFor(name: string): Component {
  return componentMap[name] || EventsPanel;
}

function layoutFor(id: string): PanelLayoutNode {
  return workspace.panelLayout.find((node) => node.id === id) || panels.find((panel) => panel.id === id)!.layout;
}

function normalizeSavedNodes(nodes: GridStackNode[]): PanelLayoutNode[] {
  return nodes
    .filter((node) => typeof node.id === "string")
    .map((node) => ({
      id: String(node.id),
      x: Number(node.x) || 0,
      y: Number(node.y) || 0,
      w: Number(node.w) || 1,
      h: Number(node.h) || 1,
    }));
}

function savePanelLayout(): void {
  if (!grid || !desktop.value) return;
  const saved = grid.save(false, false);
  if (Array.isArray(saved)) workspace.setPanelLayout(normalizeSavedNodes(saved));
}

function scheduleLayoutSave(): void {
  if (layoutSaveTimer != null) window.clearTimeout(layoutSaveTimer);
  layoutSaveTimer = window.setTimeout(() => {
    layoutSaveTimer = null;
    savePanelLayout();
  }, 160);
}

function destroyGrid(save = true): void {
  if (!grid) return;
  if (save) savePanelLayout();
  grid.destroy(false);
  grid = null;
}

async function initializeGrid(): Promise<void> {
  if (!desktop.value || workspace.isViewerWindow || grid) return;
  await nextTick();
  if (!gridElement.value) return;
  grid = markRaw(GridStack.init({
    column: 12,
    cellHeight: gridCellHeight(),
    margin: 5,
    float: true,
    animate: !window.matchMedia("(prefers-reduced-motion: reduce)").matches,
    handle: ".panel-header",
    columnOpts: { breakpointForWindow: true, breakpoints: [{ w: 1024, c: 12 }, { w: 768, c: 1 }] },
  }, gridElement.value));
  grid.load(workspace.panelLayout, false);
  grid.on("change", scheduleLayoutSave);
}

function resetPanelLayout(): void {
  workspace.resetPanelLayout();
  if (grid) grid.load(workspace.panelLayout, false);
}

function handleViewportChange(event: MediaQueryListEvent): void {
  if (!event.matches) destroyGrid(true);
  else {
    if (drawer.value?.open) drawer.value.close();
    drawerOpen.value = false;
    overlayActive.value = false;
  }
  desktop.value = event.matches;
  if (event.matches) void initializeGrid();
}

function openDrawer(group: TabletPanelGroup): void {
  activeGroup.value = group;
  drawerOpen.value = true;
  drawer.value?.showModal();
}

function closeDrawer(): void {
  drawer.value?.close();
}

function handleDrawerClosed(): void {
  drawerOpen.value = false;
}

function setOverlayActive(active: boolean): void {
  overlayActive.value = active;
}

watch(() => stream.tableFrame, (frame) => {
  workspace.applyStreamInfo(frame.streamInfo);
  workspace.pruneCatalogState();
  runtime.applyTimingStatus(frame.runtimeTiming, false);

  if (runtime.seekInput) runtime.refreshSeekPreview();
});

watch(() => stream.viewerFrame, (frame) => runtime.updateSeekPreviewFromFrame(frame));
watch(() => stream.eventSerial, () => {
  const packet = stream.lastEvent;
  if (!packet) return;
  events.append(packet);
  runtime.handleEvent(packet);
});
watch(() => stream.connectionEpoch, () => workspace.sendFutureSettings());
watch(
  () => workspace.workerConfig(null),
  (config) => stream.configure(config),
  { deep: true, immediate: true },
);

onMounted(() => {
  stream.initializeWorker();
  workspace.initializeSync();
  stream.connect();
  mediaQuery = window.matchMedia("(min-width: 1024px)");
  mediaQuery.addEventListener("change", handleViewportChange);
  workspaceResize = new ResizeObserver(() => { grid?.cellHeight(gridCellHeight()); });
  if (mainElement.value) workspaceResize.observe(mainElement.value);
  void initializeGrid();
});

onBeforeUnmount(() => {
  if (layoutSaveTimer != null) window.clearTimeout(layoutSaveTimer);
  mediaQuery?.removeEventListener("change", handleViewportChange);
  workspaceResize?.disconnect();
  destroyGrid(false);
  workspace.dispose();
  maneuverInteraction.dispose();
  stream.dispose();
});
</script>
