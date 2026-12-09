<template>
  <section class="panel bodies-panel" :data-catalog-updates="stream.catalogUpdateCount">
    <div class="panel-header">
      <span>Bodies</span>
      <span class="muted">{{ filteredBodyCount }}/{{ stream.catalog.length }} · right-click for actions</span>
    </div>
    <div ref="scroller" class="body-table-scroll" data-testid="body-table-scroll" @scroll.passive="handleScroll">
      <table class="body-table" data-testid="body-table" :aria-rowcount="rowCount + 2" :style="{ '--body-row-height': rowHeight + 'px' }">
        <colgroup>
          <col class="name-column">
          <col v-for="column in columns" :key="column.key" :class="column.width === 'wide' ? 'wide-column' : 'number-column'">
        </colgroup>
        <thead>
          <tr aria-rowindex="1">
            <th class="name-column-header" rowspan="2" scope="col">Name</th>
            <th v-for="header in headerGroups" :key="header.key" :colspan="header.count" class="column-group" scope="colgroup">{{ header.label }}</th>
          </tr>
          <tr aria-rowindex="2">
            <th v-for="column in columns" :key="column.key" scope="col" :aria-sort="ariaSort(column.key)" @click="setSort(column.key)">
              {{ columnLabel(column) }}
              <span v-if="workspace.sortColumn === column.key" aria-hidden="true">{{ workspace.sortAscending ? "▲" : "▼" }}</span>
            </th>
          </tr>
        </thead>
        <tbody v-if="rowWindow.start" class="body-table-spacer" aria-hidden="true">
          <tr><td :colspan="columns.length + 1" :style="{ height: rowWindow.start * rowHeight + 'px' }"></td></tr>
        </tbody>
        <tbody v-for="{ group, header, firstMember, members } in windowGroups" :key="group.key" :data-group="group.key" :aria-label="group.label">
          <tr v-if="header >= rowWindow.start" class="body-group-row" :aria-rowindex="header + 3">
            <th class="body-group-label" scope="rowgroup">
              <button type="button" class="group-toggle" :aria-expanded="!isCollapsed(group.key)" @click="toggleGroup(group.key)">
                <span class="group-arrow" aria-hidden="true">{{ isCollapsed(group.key) ? "▶" : "▼" }}</span>
                <span :style="{ color: group.color }">{{ group.label }}</span>
                <span class="muted">({{ group.members.length }})</span>
              </button>
            </th>
            <td class="body-group-filler" :colspan="columns.length" aria-hidden="true"></td>
          </tr>
          <tr
            v-for="({ meta, cells }, index) in members"
            :key="meta.idx"
            class="body-row"
            :aria-rowindex="firstMember + index + 3"
            :class="{ 'is-focused': sameBodyIndex(meta.idx, workspace.focusBodyIdx), 'is-reference': sameBodyIndex(meta.idx, workspace.referenceBodyIdx) }"
            @contextmenu.prevent="openContextMenu($event, meta)"
          >
            <td class="body-name-cell" :title="meta.id">
              <div class="body-name-line">
                <input class="trajectory-check" type="checkbox" :checked="Boolean(workspace.trajectorySelection[String(meta.idx)])" :aria-label="`Select trajectory for ${meta.id}`" @click.stop @change="toggleTrajectory(meta.idx, $event)">
                <span class="body-name" :style="{ color: group.color }">{{ meta.id }}</span>
                <span v-if="workspace.trajectoryOverrides[String(meta.idx)]" class="row-badge">TRJ</span>
                <span class="row-badge">{{ visualLabel(meta) }}</span>
                <span v-if="displayFrameBadge(meta.idx)" class="row-badge" :title="displayFrameTitle(meta.idx)">{{ displayFrameBadge(meta.idx) }}</span>
                <span v-if="sameBodyIndex(meta.idx, workspace.referenceBodyIdx)" class="row-badge">REF</span>
                <span v-if="sameBodyIndex(meta.idx, workspace.focusBodyIdx)" class="row-badge">FOCUS</span>
              </div>
            </td>
            <td v-for="(text, col) in cells" :key="columns[col]!.key" :title="text">{{ text }}</td>
          </tr>
        </tbody>
        <tbody v-if="rowWindow.end < rowCount" class="body-table-spacer" aria-hidden="true">
          <tr><td :colspan="columns.length + 1" :style="{ height: (rowCount - rowWindow.end) * rowHeight + 'px' }"></td></tr>
        </tbody>
      </table>
    </div>

    <Teleport to="body">
      <div v-if="contextMenu.open" v-liquid-glass="{ chrome: true }" class="body-context-menu glass-surface" :style="{ left: `${contextMenu.x}px`, top: `${contextMenu.y}px` }" @click.stop>
        <button type="button" @click="focusContextBody">聚焦视角</button>
        <button type="button" @click="referenceContextBody">设为参考系</button>
        <button type="button" @click="openVisualEditor">Edit Visual</button>
        <label>
          <span>Display frame</span>
          <select :value="contextDisplayFrame" @change="setContextDisplayFrame">
            <option value="auto">Auto</option>
            <option value="inertial">Inertial</option>
            <option v-for="body in contextReferenceOptions" :key="body.idx" :value="`body:${body.idx}`">{{ body.id }}</option>
          </select>
        </label>
      </div>

      <dialog ref="visualDialog" class="visual-dialog" @close="handleVisualDialogClose">
        <form v-if="visualDraft && contextBody" v-liquid-glass method="dialog" class="dialog-card glass-surface" @submit.prevent>
          <div class="panel-header"><span>Visual · {{ contextBody.id }}</span><button type="button" @click="closeVisualEditor">Close</button></div>
          <fieldset class="compact-form visual-form" :disabled="!!pendingVisual">
            <MapVisualFields :model-value="visualDraft" :group="bodyGroup(contextBody)" @update:model-value="visualDraft = $event" />
            <template v-if="visualDraft.icon_size_px == null">
              <label class="field"><span>Geometry</span><select :value="visualDraft.geometry" @change="setVisualGeometry"><option v-for="item in VISUAL_GEOMETRIES" :key="item" :value="item">{{ item }}</option></select></label>
              <label v-for="field in visualFields" :key="field" class="field"><span>{{ field }} {{ workspace.distanceUnit }}</span><NumericInput :model-value="visualDimensionDisplay(field)" min="0" step="any" @update:model-value="setVisualDimension(field, $event)" /></label>
              <label class="field"><span>Orient</span><select :value="visualDraft.orientation?.mode || 'velocity'" @change="setOrientationField('mode', ($event.target as HTMLSelectElement).value)"><option v-for="item in VISUAL_ORIENTATION_MODES" :key="item" :value="item">{{ item }}</option></select></label>
              <label class="field"><span>Axis</span><select :value="visualDraft.orientation?.forward_axis || defaultForwardAxis(String(visualDraft.geometry))" @change="setOrientationField('forward_axis', ($event.target as HTMLSelectElement).value)"><option v-for="item in VISUAL_FORWARD_AXES" :key="item" :value="item">{{ item }}</option></select></label>
              <template v-if="visualDraft.orientation?.mode === 'euler'">
                <label v-for="key in eulerKeys" :key="key" class="field"><span>{{ key }} deg</span><NumericInput :model-value="Number(visualDraft.orientation?.[key] || 0)" step="any" @update:model-value="setOrientationField(key, $event)" /></label>
              </template>
            </template>
          </fieldset>
          <div class="panel-actions">
            <span v-if="visualError" role="alert">{{ visualError }}</span>
            <button type="button" :disabled="!!pendingVisual" @click="resetVisualDraft">Sphere</button>
            <button class="primary" type="button" :disabled="!!pendingVisual" @click="saveVisual">{{ pendingVisual ? "Saving…" : "Save" }}</button>
          </div>
        </form>
      </dialog>
    </Teleport>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch, type ComputedRef } from "vue";
