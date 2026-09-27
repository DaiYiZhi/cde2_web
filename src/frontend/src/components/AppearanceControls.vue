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
        v-liquid-glass="{ chrome: true }"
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
          <span>Frost <output>{{ appearance.glassBlur }} px</output></span>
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
        <label class="glass-popover__row">
          <span>Corner radius <output>{{ appearance.glassRadius }} px</output></span>
          <input
            type="range"
            data-testid="glass-radius"
            :min="GLASS_RADIUS_RANGE.min"
            :max="GLASS_RADIUS_RANGE.max"
            :value="appearance.glassRadius"
            @input="setGlassRadius(numberFrom($event))"
          >
        </label>
        <label class="glass-popover__row">
          <span>Edge lines <output>{{ appearance.glassEdge }}%</output></span>
          <input
            type="range"
            data-testid="glass-edge"
            :min="GLASS_EDGE_RANGE.min"
            :max="GLASS_EDGE_RANGE.max"
            :value="appearance.glassEdge"
            @input="setGlassEdge(numberFrom($event))"
          >
        </label>
        <template v-if="refractionSupported">
          <label class="glass-popover__check">
            <input
              type="checkbox"
              data-testid="glass-refraction"
              :disabled="appearance.transparency === 'reduced'"
              :checked="appearance.refraction === 'on'"
              @change="setRefraction(($event.target as HTMLInputElement).checked ? 'on' : 'off')"
            >
            <span>Refraction <small>bends and color-splits the scene behind the glass</small></span>
          </label>
          <div class="glass-popover__modes" role="group" aria-label="Refraction lens" data-testid="glass-mode">
            <button
              v-for="mode in modes"
              :key="mode.value"
              type="button"
              :title="mode.title"
              :aria-pressed="appearance.glassMode === mode.value"
              :disabled="!refractionEditable"
              @click="setGlassMode(mode.value)"
            >{{ mode.label }}</button>
          </div>
          <template v-if="appearance.glassMode === 'rim'">
            <label class="glass-popover__row">
              <span>Bevel width <output>{{ appearance.glassBevel }} px</output></span>
              <input
                type="range"
                data-testid="glass-bevel"
                :min="GLASS_BEVEL_RANGE.min"
                :max="GLASS_BEVEL_RANGE.max"
                :disabled="!refractionEditable"
                :value="appearance.glassBevel"
                @input="setGlassBevel(numberFrom($event))"
              >
            </label>
            <label class="glass-popover__row">
              <span>Edge curvature <output>{{ appearance.glassCurvature }}%</output></span>
              <input
                type="range"
                data-testid="glass-curvature"
                :min="GLASS_CURVATURE_RANGE.min"
                :max="GLASS_CURVATURE_RANGE.max"
                :disabled="!refractionEditable"
                :value="appearance.glassCurvature"
                @input="setGlassCurvature(numberFrom($event))"
              >
            </label>
          </template>
          <label class="glass-popover__row">
            <span>Strength <output>{{ appearance.glassRefraction }}</output></span>
            <input
              type="range"
              data-testid="glass-refraction-scale"
              :min="GLASS_REFRACTION_RANGE.min"
              :max="GLASS_REFRACTION_RANGE.max"
              :disabled="!refractionEditable"
              :value="appearance.glassRefraction"
              @input="setGlassRefraction(numberFrom($event))"
            >
          </label>
          <label class="glass-popover__row">
            <span>Chromatic aberration <output>{{ appearance.glassAberration }}</output></span>
            <input
              type="range"
              data-testid="glass-aberration"
              :min="GLASS_ABERRATION_RANGE.min"
              :max="GLASS_ABERRATION_RANGE.max"
              :disabled="!refractionEditable"
              :value="appearance.glassAberration"
              @input="setGlassAberration(numberFrom($event))"
            >
          </label>
          <label class="glass-popover__check">
            <input
              type="checkbox"
              data-testid="glass-panel-aberration"
              :disabled="!refractionEditable"
              :checked="appearance.panelAberration"
              @change="setPanelAberration(($event.target as HTMLInputElement).checked)"
            >
            <span>Color split on panels too <small>the dock, HUD and menus always split; large panels cost about twice as much</small></span>
          </label>
          <div class="glass-popover__row">
            <span>Quality</span>
            <div class="glass-popover__modes" role="group" aria-label="Glass quality" data-testid="glass-quality">
              <button
                v-for="option in qualities"
                :key="option.value"
                type="button"
                :title="option.title"
                :aria-pressed="appearance.glassQuality === option.value"
                :disabled="!refractionEditable"
                @click="setGlassQuality(option.value)"
              >{{ option.label }}</button>
            </div>
          </div>
          <p v-if="appearance.glassQuality === 'auto' && glassQualityState.autoLevel !== 'full'" class="glass-popover__note" data-testid="glass-quality-auto-note">
            {{ autoQualityNote }}
          </p>
        </template>
        <label class="glass-popover__row">
          <span>Elasticity <output>{{ appearance.glassElasticity }}%</output></span>
          <input
            type="range"
            data-testid="glass-elasticity"
            :min="GLASS_ELASTICITY_RANGE.min"
            :max="GLASS_ELASTICITY_RANGE.max"
            :disabled="appearance.transparency === 'reduced'"
            :value="appearance.glassElasticity"
            @input="setGlassElasticity(numberFrom($event))"
          >
        </label>
        <p v-if="appearance.transparency === 'reduced'" class="glass-popover__note">Solid is on — turn it off to see through the glass.</p>
        <p v-else-if="!refractionSupported" class="glass-popover__note">Refraction needs a Chromium browser (Chrome or Edge).</p>
        <div class="glass-popover__actions"><button type="button" @click="resetGlass">Reset glass</button></div>
        <slot />
      </div>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref } from "vue";
