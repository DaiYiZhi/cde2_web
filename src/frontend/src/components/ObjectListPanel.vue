<template>
  <section class="panel objects-panel" data-testid="object-list-panel">
    <div class="panel-header"><span>Objects</span><span class="muted">{{ filteredBodies.length }}/{{ stream.catalog.length }}</span></div>
    <div ref="scroller" class="panel-scroll object-list" aria-label="Scene objects" @scroll.passive="measure" @focusout="onFocusOut">
      <div v-if="!filteredBodies.length" class="empty-state">{{ stream.catalog.length ? 'No matching objects' : 'Waiting for scene data…' }}</div>
      <div v-else class="object-rows" role="list" aria-label="Scene objects" :style="{ height: filteredBodies.length * rowHeight + 'px' }">
        <div v-for="{ body, index } in visibleRows" :key="body.idx" role="listitem" class="object-list-item"
          :aria-setsize="filteredBodies.length" :aria-posinset="index + 1"
          :style="{ top: index * rowHeight + 'px', height: rowHeight + 'px' }">
          <button
            type="button" class="object-row" :data-row="index" :data-body-idx="String(body.idx)"
            :aria-label="`Focus ${body.id}`" :aria-pressed="sameBodyIndex(body.idx, workspace.focusBodyIdx)" :title="body.id"
            @focus="focusedBody = body.idx" @keydown="navigate($event, index)" @click="workspace.setFocus(body.idx)"
          >
            <span class="object-dot" :style="{ color: groupColor(scenePalette, groupOf(body)) }" aria-hidden="true"></span>
            <span class="object-copy"><span class="object-name">{{ body.id }}</span><small>{{ groupOf(body) }}</small></span>
            <span v-if="sameBodyIndex(body.idx, workspace.referenceBodyIdx)" class="object-reference">REF</span>
          </button>
        </div>
      </div>
    </div>
    <div class="object-context">
      <div><span>Focus</span><strong :title="focusName">{{ focusName }}</strong></div>
      <div><span>Frame</span><strong :title="referenceName">{{ referenceName }}</strong></div>
      <div class="object-actions">
        <button type="button" :disabled="workspace.focusBodyIdx == null" @click="workspace.setReference(workspace.focusBodyIdx)">Set reference</button>
        <button type="button" :disabled="workspace.referenceBodyIdx == null" @click="workspace.setReference(null)">Inertial</button>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { scenePalette } from "../appearance";
import { groupColor } from "../domain/visualTheme";
import { useStreamStore } from "../stores/stream";
import { useWorkspaceStore } from "../stores/workspace";
import { sameBodyIndex, type BodyIndex, type BodyMetadata } from "../types/dashboard";

const stream = useStreamStore();
const workspace = useWorkspaceStore();
const filteredBodies = computed(() => {
  const query = workspace.filterText.toLocaleLowerCase();
  return query ? stream.catalog.filter((body) => body.id.toLocaleLowerCase().includes(query)) : stream.catalog;
});
const scroller = ref<HTMLDivElement | null>(null);
const rowHeight = 38;
const firstVisible = ref(0);
const viewportRows = ref(0);
const focusedBody = ref<BodyIndex | null>(null);
const focusedIndex = computed(() => focusedBody.value == null ? -1 : filteredBodies.value.findIndex(body => sameBodyIndex(body.idx, focusedBody.value)));
const visibleRows = computed(() => {
  const bodies = filteredBodies.value;
  const size = viewportRows.value + 8;
  const start = Math.max(0, Math.min(firstVisible.value - 4, bodies.length - size));
  const end = Math.min(start + size, bodies.length);
  const rows = bodies.slice(start, end).map((body, offset) => ({ body, index: start + offset }));
  // Preserve the focused control during mouse scrolling. Both ends remain native
  // Tab entry points, including when focus arrives from outside this panel.
  const index = focusedIndex.value;
  if (index > 0 && index < bodies.length - 1 && (index < start || index >= end)) {
    const focused = { body: bodies[index]!, index };
    if (index < start) rows.unshift(focused);
    else rows.push(focused);
  }
  if (start > 0) rows.unshift({ body: bodies[0]!, index: 0 });
  if (end < bodies.length) rows.push({ body: bodies[bodies.length - 1]!, index: bodies.length - 1 });
  return rows;
});
let observer: ResizeObserver | undefined;
function measure(): void {
  const el = scroller.value;
  if (!el) return;
  firstVisible.value = Math.floor(el.scrollTop / rowHeight);
  viewportRows.value = Math.ceil(el.clientHeight / rowHeight);
}
onMounted(() => {
  measure();
  observer = new ResizeObserver(measure);
  observer.observe(scroller.value!);
});
onBeforeUnmount(() => observer?.disconnect());
function onFocusOut(event: FocusEvent): void {
  if (!scroller.value?.contains(event.relatedTarget as Node | null)) focusedBody.value = null;
}
async function navigate(event: KeyboardEvent, index: number): Promise<void> {
  if (event.altKey || event.ctrlKey || event.metaKey) return;
  const count = filteredBodies.value.length;
  const next = event.key === "Home" ? 0 : event.key === "End" ? count - 1
    : event.key === "ArrowDown" || (event.key === "Tab" && !event.shiftKey) ? index + 1
    : event.key === "ArrowUp" || (event.key === "Tab" && event.shiftKey) ? index - 1 : -1;
  const el = scroller.value;
  if (!el || next < 0 || next >= count) return;
  const selector = `button[data-row="${next}"]`;
  if (event.key === "Tab" && el.querySelector(selector)) return;
  event.preventDefault();
  if (!el.querySelector(selector)) {
    el.scrollTop = next * rowHeight;
    measure();
    await nextTick();
  }
  el.querySelector<HTMLButtonElement>(selector)?.focus();
}
const focusName = computed(() => stream.catalog.find((body) => sameBodyIndex(body.idx, workspace.focusBodyIdx))?.id || "All bodies");
const referenceName = computed(() => stream.catalog.find((body) => sameBodyIndex(body.idx, workspace.referenceBodyIdx))?.id || "Inertial");
function groupOf(body: BodyMetadata): string { return String(body.group || body.tags?.group || "unknown"); }
</script>
