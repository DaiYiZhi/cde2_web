<template>
  <label class="field"><span>Map symbol</span>
    <select :value="visual.icon_size_px == null ? 'model' : 'icon'" @change="setSymbol">
      <option value="model">Scale model</option><option value="icon">Fixed-size icon</option>
    </select>
  </label>
  <label v-if="visual.icon_size_px != null" class="field"><span>Icon size (px)</span>
    <NumericInput :model-value="visual.icon_size_px" min="4" max="96" step="1" @update:model-value="setSize"
      @blur="($event.target as HTMLInputElement).value = String(visual.icon_size_px)" />
  </label>
  <template v-for="field in colorFields" :key="field.key">
    <label class="field"><span>{{ field.label }}</span>
      <select :value="visual[field.key] ? 'custom' : 'group'" @change="setColorMode(field.key, $event)">
        <option value="group">Group color</option><option value="custom">Custom color</option>
      </select>
    </label>
    <label v-if="visual[field.key]" class="field"><span>{{ field.picker }}</span>
      <input type="color" :value="visual[field.key]" @input="setColor(field.key, $event)">
    </label>
  </template>
</template>

<script setup lang="ts">
import { scenePalette } from "../appearance";
import { groupColor } from "../domain/visualTheme";
import type { VisualMetadata } from "../types/dashboard";
import NumericInput from "./NumericInput.vue";

const visual = defineModel<VisualMetadata>({ required: true });
const props = defineProps<{ group: string }>();
const colorFields = [
  { key: "geometry_color", label: "Geometry color", picker: "Body color" },
  { key: "orbit_color", label: "Orbit color", picker: "Trail color" },
] as const;
type ColorKey = typeof colorFields[number]["key"];

function setSymbol(event: Event): void {
  const next = { ...visual.value };
  if ((event.target as HTMLSelectElement).value === "icon") next.icon_size_px = 18;
  else delete next.icon_size_px;
  visual.value = next;
}

function setSize(size: number): void {
  visual.value = { ...visual.value, icon_size_px: Math.max(4, Math.min(96, size)) };
}

function setColorMode(key: ColorKey, event: Event): void {
  const next = { ...visual.value };
  if ((event.target as HTMLSelectElement).value === "custom") next[key] = groupColor(scenePalette.value, props.group);
  else delete next[key];
  visual.value = next;
}

function setColor(key: ColorKey, event: Event): void {
  visual.value = { ...visual.value, [key]: (event.target as HTMLInputElement).value };
}
</script>
