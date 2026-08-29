<template>
  <label class="op-field" :class="{ 'op-field--invalid': issues.length }">
    <span class="op-field__label">{{ label }} <small v-if="optional">可选</small></span>
    <select v-if="options" :value="modelValue" :aria-label="label" @change="emitValue(($event.target as HTMLSelectElement).value)">
      <option v-for="option in options" :key="typeof option === 'string' ? option : option.value" :value="typeof option === 'string' ? option : option.value">
        {{ typeof option === "string" ? option : option.label }}
      </option>
    </select>
    <input v-else :value="modelValue" :aria-label="label" :inputmode="numeric ? 'decimal' : undefined" :placeholder="placeholder" :autocomplete="autocomplete || 'off'" @input="emitValue(($event.target as HTMLInputElement).value)">
    <span v-if="hint && !issues.length" class="op-field__hint">{{ hint }}</span>
    <span v-for="issue in issues" :key="`${issue.path}:${issue.message}`" class="op-field__error">{{ issue.message }}</span>
  </label>
</template>

<script setup lang="ts">
import { computed } from "vue";
import { useOperatorConfigStore } from "../stores/config";

const props = defineProps<{
  modelValue: string;
  label: string;
  path?: string;
  hint?: string;
  placeholder?: string;
  optional?: boolean;
  numeric?: boolean;
  autocomplete?: string;
  options?: Array<string | { value: string; label: string }>;
}>();
const emit = defineEmits<{ "update:modelValue": [value: string] }>();
const store = useOperatorConfigStore();
const issues = computed(() => props.path ? store.issuesFor(props.path) : []);
const emitValue = (value: string) => emit("update:modelValue", value);
</script>
