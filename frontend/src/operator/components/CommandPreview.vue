<template>
  <aside class="op-preview" data-testid="operator-preview">
    <header class="op-preview__header">
      <div>
        <p class="op-eyebrow">只读 · 当前草稿</p>
        <h2>命令预览</h2>
      </div>
      <span class="op-status-dot" :data-state="status">{{ statusLabel }}</span>
    </header>
    <div v-if="commands.length" class="op-preview__commands">
      <article v-for="command in commands" :key="command.kind" class="op-command">
        <div class="op-command__heading">
          <strong>{{ labelFor(command.kind) }}</strong>
          <button type="button" class="op-link-button" @click="copy(command.display)">{{ copied === command.kind ? "已复制" : "复制" }}</button>
        </div>
        <code v-if="command.cwd" class="op-command__cwd">cwd · {{ command.cwd }}</code>
        <pre tabindex="0">{{ command.display }}</pre>
      </article>
    </div>
    <p v-else-if="config.previewing" class="op-preview__empty">正在生成命令…</p>
    <p v-else class="op-preview__empty">当前页面没有可预览的命令。</p>
    <div v-if="config.preview.issues.length" class="op-issue-summary" role="status">
      <strong>{{ config.preview.issues.length }} 个配置问题</strong>
      <ul><li v-for="issue in config.preview.issues.slice(0, 6)" :key="`${issue.path}:${issue.message}`"><code>{{ issue.path }}</code> {{ issue.message }}</li></ul>
    </div>
  </aside>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import { useOperatorConfigStore } from "../stores/config";

const props = defineProps<{ kinds: string[] }>();
const config = useOperatorConfigStore();
const copied = ref("");
const commands = computed(() => config.preview.commands.filter((command) => props.kinds.some((kind) => command.kind === kind || command.kind.startsWith(`${kind}.`) || command.kind.startsWith(`${kind}-`) || command.kind.includes(kind))));
const status = computed(() => config.previewing ? "starting" : config.preview.issues.length ? "failed" : config.dirty ? "ready" : "running");
const statusLabel = computed(() => config.previewing ? "更新中" : config.preview.issues.length ? "需修正" : config.dirty ? "未保存" : "已同步");
const labelFor = (kind: string) => kind.replace(/[._-]/g, " · ");
const copy = async (value: string) => {
  await navigator.clipboard.writeText(value);
  copied.value = config.preview.commands.find((item) => item.display === value)?.kind || "";
  window.setTimeout(() => { copied.value = ""; }, 1_200);
};
</script>
