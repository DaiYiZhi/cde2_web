<template>
  <div ref="shellElement" class="dashboard-shell cde-backdrop" :class="{ 'viewer-shell': workspace.isViewerWindow }">
    <DashboardToolbar v-if="!workspace.isViewerWindow" />

    <main v-if="!workspace.isViewerWindow" ref="mainElement" class="dashboard-main" :class="{ 'is-window-mode': windowMode }" @scroll.passive="scheduleSafeAreaMeasure">
      <WindowWorkspace
        v-if="windowMode"
        :panels="panels"
        :component-for="componentFor"
        @overlay-change="setOverlayActive"
        @arranged="scheduleSafeAreaMeasure"
      />
      <section v-else-if="desktop" ref="gridElement" class="grid-stack dashboard-grid" aria-label="Dashboard panels">
        <div
          v-for="panel in panels"
          :key="panel.id"
          class="grid-stack-item"
          data-scene-occluder
          :gs-id="panel.id"
          :gs-x="layoutFor(panel.id).x"
          :gs-y="layoutFor(panel.id).y"
          :gs-w="layoutFor(panel.id).w"
          :gs-h="layoutFor(panel.id).h"
          :gs-min-w="panel.minW"
          :gs-min-h="panel.minH"
        >
          <div v-liquid-glass="{ child: true }" class="grid-stack-item-content">
            <component :is="componentFor(panel.component)" @overlay-change="setOverlayActive" />
          </div>
        </div>
      </section>

      <section v-else class="tablet-workspace">
        <nav v-liquid-glass="{ chrome: true, elastic: 1, interactive: true }" class="tablet-tools glass-chrome" data-scene-occluder aria-label="Dashboard tools">
          <button v-for="group in tabletGroups" :key="group.id" type="button" @click="openDrawer(group.id)">{{ group.label }}</button>
        </nav>
        <dialog ref="drawer" class="tablet-drawer" @close="handleDrawerClosed" @cancel="handleDrawerClosed">
          <div v-liquid-glass class="drawer-card glass-surface">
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
                @overlay-change="setOverlayActive"
              />
            </div>
          </div>
        </dialog>
      </section>
    </main>

    <!-- Rendered once for every layout so breakpoint changes never recreate the WebGL context. -->
    <OrbitPanel :overlay-active="sceneOverlayActive" :safe-area="safeArea" :dock-area="dockArea" @reset-layout="resetPanelLayout" />
  </div>
</template>

<script setup lang="ts">
import { computed, markRaw, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch, type Component } from "vue";
import { GridStack, type GridStackNode } from "gridstack";
import "gridstack/dist/gridstack.min.css";
import { PANEL_MANIFEST } from "./domain/dashboard";
import { largestEmptyRect, sameSceneRect, type SceneRect } from "./domain/sceneSafeArea";
import { MAXIMIZED_TOP } from "./domain/windowLayout";
import { useEventsStore } from "./stores/events";
import { useRuntimeStore } from "./stores/runtime";
import { useStreamStore } from "./stores/stream";
import { useManeuverInteractionStore } from "./stores/maneuverInteraction";
import { useWorkspaceStore } from "./stores/workspace";
import type { PanelLayoutNode, TabletPanelGroup } from "./types/dashboard";
import BodyTablePanel from "./components/BodyTablePanel.vue";
import DashboardToolbar from "./components/DashboardToolbar.vue";
import EnergyPanel from "./components/EnergyPanel.vue";
import EventsPanel from "./components/EventsPanel.vue";
import ManeuverPanel from "./components/ManeuverPanel.vue";
import OrbitPanel from "./components/OrbitPanel.vue";
import ObjectListPanel from "./components/ObjectListPanel.vue";
import SpawnPanel from "./components/SpawnPanel.vue";
import TrajectoryPanel from "./components/TrajectoryPanel.vue";
import WindowWorkspace from "./components/WindowWorkspace.vue";
import { vLiquidGlass } from "./domain/liquidGlass";

const GRID_COLUMNS = 12;
// A panel-free area smaller than this cannot frame the scene usefully; the
// camera then centers on the whole workspace behind the panels instead.
const MIN_SAFE_AREA_PX = 240;
const WINDOW_SAFE_AREA_ROWS = 18;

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

const shellElement = ref<HTMLElement | null>(null);
const gridElement = ref<HTMLElement | null>(null);
const mainElement = ref<HTMLElement | null>(null);
const drawer = ref<HTMLDialogElement | null>(null);
const desktop = ref(window.matchMedia("(min-width: 1024px)").matches);
const drawerOpen = ref(false);
const overlayActive = ref(false);
const activeGroup = ref<TabletPanelGroup>("data");
const safeArea = shallowRef<SceneRect | null>(null);
// Where the view dock and maneuver card float; differs from safeArea only when a window is maximized.
const dockArea = shallowRef<SceneRect | null>(null);
const sceneOverlayActive = computed(() => overlayActive.value || (!desktop.value && drawerOpen.value));
// Floating windows are a desktop arrangement; narrow screens keep the drawer.
const windowMode = computed(() => desktop.value && workspace.layoutMode === "windows");
let mediaQuery: MediaQueryList | null = null;
let grid: GridStack | null = null;
let layoutSaveTimer: number | null = null;
let safeAreaFrame = 0;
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

