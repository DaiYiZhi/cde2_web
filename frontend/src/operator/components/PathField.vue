<template>
  <div class="op-field" :class="{ 'op-field--invalid': issues.length }">
    <span class="op-field__label">{{ label }} <small v-if="optional">可选</small></span>
    <div class="op-input-row">
      <input :value="modelValue" :aria-label="label" autocomplete="off" :placeholder="placeholder" @input="emit('update:modelValue', ($event.target as HTMLInputElement).value)">
      <button type="button" class="op-button op-button--quiet" :disabled="picking" @click="pick">{{ picking ? "选择中…" : "浏览" }}</button>
    </div>
    <span v-for="issue in issues" :key="`${issue.path}:${issue.message}`" class="op-field__error">{{ issue.message }}</span>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import { pickFiles } from "../transport";
import { useOperatorConfigStore } from "../stores/config";

const props = withDefaults(defineProps<{
  modelValue: string;
  label: string;
  path?: string;
  kind?: "open" | "save" | "directory";
  filters?: Array<{ name: string; patterns: string[] }>;
  defaultExtension?: string;
  optional?: boolean;
  placeholder?: string;
}>(), { kind: "open" });
const emit = defineEmits<{ "update:modelValue": [value: string] }>();
const store = useOperatorConfigStore();
const picking = ref(false);
const issues = computed(() => props.path ? store.issuesFor(props.path) : []);
const pick = async () => {
  picking.value = true;
  try {
    const result = await pickFiles({ kind: props.kind, title: props.label, initialPath: props.modelValue, filters: props.filters, defaultExtension: props.defaultExtension });
    if (!result.cancelled && result.paths[0]) emit("update:modelValue", result.paths[0]);
  } finally { picking.value = false; }
};
</script>