import NumericInput from "./NumericInput.vue";
import MapVisualFields from "./MapVisualFields.vue";
import { usePanelVisibility } from "./usePanelVisibility";
import {
  GROUP_LABELS,
  GROUP_ORDER,
  VISUAL_DIMENSION_FIELDS,
  VISUAL_FORWARD_AXES,
  VISUAL_GEOMETRIES,
  VISUAL_ORIENTATION_MODES,
  cloneVisual,
  defaultForwardAxis,
  defaultVisual,
  formatNumber,
} from "../domain/dashboard";
import { scenePalette } from "../appearance";
import { vLiquidGlass } from "../domain/liquidGlass";
import { groupColor } from "../domain/visualTheme";
import { useRuntimeStore } from "../stores/runtime";
import { useStreamStore } from "../stores/stream";
import { useWorkspaceStore } from "../stores/workspace";
import type { BodyIndex, BodyMetadata, BodyState, OrbitState, TableFrame, VisualMetadata, VisualOrientation } from "../types/dashboard";
import { isRecord, sameBodyIndex } from "../types/dashboard";

type UnitKind = "distance" | "velocity" | "acceleration" | "time" | "angle" | "angularMomentum";
type EulerKey = "yaw" | "pitch" | "roll";
interface ColumnDefinition { key: string; label: string; group: string; unit?: UnitKind; width: "standard" | "wide"; }
interface BodyGroup { key: string; label: string; color: string; members: BodyMetadata[]; sorted: ComputedRef<BodyMetadata[]>; }

