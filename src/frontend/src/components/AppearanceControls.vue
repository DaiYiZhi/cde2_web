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
    <button
      ref="trigger"
      type="button"
      class="appearance-solid"
      data-testid="glass-settings-toggle"
      title="Glass opacity, blur and layout"
      :aria-expanded="open"
      aria-haspopup="dialog"
      @click="toggle"
    >Glass</button>
    <Teleport to="body">
      <div
        v-if="open"
        ref="popover"
        class="glass-popover glass-surface"
        role="dialog"
        aria-label="Glass settings"
        data-testid="glass-settings"
        :style="position"
        @keydown.escape="close"
      >
        <label class="glass-popover__row">
          <span>Opacity <output>{{ appearance.glassOpacity }}%</output></span>
          <input
            type="range"
            data-testid="glass-opacity"
            :min="GLASS_OPACITY_RANGE.min"
            :max="GLASS_OPACITY_RANGE.max"
            :disabled="appearance.transparency === 'reduced'"
            :value="appearance.glassOpacity"
            @input="setGlassOpacity(numberFrom($event))"
          >
        </label>
        <label class="glass-popover__row">
          <span>Blur <output>{{ appearance.glassBlur }} px</output></span>
          <input
            type="range"
            data-testid="glass-blur"
            :min="GLASS_BLUR_RANGE.min"
            :max="GLASS_BLUR_RANGE.max"
            :disabled="appearance.transparency === 'reduced'"
            :value="appearance.glassBlur"
            @input="setGlassBlur(numberFrom($event))"
          >
        </label>
        <label v-if="refractionSupported" class="glass-popover__check">
          <input
            type="checkbox"
            data-testid="glass-refraction"
            :disabled="appearance.transparency === 'reduced'"
            :checked="appearance.refraction === 'on'"
            @change="setRefraction(($event.target as HTMLInputElement).checked ? 'on' : 'off')"
          >
          <span>Edge refraction <small>bends the scene at panel rims</small></span>
        </label>
        <p v-if="appearance.transparency === 'reduced'" class="glass-popover__note">Solid is on — turn it off to see through the glass.</p>
        <div class="glass-popover__actions"><button type="button" @click="resetGlass">Reset glass</button></div>
        <slot />
      </div>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref } from "vue";
import {
  GLASS_BLUR_RANGE,
  GLASS_OPACITY_RANGE,
  appearance,
  refractionSupported,
  resetGlass,
  setGlassBlur,
  setGlassOpacity,
  setRefraction,
  setTheme,
  setTransparency,
  type ThemeName,
} from "../appearance";

const themes: Array<{ value: ThemeName; label: string }> = [
  { value: "dark", label: "Dark" },
  { value: "light", label: "Light" },
];
const open = ref(false);
const trigger = ref<HTMLButtonElement | null>(null);
const popover = ref<HTMLElement | null>(null);
const position = ref<Record<string, string>>({});

function numberFrom(event: Event): number {
  return (event.target as HTMLInputElement).valueAsNumber;
}

// The toolbar scrolls, so the popover lives in <body> and is placed from the trigger.
function place(): void {
  const bounds = trigger.value?.getBoundingClientRect();
  if (!bounds) return;
  position.value = {
    top: `${Math.round(bounds.bottom + 8)}px`,
    right: `${Math.max(8, Math.round(window.innerWidth - bounds.right))}px`,
  };
}

function onOutside(event: PointerEvent): void {
  const target = event.target as Node;
  if (popover.value?.contains(target) || trigger.value?.contains(target)) return;
  close();
}

function close(): void {
  if (!open.value) return;
  open.value = false;
  document.removeEventListener("pointerdown", onOutside, true);
  window.removeEventListener("resize", place);
}

async function toggle(): Promise<void> {
  if (open.value) {
    close();
    return;
  }
  place();
  open.value = true;
  document.addEventListener("pointerdown", onOutside, true);
  window.addEventListener("resize", place);
  await nextTick();
  popover.value?.querySelector<HTMLInputElement>("input")?.focus();
}

onBeforeUnmount(close);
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

button[aria-pressed="true"],
button[aria-expanded="true"] {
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

.glass-popover {
  position: fixed;
  z-index: 1100;
  display: grid;
  gap: 10px;
  width: 260px;
  padding: 12px 14px;
  border-radius: 16px;
  color: var(--cde-text);
  font-family: var(--cde-font-sans);
  font-size: 12px;
}

.glass-popover__row {
  display: grid;
  gap: 4px;
}

.glass-popover__row > span {
  display: flex;
  justify-content: space-between;
  color: var(--cde-muted);
}

.glass-popover__row output {
  color: var(--cde-text);
  font-family: var(--cde-font-mono);
  font-variant-numeric: tabular-nums;
}

.glass-popover input[type="range"] {
  width: 100%;
  accent-color: var(--cde-accent);
}

.glass-popover__note {
  margin: 0;
  color: var(--cde-muted);
  font-size: 11px;
}

.glass-popover__check {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  cursor: pointer;
}

.glass-popover__check input {
  margin: 2px 0 0;
  accent-color: var(--cde-accent);
}

.glass-popover__check small {
  display: block;
  color: var(--cde-muted);
  font-size: 11px;
}

.glass-popover__actions {
  display: flex;
  justify-content: flex-end;
}

.glass-popover__actions button,
.glass-popover :slotted(button) {
  height: 26px;
  border-color: var(--cde-line);
  background: var(--cde-control);
  color: var(--cde-text);
}
</style>