/** The largest visible panel-free grid area, in shell pixels; the scene frames itself there. */
function measureSafeArea(): SceneRect | null {
  const shell = shellElement.value;
  const main = mainElement.value;
  if (!shell || !main || workspace.isViewerWindow) return null;
  const shellRect = shell.getBoundingClientRect();
  const mainRect = main.getBoundingClientRect();
  const visible: SceneRect = { x: mainRect.left - shellRect.left, y: mainRect.top - shellRect.top, width: main.clientWidth, height: main.clientHeight };
  if (!desktop.value) {
    // Keep the scene, HUD and maneuver card clear of the floating tablet tool bar.
    const tools = main.querySelector(".tablet-tools")?.getBoundingClientRect();
    if (tools && tools.height > 0) visible.height = Math.max(MIN_SAFE_AREA_PX / 2, Math.min(visible.height, tools.top - shellRect.top - 8 - visible.y));
    return visible;
  }
  if (windowMode.value) return windowSafeArea(visible, shellRect);
  if (!grid || !gridElement.value) return visible;
  const gridRect = gridElement.value.getBoundingClientRect();
  const cellWidth = gridRect.width / GRID_COLUMNS;
  const cellHeight = grid.getCellHeight(true);
  if (!(cellWidth > 0) || !(cellHeight > 0)) return visible;
  const rowStart = Math.max(0, Math.floor((mainRect.top - gridRect.top) / cellHeight));
  const rowEnd = Math.max(rowStart + 1, Math.ceil((mainRect.top + main.clientHeight - gridRect.top) / cellHeight));
  const hole = largestEmptyRect(normalizeSavedNodes(grid.engine.nodes), {
    columns: GRID_COLUMNS, rowStart, rowEnd, cellWidth, cellHeight, minColumns: 2, minRows: 2,
  });
  if (!hole) return visible;
  const gridLeft = gridRect.left - shellRect.left;
  const gridTop = gridRect.top - shellRect.top;
  const left = Math.max(visible.x, gridLeft + hole.x * cellWidth);
  const top = Math.max(visible.y, gridTop + hole.y * cellHeight);
  const right = Math.min(visible.x + visible.width, gridLeft + (hole.x + hole.w) * cellWidth);
  const bottom = Math.min(visible.y + visible.height, gridTop + (hole.y + hole.h) * cellHeight);
  const area = { x: left, y: top, width: right - left, height: bottom - top };
  return Math.min(area.width, area.height) >= MIN_SAFE_AREA_PX ? area : visible;
}

/** Window mode: rasterize the windows onto a coarse grid and frame the largest free region. */
function windowSafeArea(visible: SceneRect, shellRect: DOMRect): SceneRect {
  // A maximized window covers the scene; frame it on the whole workspace behind the glass.
  if (mainElement.value?.querySelector(".floating-window.is-maximized")) return visible;
  const cellWidth = visible.width / GRID_COLUMNS;
  const cellHeight = visible.height / WINDOW_SAFE_AREA_ROWS;
  if (!(cellWidth > 0) || !(cellHeight > 0)) return visible;
  const nodes: PanelLayoutNode[] = [];
  mainElement.value?.querySelectorAll<HTMLElement>(".floating-window").forEach((element, index) => {
    const rect = element.getBoundingClientRect();
    if (!(rect.width > 0) || !(rect.height > 0)) return;
    const left = rect.left - shellRect.left - visible.x;
    const top = rect.top - shellRect.top - visible.y;
    const x = Math.max(0, Math.floor(left / cellWidth));
    const y = Math.max(0, Math.floor(top / cellHeight));
    nodes.push({
      id: String(index), x, y,
      w: Math.max(1, Math.ceil((left + rect.width) / cellWidth) - x),
      h: Math.max(1, Math.ceil((top + rect.height) / cellHeight) - y),
    });
  });
  const hole = largestEmptyRect(nodes, {
    columns: GRID_COLUMNS, rowStart: 0, rowEnd: WINDOW_SAFE_AREA_ROWS, cellWidth, cellHeight, minColumns: 2, minRows: 2,
  });
  if (!hole) return visible;
  const area = { x: visible.x + hole.x * cellWidth, y: visible.y + hole.y * cellHeight, width: hole.w * cellWidth, height: hole.h * cellHeight };
  return Math.min(area.width, area.height) >= MIN_SAFE_AREA_PX ? area : visible;
}