const emit = defineEmits<{ (event: "overlay-change", active: boolean): void }>();
const stream = useStreamStore();
const workspace = useWorkspaceStore();
const runtime = useRuntimeStore();
const scroller = ref<HTMLDivElement | null>(null);
const rowHeight = 28;
const overscanRows = 5;
const scrollRow = ref(0);
const viewportRows = ref(0);
let viewportObserver: ResizeObserver | undefined;
const inView = usePanelVisibility(scroller);
// Preserve the last painted rows while the panel is outside the viewport or in a closed drawer.
const displayedFrame = computed<TableFrame>(previous => inView.value || !previous ? stream.tableFrame : previous);
const visualDialog = ref<HTMLDialogElement | null>(null);
const visualDraft = computed({
  get: () => workspace.visualPreview?.visual ?? null,
  set: (visual: VisualMetadata | null) => {
    if (workspace.visualPreview && visual) workspace.visualPreview.visual = visual;
  },
});
const pendingVisual = ref("");
const visualError = ref("");
let saveTimer: number | undefined;
const eulerKeys: EulerKey[] = ["yaw", "pitch", "roll"];
const contextMenu = reactive({ open: false, x: 0, y: 0, idx: null as BodyIndex | null });

const columns: ColumnDefinition[] = [
  { key: "m", label: "Mass", group: "Base", width: "standard" },
  { key: "r", label: "Radius", group: "Base", unit: "distance", width: "wide" },
  { key: "x", label: "x", group: "Position", unit: "distance", width: "wide" },
  { key: "y", label: "y", group: "Position", unit: "distance", width: "wide" },
  { key: "z", label: "z", group: "Position", unit: "distance", width: "wide" },
  { key: "vx", label: "vx", group: "Velocity", unit: "velocity", width: "wide" },
  { key: "vy", label: "vy", group: "Velocity", unit: "velocity", width: "wide" },
  { key: "vz", label: "vz", group: "Velocity", unit: "velocity", width: "wide" },
  { key: "ax", label: "a.x", group: "Acceleration", unit: "acceleration", width: "wide" },
  { key: "ay", label: "a.y", group: "Acceleration", unit: "acceleration", width: "wide" },
  { key: "az", label: "a.z", group: "Acceleration", unit: "acceleration", width: "wide" },
  { key: "ngax", label: "a.x", group: "Non-Gravity Acc", unit: "acceleration", width: "wide" },
  { key: "ngay", label: "a.y", group: "Non-Gravity Acc", unit: "acceleration", width: "wide" },
  { key: "ngaz", label: "a.z", group: "Non-Gravity Acc", unit: "acceleration", width: "wide" },
  { key: "a", label: "a", group: "Orbit", unit: "distance", width: "wide" },
  { key: "e", label: "e", group: "Orbit", width: "standard" },
  { key: "inc", label: "i", group: "Orbit", unit: "angle", width: "wide" },
  { key: "Omega", label: "RAAN", group: "Orbit", unit: "angle", width: "wide" },
  { key: "omega", label: "argp", group: "Orbit", unit: "angle", width: "wide" },
  { key: "f", label: "nu", group: "Orbit", unit: "angle", width: "wide" },
  { key: "P", label: "Period", group: "Derived", unit: "time", width: "wide" },
  { key: "h_orb", label: "h", group: "Derived", unit: "angularMomentum", width: "wide" },
  { key: "d", label: "d", group: "Derived", unit: "distance", width: "wide" },
  { key: "r_peri", label: "r peri", group: "Apsis", unit: "distance", width: "wide" },
  { key: "r_apo", label: "r apo", group: "Apsis", unit: "distance", width: "wide" },
  { key: "rhill", label: "r Hill", group: "Apsis", unit: "distance", width: "wide" },
];

