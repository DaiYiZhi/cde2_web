<template>
  <section class="panel events-panel">
    <div class="panel-header"><span>Events</span><span class="muted">{{ events.events.length }}/500</span></div>
    <div ref="log" class="event-log" aria-live="polite">
      <div v-for="event in events.recentEvents" :key="event.id" class="event-row" :data-event-id="event.id" :data-ok="event.ok">
        <span class="event-label">{{ event.label }}</span>
        <span class="event-detail" :title="event.detail">{{ event.detail }}</span>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { nextTick, ref, watch } from "vue";
import { useEventsStore } from "../stores/events";

const events = useEventsStore();
const log = ref<HTMLElement | null>(null);
watch(() => events.recentEvents.at(-1)?.id, async () => {
  await nextTick();
  if (log.value) log.value.scrollTop = log.value.scrollHeight;
});
</script>
