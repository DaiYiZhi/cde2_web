<template>
  <section v-liquid-glass class="op-card" :class="{ 'op-card--accent': accent }">
    <header class="op-card__header">
      <div>
        <p v-if="eyebrow" class="op-eyebrow">{{ eyebrow }}</p>
        <h2>{{ title }}</h2>
        <p v-if="description" class="op-card__description">{{ description }}</p>
      </div>
      <slot name="header" />
    </header>
    <div class="op-card__body"><slot /></div>
    <footer v-if="$slots.footer" class="op-card__footer"><slot name="footer" /></footer>
  </section>
</template>

<script setup lang="ts">
import { vLiquidGlass } from "../../domain/liquidGlass";
defineProps<{ title: string; description?: string; eyebrow?: string; accent?: boolean }>();
</script>