const headerGroups = computed(() => {
  const groups: Array<{ key: string; label: string; count: number }> = [];
  for (const column of columns) {
    const last = groups.at(-1);
    if (last?.label === column.group) last.count += 1;
    else groups.push({ key: `${column.group}-${groups.length}`, label: column.group, count: 1 });
  }
  return groups;
});

const visibleGroups = computed<BodyGroup[]>(() => {
  const grouped = new Map<string, BodyMetadata[]>();
  const filter = workspace.filterText.toLowerCase();
  for (const meta of stream.catalog) {
    if (filter && !meta.id.toLowerCase().includes(filter)) continue;
    const group = bodyGroup(meta);
    const members = grouped.get(group) || [];
    members.push(meta);
    grouped.set(group, members);
  }
  const known = new Set<string>(GROUP_ORDER);
  const orderedKeys = [...GROUP_ORDER, ...[...grouped.keys()].filter((key) => !known.has(key)).sort()];
  return orderedKeys.filter(key => grouped.has(key)).map(key => {
    const members = grouped.get(key)!.sort(compareIdx);
    return { key, label: GROUP_LABELS[key] || key, color: groupColor(scenePalette.value, key),
      members, sorted: computed(() => sortMembers(members)) };
  });
});
const filteredBodyCount = computed(() => visibleGroups.value.reduce((sum, group) => sum + group.members.length, 0));
// The two sticky column headers precede these logical rows. Group headers occupy one row each.
const groupRanges = computed(() => {
  let end = 0;
  return visibleGroups.value.map((group) => {
    const header = end;
    end += 1 + (isCollapsed(group.key) ? 0 : group.members.length);
    return { group, header, end };
  });
});
const rowCount = computed(() => groupRanges.value.at(-1)?.end ?? 0);
const rowWindow = computed(() => {
  const size = viewportRows.value + 2 * overscanRows;
  const start = Math.max(0, Math.min(scrollRow.value - overscanRows, rowCount.value - size));
  return { start, end: Math.min(rowCount.value, start + size) };
});
const windowGroups = computed(() => {
  const { start, end } = rowWindow.value;
  const groups = [];
  for (const range of groupRanges.value) {
    if (range.header >= end) break;
    if (range.end <= start) continue;
    const membersStart = range.header + 1;
    const firstMember = Math.max(start, membersStart);
    const lastMember = Math.min(end, range.end);
    const members = firstMember < lastMember
      ? range.group.sorted.value.slice(firstMember - membersStart, lastMember - membersStart)
        .map(meta => ({ meta, cells: cellTexts(meta) }))
      : [];
    groups.push({ group: range.group, header: range.header, firstMember, members });
  }
  return groups;
});
const contextBody = computed(() => contextMenu.idx == null ? null
  : stream.catalog.find((body) => sameBodyIndex(body.idx, contextMenu.idx)) || null);
