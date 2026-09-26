<template>
  <section
    ref="root"
    class="window-workspace"
    :class="{ 'is-arranging': gesture !== null, 'shows-grid': gesture !== null && workspace.snapSize > 0 }"
    :style="{ '--snap-size': `${Math.max(8, workspace.snapSize)}px` }"
    aria-label="Dashboard windows"
    data-testid="window-workspace"
  >
    <template v-if="ready">
      <div
        v-for="panel in panels"
        :key="panel.id"
        v-glass-lens="{ child: true, radius: 18 }"
        class="floating-window"
        :class="{ 'is-active': activeId === panel.id, 'is-maximized': rects[panel.id]?.maximized }"
        data-scene-occluder
        :data-window-id="panel.id"
        :style="styleFor(panel.id)"
        @pointerdown.capture="bringToFront(panel.id)"
      >
        <component
          :is="componentFor(panel.component)"
          @overlay-change="(active: boolean) => emit('overlay-change', active)"
          @pointerdown="startMove($event, panel.id)"
          @dblclick="toggleMaximize($event, panel.id)"
        />
        <span
          v-for="edge in WINDOW_EDGES"
          :key="edge"
          class="window-resize"
          :class="`window-resize--${edge}`"
          :data-edge="edge"
          aria-hidden="true"
          @pointerdown="startResize($event, panel.id, edge)"
        ></span>
      </div>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch, type Component } from "vue";
import {
  WINDOW_EDGES,
  MAXIMIZED_TOP,
  WINDOW_GAP,
  effectiveRect,
  resizeRect,
  snapMove,
  windowsFromTiles,
  type WindowEdge,
  type WindowRect,
  type WorkspaceSize,
} from "../domain/windowLayout";
import { useWorkspaceStore } from "../stores/workspace";
import { vGlassLens } from "../domain/glassLens";
import type { PanelDefinition } from "../types/dashboard";

interface Gesture {
  kind: "move" | "resize";
  id: string;
  pointer: number;
  startX: number;
  startY: number;
  start: WindowRect;
  edge: WindowEdge;
}

defineProps<{ panels: readonly PanelDefinition[]; componentFor: (name: string) => Component }>();
const emit = defineEmits<{ (event: "overlay-change", active: boolean): void; (event: "arranged"): void }>();
const workspace = useWorkspaceStore();
const root = ref<HTMLElement | null>(null);
const size = ref<WorkspaceSize>({ width: 0, height: 0 });
const rects = reactive<Record<string, WindowRect>>({});
// Stacking order, back to front. Rendering order stays fixed so that raising
// a window never moves DOM nodes (which would drop focus or an active drag).
const stack = ref<string[]>([]);
const activeId = ref<string | null>(null);
const gesture = ref<Gesture | null>(null);
const ready = computed(() => size.value.width > 0 && size.value.height > 0 && stack.value.length > 0);
let resizeObserver: ResizeObserver | null = null;

const INTERACTIVE = "button, input, select, textarea, a, label, summary, [role='button'], [contenteditable]";

function load(): void {
  const source = workspace.windowLayout ?? windowsFromTiles(workspace.panelLayout, size.value, workspace.snapSize);
  for (const key of Object.keys(rects)) delete rects[key];
  for (const rect of source) rects[rect.id] = { ...rect };
  stack.value = source.map((rect) => rect.id);
  activeId.value = stack.value.at(-1) ?? null;
}

function persist(): void {
  workspace.setWindowLayout(stack.value.map((id) => ({ ...rects[id]! })));
}

function styleFor(id: string): Record<string, string> {
  const rect = rects[id];
  if (!rect) return { display: "none" };
  const shown = effectiveRect(rect, size.value);
  const inset = WINDOW_GAP / 2;
  return {
    left: `${shown.x + inset}px`,
    top: `${shown.y + inset}px`,
    width: `${Math.max(0, shown.w - WINDOW_GAP)}px`,
    height: `${Math.max(0, shown.h - WINDOW_GAP)}px`,
    zIndex: String(stack.value.indexOf(id) + 1),
  };
}

function bringToFront(id: string): void {
  activeId.value = id;
  if (stack.value.at(-1) === id) return;
  stack.value = [...stack.value.filter((item) => item !== id), id];
  persist();
}

