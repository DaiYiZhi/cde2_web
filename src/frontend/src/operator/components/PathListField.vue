<template>
  <div class="op-field op-field--wide" :class="{ 'op-field--invalid': issues.length || pickerError }">
    <span class="op-field__label">{{ label }} <small v-if="optional">可选</small></span>
    <div v-if="modelValue.length" class="op-path-list">
      <div v-for="(pathValue, index) in modelValue" :key="`${pathValue}:${index}`" class="op-path-item">
        <input :value="pathValue" :aria-label="`${label} ${index + 1}`" @input="replace(index, ($event.target as HTMLInputElement).value)">
        <button type="button" class="op-icon-button" :aria-label="`移除 ${pathValue}`" title="移除" @click="remove(index)">×</button>
      </div>
    </div>
    <p v-else class="op-empty">尚未选择文件</p>
    <div class="op-inline-actions">
      <button v-if="canPick" type="button" class="op-button op-button--quiet" :disabled="picking" @click="pick">{{ picking ? "选择中…" : multiple ? "选择文件" : "选择" }}</button>
      <button type="button" class="op-button op-button--quiet" @click="addBlank">手工添加</button>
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
  modelValue: string[];
  label: string;
  path?: string;
  filters?: Array<{ name: string; patterns: string[] }>;
  optional?: boolean;
  multiple?: boolean;
}>(), { multiple: true });
const emit = defineEmits<{ "update:modelValue": [value: string[]] }>();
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
const replace = (index: number, value: string) => {
  const next = [...props.modelValue]; next[index] = value; emit("update:modelValue", next);
};
const remove = (index: number) => emit("update:modelValue", props.modelValue.filter((_, itemIndex) => itemIndex !== index));
const addBlank = () => emit("update:modelValue", [...props.modelValue, ""]);
const pick = async () => {
  if (!canPick.value) return;
  picking.value = true;
  pickerError.value = "";
  try {
    const result = await pickFiles({ kind: props.multiple ? "openMultiple" : "open", title: props.label, filters: props.filters });
    if (!result.cancelled && result.paths.length) emit("update:modelValue", props.multiple ? [...props.modelValue, ...result.paths.filter((path) => !props.modelValue.includes(path))] : [result.paths[0]!]);
  } catch (error) {
    pickerError.value = error instanceof Error ? error.message : String(error);
  } finally { picking.value = false; }
};
</script>