const contextReferenceOptions = computed(() => stream.catalog.filter((body) => !sameBodyIndex(body.idx, contextMenu.idx)));
const contextDisplayFrame = computed(() => {
  if (contextMenu.idx == null) return "auto";
  const override = workspace.displayFrameOverrides[String(contextMenu.idx)];
  if (!override || override.mode === "auto") return "auto";
  if (override.mode === "inertial") return "inertial";
  return override.mode === "body" && override.refIdx != null ? `body:${override.refIdx}` : "auto";
});
const visualFields = computed(() => VISUAL_DIMENSION_FIELDS[String(visualDraft.value?.geometry || "sphere")] || ["radius"]);

function bodyGroup(meta: BodyMetadata): string {
  const tags = isRecord(meta.tags) ? meta.tags : {};
  return String(meta.group || tags.group || "unknown");
}

function displayState(idx: BodyIndex): BodyState {
  return displayedFrame.value.displayBodyState[String(idx)] || displayedFrame.value.bodyState[String(idx)] || {};
}

function displayOrbit(idx: BodyIndex): OrbitState {
  return displayedFrame.value.displayBodyOrbit[String(idx)] || displayedFrame.value.bodyOrbit[String(idx)] || {};
}

function rawCellValue(column: ColumnDefinition, meta: BodyMetadata, state: BodyState, orbit: OrbitState): unknown {
  if (column.key === "h_orb") return orbit.h;
  if (column.key in orbit) return orbit[column.key];
  if (column.key in state) return state[column.key];
  return meta[column.key];
}

function convertedValue(column: ColumnDefinition, raw: unknown): number {
  if (column.unit === "distance") return workspace.rawDistanceToDisplay(raw);
  if (column.unit === "velocity") return workspace.rawVelocityToDisplay(raw);
  if (column.unit === "acceleration") return workspace.rawAccelerationToDisplay(raw);
  if (column.unit === "time") return workspace.rawTimeToDisplay(raw);
  if (column.unit === "angle") return Number(raw) * 180 / Math.PI;
  if (column.unit === "angularMomentum") return workspace.rawAngularMomentumToDisplay(raw);
  return Number(raw);
}

function cellTexts(meta: BodyMetadata): string[] {
  const state = displayState(meta.idx);
  const orbit = displayOrbit(meta.idx);
  return columns.map(column => {
    const raw = rawCellValue(column, meta, state, orbit);
    return raw == null ? "--" : formatNumber(convertedValue(column, raw), column.key === "m" ? 3 : 4);
  });
}

function unitSuffix(unit: UnitKind | undefined): string {
  if (unit === "distance") return workspace.distanceUnit;
  if (unit === "velocity") return `${workspace.distanceUnit}/${workspace.timeUnit}`;
  if (unit === "acceleration") return `${workspace.distanceUnit}/${workspace.timeUnit}²`;
  if (unit === "time") return workspace.timeUnit;
  if (unit === "angle") return "deg";
  if (unit === "angularMomentum") return `${workspace.distanceUnit}²/${workspace.timeUnit}`;
  return "";
}

function columnLabel(column: ColumnDefinition): string {
  const suffix = unitSuffix(column.unit);
  return suffix ? `${column.label} ${suffix}` : column.label;
}

function sortMembers(members: BodyMetadata[]): BodyMetadata[] {
  const key = workspace.sortColumn;
  if (!key) return members;
  const column = columns.find((item) => item.key === key);
  const direction = workspace.sortAscending ? 1 : -1;
  // Members start in index order. Stable sort preserves that order for ties.
  if (!column) return [...members].sort((a, b) => direction * a.id.localeCompare(b.id));
  const keyed = members.map(meta => {
    const raw = rawCellValue(column, meta, displayState(meta.idx), displayOrbit(meta.idx));
    const value = convertedValue(column, raw);
    return { meta, value: Number.isFinite(value) ? value : Infinity };
  });
  return keyed.sort((a, b) => direction * (a.value - b.value)).map(row => row.meta);
}

