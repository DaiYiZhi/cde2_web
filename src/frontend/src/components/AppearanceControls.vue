<template>
  <div class="appearance-controls" role="group" aria-label="Appearance">
    <div class="appearance-segment" data-testid="theme-toggle">
      <button
        v-for="option in themes"
        :key="option.value"
        type="button"
        :aria-pressed="appearance.theme === option.value"
        @click="setTheme(option.value)"
      >{{ option.label }}</button>
    </div>
    <button
      type="button"
      class="appearance-solid"
      data-testid="transparency-toggle"
      title="Reduce transparency: use solid surfaces instead of glass"
      :aria-pressed="appearance.transparency === 'reduced'"
      @click="setTransparency(appearance.transparency === 'reduced' ? 'normal' : 'reduced')"
    >Solid</button>
  </div>
</template>

<script setup lang="ts">
import { appearance, setTheme, setTransparency, type ThemeName } from "../appearance";

const themes: Array<{ value: ThemeName; label: string }> = [
  { value: "dark", label: "Dark" },
  { value: "light", label: "Light" },
];
</script>

<style scoped>
.appearance-controls {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 6px;
}

.appearance-segment {
  display: inline-flex;
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--cde-line);
  border-radius: var(--radius-pill);
  background: var(--cde-inset);
}

button {
  min-height: 24px;
  height: 24px;
  padding: 0 10px;
  border: 1px solid transparent;
  border-radius: var(--radius-pill);
  background: transparent;
  color: var(--cde-muted);
  font-size: 11px;
  box-shadow: none;
  cursor: pointer;
}

button:hover {
  color: var(--cde-text);
}

button[aria-pressed="true"] {
  border-color: transparent;
  background: var(--cde-control-active);
  color: var(--cde-accent-strong);
  box-shadow: inset 0 1px 0 var(--glass-highlight);
}

.appearance-solid {
  height: 28px;
  border-color: var(--cde-line);
  background: var(--cde-control);
}
</style>
