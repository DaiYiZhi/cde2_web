<template>
  <input
    v-bind="$attrs"
    type="number"
    :value="draft"
    @input="handleInput"
    @focus="handleFocus"
    @blur="handleBlur"
  >
</template>

<script setup lang="ts">
import { ref, watch } from "vue";

defineOptions({ inheritAttrs: false });
const props = defineProps<{ modelValue: number; commitOnBlur?: boolean }>();
const emit = defineEmits<{
  (event: "update:modelValue", value: number): void;
  (event: "focus", value: FocusEvent): void;
  (event: "blur", value: FocusEvent): void;
}>();

const draft = ref("");
const focused = ref(false);

function displayValue(value: number): string {
  return Number.isFinite(value) ? String(value) : "";
}

function handleInput(event: Event): void {
  const input = event.target as HTMLInputElement;
  draft.value = input.value;
  if (!props.commitOnBlur && Number.isFinite(input.valueAsNumber)) emit("update:modelValue", input.valueAsNumber);
}

function handleFocus(event: FocusEvent): void {
  focused.value = true;
  emit("focus", event);
}

function handleBlur(event: FocusEvent): void {
  focused.value = false;
  const input = event.target as HTMLInputElement;
  if (Number.isFinite(input.valueAsNumber)) emit("update:modelValue", input.valueAsNumber);
  else draft.value = displayValue(props.modelValue);
  if (props.commitOnBlur) draft.value = displayValue(props.modelValue);
  emit("blur", event);
}

watch(() => props.modelValue, (value) => {
  if (!focused.value) draft.value = displayValue(value);
}, { immediate: true });
</script>