function compareIdx(left: BodyMetadata, right: BodyMetadata): number {
  const a = Number(left.idx);
  const b = Number(right.idx);
  return Number.isFinite(a) && Number.isFinite(b) ? a - b : String(left.idx).localeCompare(String(right.idx));
}

function setSort(key: string): void {
  if (workspace.sortColumn === key) workspace.sortAscending = !workspace.sortAscending;
  else {
    workspace.sortColumn = key;
    workspace.sortAscending = true;
  }
}

function ariaSort(key: string): "ascending" | "descending" | "none" {
  return workspace.sortColumn === key ? (workspace.sortAscending ? "ascending" : "descending") : "none";
}

function isCollapsed(group: string): boolean {
  return Boolean(workspace.groupCollapsed[group]);
}

function toggleGroup(group: string): void {
  workspace.groupCollapsed = { ...workspace.groupCollapsed, [group]: !workspace.groupCollapsed[group] };
}

function toggleTrajectory(idx: BodyIndex, event: Event): void {
  workspace.toggleTrajectory(idx, (event.target as HTMLInputElement).checked);
}

function visualForMeta(meta: BodyMetadata): VisualMetadata {
  const stateVisual = displayState(meta.idx).visual;
  return cloneVisual(meta.visual || stateVisual, Number(meta.r) || 0.02);
}

function visualLabel(meta: BodyMetadata): string {
  const visual = meta.visual || displayState(meta.idx).visual;
  return visual?.icon_size_px ? "ICON" : String(visual?.geometry || "sphere").toUpperCase().slice(0, 4);
}

function displayFrameBadge(idx: BodyIndex): string {
  const frame = workspace.displayFrameOverrides[String(idx)] || displayedFrame.value.displayFrames[String(idx)];
  if (!frame || frame.mode === "auto") return "";
  if (frame.mode === "inertial") return "I";
  return frame.mode === "body" ? `R:${String(frame.refName || frame.refIdx || "?")}` : String(frame.mode || "").toUpperCase();
}

function displayFrameTitle(idx: BodyIndex): string {
  const frame = workspace.displayFrameOverrides[String(idx)] || displayedFrame.value.displayFrames[String(idx)];
  return frame ? `Display frame: ${String(frame.refName || frame.mode || "auto")}` : "";
}

function openContextMenu(event: MouseEvent, meta: BodyMetadata): void {
  contextMenu.idx = meta.idx;
  contextMenu.x = Math.min(event.clientX, window.innerWidth - 250);
  contextMenu.y = Math.min(event.clientY, window.innerHeight - 250);
  contextMenu.open = true;
}

function closeContextMenu(): void {
  contextMenu.open = false;
}

function handleScroll(): void {
  scrollRow.value = Math.floor((scroller.value?.scrollTop ?? 0) / rowHeight);
  closeContextMenu();
}

function focusContextBody(): void {
  workspace.setFocus(contextMenu.idx);
  closeContextMenu();
}

function referenceContextBody(): void {
  workspace.setReference(contextMenu.idx);
  closeContextMenu();
}

function setContextDisplayFrame(event: Event): void {
  if (contextMenu.idx == null) return;
  const value = (event.target as HTMLSelectElement).value;
  const next = { ...workspace.displayFrameOverrides };
  if (value === "auto") delete next[String(contextMenu.idx)];
  else if (value === "inertial") next[String(contextMenu.idx)] = { mode: "inertial" };
  else if (value.startsWith("body:")) next[String(contextMenu.idx)] = { mode: "body", refIdx: value.slice(5) };
  workspace.displayFrameOverrides = next;
  workspace.broadcastSettings(true);
}

function openVisualEditor(): void {
  if (!contextBody.value) return;
  const meta = contextBody.value;
  const instance = stream.tableFrame.streamInfo.stream_instance_id;
  workspace.visualPreview = { idx: meta.idx, bodyId: meta.bodyId || meta.id, visual: visualForMeta(meta),
    streamId: typeof instance === "string" ? instance : undefined };
  visualError.value = "";
  closeContextMenu();
  visualDialog.value?.showModal();
  emit("overlay-change", true);
}