import {
  GLASS_ABERRATION_RANGE,
  GLASS_BEVEL_RANGE,
  GLASS_CURVATURE_RANGE,
  GLASS_EDGE_RANGE,
  GLASS_RADIUS_RANGE,
  GLASS_BLUR_RANGE,
  GLASS_ELASTICITY_RANGE,
  GLASS_OPACITY_RANGE,
  GLASS_REFRACTION_RANGE,
  appearance,
  refractionSupported,
  resetGlass,
  setGlassAberration,
  setGlassBevel,
  setGlassCurvature,
  setGlassEdge,
  setGlassRadius,
  setGlassBlur,
  setGlassElasticity,
  setGlassMode,
  setGlassOpacity,
  setPanelAberration,
  setGlassQuality,
  setGlassRefraction,
  setRefraction,
  setTheme,
  setTransparency,
  type GlassMode,
  type GlassQuality,
  type ThemeName,
} from "../appearance";
import { glassQualityState, vLiquidGlass } from "../domain/liquidGlass";

const themes: Array<{ value: ThemeName; label: string }> = [
  { value: "dark", label: "Dark" },
  { value: "light", label: "Light" },
];
const modes: Array<{ value: GlassMode; label: string; title: string }> = [
  { value: "rim", label: "Bevel", title: "Bend only in a bevel along the rounded edge, with adjustable width and curvature; flat glass inside" },
  { value: "standard", label: "Lens", title: "Magnifying lens across the whole surface (liquid-glass-react standard)" },
  { value: "polar", label: "Polar", title: "Radial lens (liquid-glass-react polar)" },
  { value: "prominent", label: "Bold", title: "Strong, uneven lens (liquid-glass-react prominent)" },
];
const qualities: Array<{ value: GlassQuality; label: string; title: string }> = [
  { value: "auto", label: "Auto", title: "Full refraction, lowered automatically if it slows the scene" },
  { value: "full", label: "Full", title: "Refract on every glass surface" },
  { value: "chrome", label: "Chrome", title: "Refract on the dock, HUD and menus; panels keep frost" },
  { value: "frost", label: "Frost", title: "Frost and rims only, no refraction" },
];
const autoQualityNote = computed(() => {
  if (glassQualityState.softwareRenderer && !glassQualityState.lastSlowFrameMs) {
    return "Refraction is off: this browser renders WebGL in software (no GPU). Choose Full or Chrome to turn it on.";
  }
  const where = glassQualityState.autoLevel === "chrome" ? "Panels keep frost; the dock, HUD and menus still refract." : "Refraction is off.";
  return `Lowered automatically: scene frames took ${Math.round(glassQualityState.lastSlowFrameMs)} ms. ${where}`;
});
const refractionEditable = computed(() => appearance.transparency !== "reduced" && appearance.refraction === "on");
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
  width: 272px;
  max-height: calc(100dvh - 72px);
  overflow: auto;
  overscroll-behavior: contain;
  padding: 12px 14px;
  border-radius: var(--radius-panel);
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

.glass-popover__modes {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--cde-line);
  border-radius: var(--radius-pill);
  background: var(--cde-inset);
}

.glass-popover__modes button {
  padding: 0 6px;
}

.glass-popover__modes button:disabled {
  cursor: not-allowed;
  opacity: 0.5;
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
