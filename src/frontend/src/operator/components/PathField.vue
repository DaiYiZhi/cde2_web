<template>
  <div class="op-field" :class="{ 'op-field--invalid': issues.length || pickerError }">
    <span class="op-field__label">{{ label }} <small v-if="optional">可选</small></span>
    <div class="op-input-row">
      <input :value="modelValue" :aria-label="label" autocomplete="off" :placeholder="placeholder" @input="emit('update:modelValue', ($event.target as HTMLInputElement).value)">
      <button v-if="canPick" type="button" class="op-button op-button--quiet" :disabled="picking" @click="pick">{{ picking ? "选择中…" : "浏览" }}</button>
    </div>
    <span v-if="!canPick" class="op-field__hint">{{ pickerHint }}</span>
    <span v-if="pickerError" class="op-field__error">{{ pickerError }}</span>
    <span v-for="issue in issues" :key="`${issue.path}:${issue.message}`" class="op-field__error">{{ issue.message }}</span>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import { pickFiles } from "../transport";
import { useOperatorConfigStore } from "../stores/config";
import { useOperatorRuntimeStore } from "../stores/runtime";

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
const runtime = useOperatorRuntimeStore();
const picking = ref(false);
const pickerError = ref("");
const issues = computed(() => props.path ? store.issuesFor(props.path) : []);
const canPick = computed(() => runtime.capabilities.filePicker.available);
const pickerHint = computed(() => {
  if (runtime.platform.pathStyle === "posix") {
    const pathGuidance = "推荐使用 third_party/...、temp/...、data/... 等逻辑路径；也接受绝对 WSL POSIX 路径。";
    return runtime.capabilities.filePicker.reason ? `${runtime.capabilities.filePicker.reason} ${pathGuidance}` : pathGuidance;
  }
  return runtime.capabilities.filePicker.reason || "请手工输入路径。";
});
const pick = async () => {
  if (!canPick.value) return;
  picking.value = true;
  pickerError.value = "";
  try {
    const result = await pickFiles({ kind: props.kind, title: props.label, initialPath: props.modelValue, filters: props.filters, defaultExtension: props.defaultExtension });
    if (!result.cancelled && result.paths[0]) emit("update:modelValue", result.paths[0]);
  } catch (error) {
    pickerError.value = error instanceof Error ? error.message : String(error);
  } finally { picking.value = false; }
};
</script>