function scheduleSafeAreaMeasure(): void {
  if (safeAreaFrame) return;
  safeAreaFrame = window.requestAnimationFrame(() => {
    safeAreaFrame = 0;
    const next = measureSafeArea();
    if (!sameSceneRect(next, safeArea.value)) safeArea.value = next;
    const dock = next && windowMode.value && mainElement.value?.querySelector(".floating-window.is-maximized")
      ? { ...next, height: MAXIMIZED_TOP }
      : next;
    if (!sameSceneRect(dock, dockArea.value)) dockArea.value = dock;
  });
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
  if (!desktop.value || windowMode.value || workspace.isViewerWindow || grid) return;
  await nextTick();
  if (!gridElement.value) return;
  grid = markRaw(GridStack.init({
    column: GRID_COLUMNS,
    cellHeight: gridCellHeight(),
    margin: 5,
    float: true,
    animate: !window.matchMedia("(prefers-reduced-motion: reduce)").matches,
    handle: ".panel-header",
    columnOpts: { breakpointForWindow: true, breakpoints: [{ w: 1024, c: 12 }, { w: 768, c: 1 }] },
  }, gridElement.value));
  grid.load(workspace.panelLayout, false);
  grid.on("change", () => {
    scheduleLayoutSave();
    scheduleSafeAreaMeasure();
  });
  scheduleSafeAreaMeasure();
}

function resetPanelLayout(): void {
  workspace.resetPanelLayout();
  // Windows are re-derived from the default tiles on the next window-mode render.
  workspace.resetWindowLayout();
  if (grid) grid.load(workspace.panelLayout, false);
  void nextTick(scheduleSafeAreaMeasure);
}

// Leaving tiles saves the grid first, so a new window layout starts from the current arrangement.
watch(() => workspace.layoutMode, async (mode) => {
  if (mode === "windows") destroyGrid(true);
  await nextTick();
  if (mode === "tiles") await initializeGrid();
  scheduleSafeAreaMeasure();
});

function handleViewportChange(event: MediaQueryListEvent): void {
  if (!event.matches) destroyGrid(true);
  else {
    if (drawer.value?.open) drawer.value.close();
    drawerOpen.value = false;
    overlayActive.value = false;
  }
  desktop.value = event.matches;
  if (event.matches) void initializeGrid();
  else void nextTick(scheduleSafeAreaMeasure);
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
  runtime.applyTimingStatus(frame.runtimeTiming, false);

  if (runtime.seekInput) runtime.refreshSeekPreview();
});

watch(() => stream.catalog, () => {
  workspace.pruneCatalogState();
  if (stream.tableFrame.streamInfo.sim_core_protocol) workspace.sendFutureSettings();
});
watch(() => stream.viewerFrame, (frame) => runtime.updateSeekPreviewFromFrame(frame));
watch(() => stream.eventSerial, () => {
  const packet = stream.lastEvent;
  if (!packet) return;
  if (packet.type !== "maneuver_state" && packet.type !== "maneuver_state_delta" && !packet.progress) {
    events.append(packet);
  }
  runtime.handleEvent(packet);
});
watch(() => stream.connectionEpoch, () => workspace.sendFutureSettings());
watch(() => workspace.trajectorySelection, () => {
  if (stream.tableFrame.streamInfo.sim_core_protocol) workspace.sendFutureSettings();
});
watch(
  () => workspace.workerConfig(null),
  (config) => stream.configure(config),
  { deep: true, immediate: true },
);
watch(() => workspace.tessellationUnitsPerPx, value => stream.setTessellationScale(value), { immediate: true });
watch(
  [() => workspace.cameraState?.target[0] ?? 0, () => workspace.cameraState?.target[1] ?? 0,
   () => workspace.cameraState?.target[2] ?? 0],
  ([x, y, z]) => stream.setRenderOrigin([x, y, z]),
  { immediate: true },
);

onMounted(() => {
  stream.initializeWorker();
  workspace.initializeSync();
  stream.connect();
  mediaQuery = window.matchMedia("(min-width: 1024px)");
  mediaQuery.addEventListener("change", handleViewportChange);
  workspaceResize = new ResizeObserver(() => {
    grid?.cellHeight(gridCellHeight());
    scheduleSafeAreaMeasure();
  });
  if (mainElement.value) workspaceResize.observe(mainElement.value);
  void initializeGrid();
  scheduleSafeAreaMeasure();
});

onBeforeUnmount(() => {
  if (layoutSaveTimer != null) window.clearTimeout(layoutSaveTimer);
  if (safeAreaFrame) window.cancelAnimationFrame(safeAreaFrame);
  mediaQuery?.removeEventListener("change", handleViewportChange);
  workspaceResize?.disconnect();
  destroyGrid(false);
  workspace.dispose();
  maneuverInteraction.dispose();
  stream.dispose();
});
</script>
