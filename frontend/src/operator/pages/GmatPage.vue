<template>
  <div class="op-page" data-testid="operator-gmat-page">
    <div class="op-page__intro"><div><p class="op-eyebrow">MISSION ANALYSIS</p><h1>NASA GMAT</h1><p>管理本地 GMAT runtime，运行单个 console script 或独立案例的并行 batch。</p></div><ProcessCard process-key="gmat" label="GMAT job" short="GM" /></div>

    <SectionCard title="必需的本地 Runtime" description="默认安装在 third_party/gmat/R2026a；目录不提交到 Git。" accent>
      <div class="op-form-grid">
        <PathField v-model="draft.gmat.rootPath" label="GMAT root" path="gmat.rootPath" kind="directory" />
        <TextField v-model="draft.gmat.version" label="GMAT version" path="gmat.version" />
        <PathField v-model="draft.gmat.exePath" label="GMAT.exe" path="gmat.exePath" :filters="exeFilter" />
        <PathField v-model="draft.gmat.consolePath" label="GmatConsole.exe" path="gmat.consolePath" :filters="exeFilter" />
        <PathField v-model="draft.gmat.scriptPath" label="Console script" path="gmat.scriptPath" :filters="scriptFilter" optional />
      </div>
      <template #footer>
        <button type="button" class="op-button" @click="applyRootExecutables">按目录更新可执行文件</button>
        <button type="button" class="op-button" :disabled="Boolean(runtime.acting)" @click="run('gmat.validate')">验证 Runtime</button>
        <button type="button" class="op-button" :disabled="Boolean(runtime.acting)" @click="run('gmat.download')">下载 / 安装</button>
        <button type="button" class="op-button op-button--primary" :disabled="!config.canRun || Boolean(runtime.acting)" @click="run('gmat.startGui')">启动 GMAT GUI</button>
        <button type="button" class="op-button" :disabled="!config.canRun || Boolean(runtime.acting)" @click="run('gmat.startConsole')">运行 Console</button>
      </template>
    </SectionCard>

    <SectionCard title="并行 GMAT Batch" description="为参数扫描、Monte Carlo、launch-window sweeps 等独立脚本分配进程。">
      <div class="op-form-grid">
        <PathListField v-model="draft.gmat.batchScripts" label="GMAT scripts" path="gmat.batchScripts" :filters="scriptFilter" />
        <PathListField v-model="draft.gmat.batchListPaths" label="Script list files" path="gmat.batchListPaths" :filters="[{ name: 'Text list', patterns: ['*.txt'] }]" optional />
        <TextField v-model="draft.gmat.batchWorkers" label="Workers" path="gmat.batchWorkers" numeric />
        <TextField v-model="draft.gmat.batchTimeout" label="Timeout (s)" path="gmat.batchTimeout" hint="0 表示不限制" numeric />
        <PathField v-model="draft.gmat.batchOutputPath" label="Batch output directory" path="gmat.batchOutputPath" kind="directory" />
      </div>
      <template #footer>
        <button type="button" class="op-button op-button--primary" :disabled="!config.canRun || Boolean(runtime.acting)" @click="run('gmat.startBatch')">运行并行 Batch</button>
        <button type="button" class="op-button op-button--danger" :disabled="Boolean(runtime.safetyActing) || !runtime.canStop('gmat')" @click="run('gmat.stop')">停止 GMAT</button>
        <button type="button" class="op-button" :disabled="Boolean(runtime.acting)" @click="run('gmat.openFolder')">打开 GMAT 目录</button>
        <button type="button" class="op-button" :disabled="Boolean(runtime.acting)" @click="run('gmat.openBatchOutput')">打开 Batch 输出</button>
      </template>
    </SectionCard>
  </div>
</template>

<script setup lang="ts">
import { watch } from "vue";
import { storeToRefs } from "pinia";
import PathField from "../components/PathField.vue"; import PathListField from "../components/PathListField.vue"; import ProcessCard from "../components/ProcessCard.vue"; import SectionCard from "../components/SectionCard.vue"; import TextField from "../components/TextField.vue";
import { useOperatorConfigStore } from "../stores/config"; import { useOperatorRuntimeStore } from "../stores/runtime"; import type { OperatorAction } from "../types";
const config = useOperatorConfigStore(); const runtime = useOperatorRuntimeStore(); const { draft } = storeToRefs(config);
const exeFilter = [{ name: "Executable", patterns: ["*.exe"] }]; const scriptFilter = [{ name: "GMAT script", patterns: ["*.script"] }];
const run = (action: OperatorAction) => runtime.execute(action);
const executablePath = (root: string, name: string) => {
  const trimmed = root.trim().replace(/[\\/]+$/, "");
  if (!trimmed) return "";
  const separator = trimmed.includes("\\") && !trimmed.includes("/") ? "\\" : "/";
  return `${trimmed}${separator}bin${separator}${name}`;
};
const comparablePath = (value: string) => value.replace(/\\/g, "/").replace(/\/+$/, "").toLocaleLowerCase();
const applyRootExecutables = () => {
  draft.value.gmat.exePath = executablePath(draft.value.gmat.rootPath, "GMAT.exe");
  draft.value.gmat.consolePath = executablePath(draft.value.gmat.rootPath, "GmatConsole.exe");
};
watch(() => draft.value.gmat.rootPath, (next, previous) => {
  const previousExe = executablePath(previous || "", "GMAT.exe");
  const previousConsole = executablePath(previous || "", "GmatConsole.exe");
  if (!draft.value.gmat.exePath || comparablePath(draft.value.gmat.exePath) === comparablePath(previousExe)) {
    draft.value.gmat.exePath = executablePath(next, "GMAT.exe");
  }
  if (!draft.value.gmat.consolePath || comparablePath(draft.value.gmat.consolePath) === comparablePath(previousConsole)) {
    draft.value.gmat.consolePath = executablePath(next, "GmatConsole.exe");
  }
});
</script>