function closeVisualEditor(): void {
  visualDialog.value?.close();
}

function handleVisualDialogClose(): void {
  emit("overlay-change", false);
  workspace.visualPreview = null;
  pendingVisual.value = "";
  window.clearTimeout(saveTimer);
}

function ensureVisualDimensions(): Record<string, number> {
  if (!visualDraft.value) return {};
  if (!visualDraft.value.dimensions) visualDraft.value.dimensions = {};
  return visualDraft.value.dimensions;
}

function ensureVisualOrientation(): VisualOrientation {
  if (!visualDraft.value) return {};
  if (!visualDraft.value.orientation) visualDraft.value.orientation = {};
  return visualDraft.value.orientation;
}

function setVisualGeometry(event: Event): void {
  if (!visualDraft.value) return;
  const geometry = (event.target as HTMLSelectElement).value;
  visualDraft.value.geometry = geometry;
  ensureVisualOrientation().forward_axis = defaultForwardAxis(geometry);
}

function visualDimensionDisplay(field: string): number {
  return workspace.rawDistanceToDisplay(ensureVisualDimensions()[field] || 0);
}

function setVisualDimension(field: string, value: number): void {
  ensureVisualDimensions()[field] = Math.max(0, workspace.displayDistanceToRaw(value));
}

function setOrientationField(key: string, value: string | number): void {
  ensureVisualOrientation()[key] = value;
}

function resetVisualDraft(): void {
  const radius = contextBody.value ? Number(contextBody.value.r) || 0.02 : 0.02;
  visualDraft.value = defaultVisual(radius);
}

function saveVisual(): void {
  const edit = workspace.visualPreview;
  if (!edit || pendingVisual.value) return;
  const requestId = crypto.randomUUID();
  visualError.value = "";
  if (!runtime.sendSetVisual(edit.idx, edit.bodyId, edit.visual, requestId)) {
    visualError.value = "Could not send the appearance change.";
    return;
  }
  pendingVisual.value = requestId;
  saveTimer = window.setTimeout(() => {
    pendingVisual.value = "";
    visualError.value = "The streamer has not confirmed this change.";
  }, 8000);
}

watch(() => stream.lastEvent, (event) => {
  if (!pendingVisual.value || event?.request_id !== pendingVisual.value) return;
  if (event.type !== "body_visuals" && !(event.type === "command_ack" && event.ok === false)) return;
  window.clearTimeout(saveTimer);
  pendingVisual.value = "";
  if (event.ok) closeVisualEditor();
  else visualError.value = String(event.error || "The streamer rejected this change.");
}, { flush: "sync" });

watch([() => contextBody.value?.bodyId || contextBody.value?.id, () => stream.tableFrame.streamInfo.stream_instance_id,
  () => stream.status], ([id, instance, status], [, previousInstance]) => {
  const edit = workspace.visualPreview;
  if (edit && (edit.bodyId !== id || instance !== previousInstance || status !== "connected")) closeVisualEditor();
});
function handleEscape(event: KeyboardEvent): void {
  if (event.key === "Escape") closeContextMenu();
}

onMounted(() => {
  const viewport = scroller.value!;
  const measure = () => {
    viewportRows.value = Math.ceil(viewport.clientHeight / rowHeight);
    scrollRow.value = Math.floor(viewport.scrollTop / rowHeight);
  };
  measure();
  viewportObserver = new ResizeObserver(measure);
  viewportObserver.observe(viewport);
  document.addEventListener("click", closeContextMenu);
  document.addEventListener("keydown", handleEscape);
});
onBeforeUnmount(() => {
  viewportObserver?.disconnect();
  document.removeEventListener("click", closeContextMenu);
  document.removeEventListener("keydown", handleEscape);
  if (visualDialog.value?.open) handleVisualDialogClose();
});
</script>
