<template>
  <div class="op-page" data-testid="operator-ephemeris-page">
    <div class="op-page__intro"><div><p class="op-eyebrow">SPICE PIPELINE</p><h1>星历与 Rail 构建</h1><p>从只读的本地 NAIF kernels 采样快照，并在 TempRoot 中生成可重建的 REBOUND input 与 Rail 候选文件。</p></div><ProcessCard process-key="ephemeris" label="Ephemeris job" short="EP" /></div>

    <div class="op-notice" data-testid="ephemeris-root-boundary">
      <strong>三类路径各自独立</strong>
      <span>third_party/ephemeris/... → EphemerisRoot（原始只读 kernels）；temp/ephemeris/... → TempRoot（可重建生成物）；data/rails/... → DataRoot（仅显式提升 Rail 时持久写入）。build 不会把 raw kernel 复制到 DataRoot。</span>
    </div>

    <SectionCard title="原始 SPICE kernels（EphemerisRoot）" description="推荐使用 third_party/ephemeris/kernels/... 逻辑路径；BSP 可以多选，TLS 与 body config 使用单文件。" accent>
      <div class="op-form-grid">
        <PathListField v-model="draft.ephemeris.bspPaths" label="BSP / SPK files" path="ephemeris.bspPaths" :filters="[{ name: 'SPK / BSP', patterns: ['*.bsp'] }]" />
        <PathField v-model="draft.ephemeris.tlsPath" label="Leap seconds (TLS)" path="ephemeris.tlsPath" :filters="[{ name: 'Leap seconds', patterns: ['*.tls'] }]" />
        <PathField v-model="draft.ephemeris.bodyConfigPath" label="Body config" path="ephemeris.bodyConfigPath" :filters="[{ name: 'JSON', patterns: ['*.json'] }]" />
        <TagListField v-model="draft.ephemeris.downloadKernels" label="Kernel keys" path="ephemeris.downloadKernels" hint="空格或逗号分隔，例如 de440s naif0012" />
      </div>
      <template #footer>
        <button type="button" class="op-button" :disabled="Boolean(runtime.acting)" @click="run('ephemeris.downloadKernels')">下载 kernels</button>
        <button type="button" class="op-button" :disabled="Boolean(runtime.acting)" @click="run('ephemeris.listKernels')">列出可用 keys</button>
        <button type="button" class="op-button" :disabled="Boolean(runtime.acting)" @click="run('ephemeris.useDownloadKeys')">将 keys 设为转换输入</button>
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
        <TextField v-model="draft.ephemeris.railInterpolation" label="Rail 插值" path="ephemeris.railInterpolation" :options="['hermite-v1', 'linear-v1']" hint="建议 Hermite + 120 秒节点。生成后须停止使用该 Rail 的进程再显式采用；现有文件按其自身策略读取。" />
        <label class="op-toggle"><input v-model="draft.ephemeris.moveToCom" type="checkbox"><span><strong>Move snapshot to COM</strong><small>只影响生成的 REBOUND snapshot</small></span></label>
      </div>
      <template #footer>
        <button type="button" class="op-button" @click="useAccuracyPreset">使用 120 秒 Hermite 参数</button>
        <span>只调整生成参数；28 天体全年文件约 337 MiB。其他天体、时间范围仍需独立验证。</span>
      </template>
    </SectionCard>

    <SectionCard title="临时生成输出（temp/ephemeris）" description="转换结果位于 TempRoot，可删除并重建。采用临时 REBOUND input 只更新当前输入路径，不会复制到 DataRoot；只有显式提升 Rail 才会写入 data/rails。">
      <div class="op-form-grid">
        <PathField v-model="draft.ephemeris.snapshotJsonPath" label="临时 Snapshot JSON" path="ephemeris.snapshotJsonPath" kind="save" default-extension=".json" />
        <div class="op-output-block">
          <label class="op-toggle"><input v-model="draft.ephemeris.writeRebound" type="checkbox"><span><strong>生成临时 REBOUND input</strong></span></label>
          <PathField v-if="draft.ephemeris.writeRebound" v-model="draft.ephemeris.reboundOutputPath" label="临时 REBOUND output" path="ephemeris.reboundOutputPath" kind="save" default-extension=".bin" />
        </div>
        <div class="op-output-block">
          <label class="op-toggle"><input v-model="draft.ephemeris.writeRails" type="checkbox"><span><strong>生成临时 Rail 候选</strong></span></label>
          <PathField v-if="draft.ephemeris.writeRails" v-model="draft.ephemeris.railsOutputPath" label="临时 Rail 候选" path="ephemeris.railsOutputPath" kind="save" default-extension=".trk" />
        </div>
      </div>
      <template #footer>
        <button type="button" class="op-button op-button--primary" :disabled="!config.canRun || Boolean(runtime.acting)" @click="run('ephemeris.convert')">转换星历</button>
        <button type="button" class="op-button op-button--danger" :disabled="Boolean(runtime.safetyActing) || !runtime.canStop('ephemeris')" @click="run('ephemeris.stop')">停止导入</button>
        <button type="button" class="op-button" :disabled="Boolean(runtime.acting)" title="只更新 Streamer 输入路径，不会复制到 DataRoot" @click="run('ephemeris.useReboundOutput')">将临时 REBOUND 设为当前输入</button>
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
function useAccuracyPreset() {
  draft.value.ephemeris.railInterpolation = "hermite-v1";
  draft.value.ephemeris.sampleDtHours = String(120 / 3600);
}
</script>