function isTitleBar(event: Event): boolean {
  const target = event.target as Element | null;
  return Boolean(target?.closest(".panel-header") && !target.closest(INTERACTIVE));
}

function local(event: PointerEvent): { x: number; y: number } {
  const bounds = root.value?.getBoundingClientRect();
  return { x: event.clientX - (bounds?.left ?? 0), y: event.clientY - (bounds?.top ?? 0) };
}

function begin(event: PointerEvent, kind: Gesture["kind"], id: string, start: WindowRect, edge: WindowEdge = "se"): void {
  // Suppressing the pointerdown default also suppresses text selection.
  event.preventDefault();
  gesture.value = { kind, id, pointer: event.pointerId, startX: event.clientX, startY: event.clientY, start, edge };
  window.addEventListener("pointermove", onPointerMove);
  window.addEventListener("pointerup", onPointerUp);
  window.addEventListener("pointercancel", onPointerUp);
}

function startMove(event: PointerEvent, id: string): void {
  const rect = rects[id];
  if (event.button !== 0 || !rect || !isTitleBar(event)) return;
  let start = effectiveRect(rect, size.value);
  if (rect.maximized) {
    // Dragging a maximized window restores it under the pointer, like a desktop window manager.
    const pointer = local(event);
    const width = Math.min(rect.w, size.value.width);
    start = { ...rect, maximized: false, w: width, x: pointer.x - width * (pointer.x / Math.max(1, size.value.width)), y: MAXIMIZED_TOP };
    rects[id] = start;
  }
  begin(event, "move", id, start);
}

function startResize(event: PointerEvent, id: string, edge: WindowEdge): void {
  const rect = rects[id];
  if (event.button !== 0 || !rect || rect.maximized) return;
  event.stopPropagation();
  bringToFront(id);
  begin(event, "resize", id, effectiveRect(rect, size.value), edge);
}

function onPointerMove(event: PointerEvent): void {
  const active = gesture.value;
  if (!active || event.pointerId !== active.pointer) return;
  const dx = event.clientX - active.startX;
  const dy = event.clientY - active.startY;
  // Snap to the workspace grid (not to other windows); Alt places freely.
  const step = event.altKey ? 0 : workspace.snapSize;
  if (active.kind === "move") {
    rects[active.id] = snapMove({ ...active.start, x: active.start.x + dx, y: active.start.y + dy }, step, size.value);
    return;
  }
  // Resizing only moves the dragged edges; each snaps to a grid line inside the workspace.
  const next = resizeRect(active.start, active.edge, dx, dy, step);
  const floorToGrid = (value: number): number => (step > 0 ? Math.floor(value / step) * step : value);
  const left = Math.max(0, next.x);
  const top = Math.max(0, next.y);
  const right = Math.min(floorToGrid(size.value.width), next.x + next.w);
  const bottom = Math.min(floorToGrid(size.value.height), next.y + next.h);
  rects[active.id] = { ...next, x: left, y: top, w: right - left, h: bottom - top };
}

function endGesture(): void {
  gesture.value = null;
  window.removeEventListener("pointermove", onPointerMove);
  window.removeEventListener("pointerup", onPointerUp);
  window.removeEventListener("pointercancel", onPointerUp);
}

function onPointerUp(event: PointerEvent): void {
  if (!gesture.value || event.pointerId !== gesture.value.pointer) return;
  endGesture();
  persist();
  emit("arranged");
}

function toggleMaximize(event: MouseEvent, id: string): void {
  const rect = rects[id];
  if (!rect || !isTitleBar(event)) return;
  rects[id] = { ...rect, maximized: !rect.maximized };
  bringToFront(id);
  persist();
  emit("arranged");
}

function measure(): void {
  if (!root.value) return;
  size.value = { width: root.value.clientWidth, height: root.value.clientHeight };
  if (!stack.value.length && size.value.width > 0 && size.value.height > 0) load();
}

// "Layout" in the scene dock clears the stored windows; re-derive them from the tiles.
watch(() => workspace.windowLayout, (value) => {
  if (value === null && !gesture.value && size.value.width > 0) load();
});

onMounted(() => {
  resizeObserver = new ResizeObserver(measure);
  if (root.value) resizeObserver.observe(root.value);
  measure();
});

onBeforeUnmount(() => {
  if (gesture.value) {
    endGesture();
    persist();
  }
  resizeObserver?.disconnect();
});
</script>
