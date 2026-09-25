<template>
  <section class="panel objects-panel" data-testid="object-list-panel">
    <div class="panel-header"><span>Objects</span><span class="muted">{{ filteredBodies.length }}/{{ stream.catalog.length }}</span></div>
    <div class="panel-scroll object-list" aria-label="Scene objects">
      <div v-if="!filteredBodies.length" class="empty-state">{{ stream.catalog.length ? 'No matching objects' : 'Waiting for scene data…' }}</div>
      <button
        v-for="body in filteredBodies"
        :key="String(body.idx)"
        type="button"
        class="object-row"
        :data-body-idx="String(body.idx)"
        :aria-label="`Focus ${body.id}`"
        :aria-pressed="sameBodyIndex(body.idx, workspace.focusBodyIdx)"
        :title="body.id"
        @click="workspace.setFocus(body.idx)"
      >
        <span class="object-dot" :style="{ color: groupColor(scenePalette, groupOf(body)) }" aria-hidden="true"></span>
        <span class="object-copy"><span class="object-name">{{ body.id }}</span><small>{{ groupOf(body) }}</small></span>
        <span v-if="sameBodyIndex(body.idx, workspace.referenceBodyIdx)" class="object-reference">REF</span>
      </button>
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
import { computed } from "vue";
import { scenePalette } from "../appearance";
import { groupColor } from "../domain/visualTheme";
import { useStreamStore } from "../stores/stream";
import { useWorkspaceStore } from "../stores/workspace";
import { sameBodyIndex, type BodyMetadata } from "../types/dashboard";

const stream = useStreamStore();
const workspace = useWorkspaceStore();
const filteredBodies = computed(() => {
  const query = workspace.filterText.toLocaleLowerCase();
  return stream.catalog.filter((body) => !query || body.id.toLocaleLowerCase().includes(query));
});
const focusName = computed(() => stream.catalog.find((body) => sameBodyIndex(body.idx, workspace.focusBodyIdx))?.id || "All bodies");
const referenceName = computed(() => stream.catalog.find((body) => sameBodyIndex(body.idx, workspace.referenceBodyIdx))?.id || "Inertial");
function groupOf(body: BodyMetadata): string { return String(body.group || body.tags?.group || "unknown"); }
</script>
