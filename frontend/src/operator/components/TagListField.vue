<template>
  <label class="op-field op-field--wide" :class="{ 'op-field--invalid': issues.length }">
    <span class="op-field__label">{{ label }} <small v-if="optional">可选</small></span>
    <input :value="modelValue.join(separator)" :aria-label="label" autocomplete="off" :placeholder="placeholder" @input="update(($event.target as HTMLInputElement).value)">
    <span v-if="hint && !issues.length" class="op-field__hint">{{ hint }}</span>
    <span v-for="issue in issues" :key="`${issue.path}:${issue.message}`" class="op-field__error">{{ issue.message }}</span>
  </label>
</template>

<script setup lang="ts">
import { computed } from "vue";
import { useOperatorConfigStore } from "../stores/config";
const props = withDefaults(defineProps<{ modelValue: string[]; label: string; path?: string; hint?: string; placeholder?: string; separator?: string; optional?: boolean }>(), { separator: ", " });
const emit = defineEmits<{ "update:modelValue": [value: string[]] }>();
const store = useOperatorConfigStore();
const issues = computed(() => props.path ? store.issuesFor(props.path) : []);
const update = (value: string) => emit("update:modelValue", value.split(/[;,\s]+/).map((item) => item.trim()).filter(Boolean));
</script>
