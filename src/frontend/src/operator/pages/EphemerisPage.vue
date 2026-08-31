<template>
  <div class="op-page" data-testid="operator-ephemeris-page">
    <div class="op-page__intro"><div><p class="op-eyebrow">SPICE PIPELINE</p><h1>星历与 Rail 构建</h1><p>下载本地 NAIF kernels，采样快照，并在 temp/ephemeris 中生成可重建的 REBOUND input 与 CDE2TRK1 Rail 候选文件。</p></div><ProcessCard process-key="ephemeris" label="Ephemeris job" short="EP" /></div>

    <SectionCard title="本地 SPICE kernels" description="BSP 可以多选；TLS 与 body config 使用单文件。" accent>
      <div class="op-form-grid">
        <PathListField v-model="draft.ephemeris.bspPaths" label="BSP / SPK files" path="ephemeris.bspPaths" :filters="[{ name: 'SPK / BSP', patterns: ['*.bsp'] }]" />
        <PathField v-model="draft.ephemeris.tlsPath" label="Leap seconds (TLS)" path="ephemeris.tlsPath" :filters="[{ name: 'Leap seconds', patterns: ['*.tls'] }]" />
        <PathField v-model="draft.ephemeris.bodyConfigPath" label="Body config" path="ephemeris.bodyConfigPath" :filters="[{ name: 'JSON', patterns: ['*.json'] }]" />
        <TagListField v-model="draft.ephemeris.downloadKernels" label="Kernel keys" path="ephemeris.downloadKernels" hint="空格或逗号分隔，例如 de440s naif0012" />
      </div>
      <template #footer>
        <button type="button" class="op-button" :disabled="Boolean(runtime.acting)" @click="run('ephemeris.downloadKernels')">下载 kernels</button>
        <button type="button" class="op-button" :disabled="Boolean(runtime.acting)" @click="run('ephemeris.listKernels')">列出可用 keys</button>
        <button type="button" class="op-button" :disabled="Boolean(runtime.acting)" @click="run('ephemeris.useDownloadKeys')">将 keys 设为 BSP</button>
      </template>
    </SectionCard>

    <SectionCard title="采样范围">
      <div class="op-form-grid op-form-grid--three">
        <TextField v-model="draft.ephemeris.epoch" label="Epoch" path="ephemeris.epoch" />
        <TextField v-model="draft.ephemeris.frame" label="Reference frame" path="ephemeris.frame" />
        <TagListField v-model="draft.ephemeris.bodies" label="Body IDs" path="ephemeris.bodies" optional hint="留空表示全部" />
        <TextField v-model="draft.ephemeris.durationDays" label="Duration (days)" path="ephemeris.durationDays" numeric />
        <TextField v-model="draft.ephemeris.sampleDtHours" label="Sample dt (hours)" path="ephemeris.sampleDtHours" numeric />
        <TextField v-model="draft.ephemeris.railsUnits" label="Rail units" path="ephemeris.railsUnits" :options="['cm', 'm', 'km']" />
        <label class="op-toggle"><input v-model="draft.ephemeris.moveToCom" type="checkbox"><span><strong>Move snapshot to COM</strong><small>只影响生成的 REBOUND snapshot</small></span></label>
      </div>
    </SectionCard>

    <SectionCard title="临时生成输出（temp/ephemeris）" description="转换结果可删除并重建；提升 Rail 后，Streamer 与 Jolt 使用 data/rails 下的标准输入。">
      <div class="op-form-grid">
        <PathField v-model="draft.ephemeris.snapshotJsonPath" label="临时 Snapshot JSON" path="ephemeris.snapshotJsonPath" kind="save" default-extension=".json" />
        <div class="op-output-block">
          <label class="op-toggle"><input v-model="draft.ephemeris.writeRebound" type="checkbox"><span><strong>生成临时 REBOUND input</strong></span></label>
          <PathField v-if="draft.ephemeris.writeRebound" v-model="draft.ephemeris.reboundOutputPath" label="临时 REBOUND output" path="ephemeris.reboundOutputPath" kind="save" default-extension=".bin" />
        </div>
        <div class="op-output-block">
          <label class="op-toggle"><input v-model="draft.ephemeris.writeRails" type="checkbox"><span><strong>生成临时 CDE2TRK1 Rail 候选</strong></span></label>
          <PathField v-if="draft.ephemeris.writeRails" v-model="draft.ephemeris.railsOutputPath" label="临时 Rail 候选" path="ephemeris.railsOutputPath" kind="save" default-extension=".trk" />
        </div>
      </div>
      <template #footer>
        <button type="button" class="op-button op-button--primary" :disabled="!config.canRun || Boolean(runtime.acting)" @click="run('ephemeris.convert')">转换星历</button>
        <button type="button" class="op-button op-button--danger" :disabled="Boolean(runtime.safetyActing) || !runtime.canStop('ephemeris')" @click="run('ephemeris.stop')">停止导入</button>
        <button type="button" class="op-button" :disabled="Boolean(runtime.acting)" @click="run('ephemeris.useReboundOutput')">采用临时 REBOUND input</button>
        <button type="button" class="op-button" :disabled="Boolean(runtime.acting)" @click="run('ephemeris.useRailsOutput')">提升生成 Rail 为标准输入</button>
      </template>
    </SectionCard>
  </div>
</template>

<script setup lang="ts">
import { storeToRefs } from "pinia";
import PathField from "../components/PathField.vue"; import PathListField from "../components/PathListField.vue"; import ProcessCard from "../components/ProcessCard.vue"; import SectionCard from "../components/SectionCard.vue"; import TagListField from "../components/TagListField.vue"; import TextField from "../components/TextField.vue";
import { useOperatorConfigStore } from "../stores/config"; import { useOperatorRuntimeStore } from "../stores/runtime"; import type { OperatorAction } from "../types";
const config = useOperatorConfigStore(); const runtime = useOperatorRuntimeStore(); const { draft } = storeToRefs(config); const run = (action: OperatorAction) => runtime.execute(action);
</script>
