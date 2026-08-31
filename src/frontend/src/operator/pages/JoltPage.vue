<template>
  <div class="op-page" data-testid="operator-jolt-page">
    <div class="op-page__intro"><div><p class="op-eyebrow">COLLISION RUNTIME</p><h1>JoltConsumer</h1><p>构建并运行权威碰撞/接触 runtime。完整演示中的 Jolt 使用独立 binary stream；碰撞事件当前只写入 Jolt 日志，尚未回流 Dashboard。data/rails 下的标准 Rail 直读与 binary stream 监听互斥。</p></div><div class="op-intro-processes"><ProcessCard process-key="jolt" label="Jolt" short="JO" /><ProcessCard process-key="jolt_streamer" label="Binary" short="BS" /><ProcessCard process-key="jolt_build" label="Build" short="BL" /></div></div>

    <SectionCard title="运行模式" description="选择 JoltConsumer 的输入协议。" accent>
      <div class="op-segmented" role="group" aria-label="Jolt mode">
        <button type="button" :class="{ active: draft.jolt.mode === 'rails' }" @click="draft.jolt.mode = 'rails'">标准 Rail 直读</button>
        <button type="button" :class="{ active: draft.jolt.mode === 'stream' }" @click="draft.jolt.mode = 'stream'">Binary stream 监听</button>
      </div>
      <div class="op-form-grid">
        <PathField v-if="draft.jolt.mode === 'rails'" v-model="draft.jolt.railsPath" label="标准 Rail 输入（data/rails）" path="jolt.railsPath" :filters="[{ name: 'CDE2 rails', patterns: ['*.trk'] }]" />
        <template v-else>
          <TextField v-model="draft.jolt.streamPort" label="Binary stream port" path="jolt.streamPort" numeric />
          <TextField v-model="draft.jolt.streamTimeScale" label="Stream time scale" path="jolt.streamTimeScale" numeric />
        </template>
      </div>
      <template #footer>
        <button v-if="runtime.actionAvailable('process.startJolt')" type="button" class="op-button op-button--primary" :disabled="!config.canRun || !runtime.canExecute('process.startJolt') || Boolean(runtime.acting)" :title="actionHint('process.startJolt')" @click="run('process.startJolt')">启动 JoltConsumer</button>
        <button v-if="runtime.actionAvailable('process.stopJolt')" type="button" class="op-button op-button--danger" :disabled="Boolean(runtime.safetyActing) || !runtime.canStop('jolt')" @click="run('process.stopJolt')">停止</button>
        <button v-if="runtime.actionAvailable('process.stopJoltStreamer')" type="button" class="op-button op-button--danger" :disabled="Boolean(runtime.safetyActing) || !runtime.canStop('jolt_streamer')" @click="run('process.stopJoltStreamer')">停止 Binary Streamer</button>
      </template>
    </SectionCard>

    <SectionCard title="可执行文件与构建" description="使用 WSL checkout 内的 Linux JoltConsumer 产物，或在当前 checkout 构建。">
      <div class="op-form-grid">
        <PathField v-model="draft.jolt.binary" label="JoltConsumer binary" path="jolt.binary" />
        <TextField v-model="draft.jolt.buildConfig" label="Build configuration" path="jolt.buildConfig" :options="['Debug', 'Release', 'Distribution']" />
      </div>
      <template #footer>
        <button v-if="runtime.actionAvailable('process.buildJolt')" type="button" class="op-button" :disabled="!runtime.canExecute('process.buildJolt') || Boolean(runtime.acting)" :title="actionHint('process.buildJolt')" @click="run('process.buildJolt')">构建 JoltConsumer</button>
        <button v-if="runtime.actionAvailable('process.stopJoltBuild')" type="button" class="op-button op-button--danger" :disabled="Boolean(runtime.safetyActing) || !runtime.canStop('jolt_build')" @click="run('process.stopJoltBuild')">停止构建</button>
      </template>
    </SectionCard>

    <SectionCard v-if="draft.jolt.mode === 'rails'" title="Rail 时间与坐标">
      <div class="op-form-grid op-form-grid--three">
        <TextField v-model="draft.jolt.duration" label="Duration (s)" path="jolt.duration" numeric />
        <TextField v-model="draft.jolt.timeScale" label="Time scale" path="jolt.timeScale" numeric />
        <TextField v-model="draft.jolt.originBody" label="Origin body" path="jolt.originBody" />
        <TextField v-model="draft.jolt.positionScale" label="Position scale" path="jolt.positionScale" numeric />
        <TextField v-model="draft.jolt.radiusScale" label="Radius scale" path="jolt.radiusScale" numeric />
        <TextField v-model="draft.jolt.controlPort" label="Control port" path="jolt.controlPort" numeric />
        <label class="op-toggle"><input v-model="draft.jolt.realtime" type="checkbox"><span><strong>Realtime pacing</strong><small>关闭后以最快速度运行</small></span></label>
      </div>
    </SectionCard>

    <section class="op-advanced">
      <button type="button" class="op-advanced__toggle" :aria-expanded="Boolean(ui.advanced.jolt)" @click="ui.toggleAdvanced('jolt')"><span><strong>Jolt 物理步进</strong><small>调试线程、step 与碰撞子步</small></span><b>{{ ui.advanced.jolt ? "−" : "+" }}</b></button>
      <div v-if="ui.advanced.jolt" class="op-advanced__body op-form-grid op-form-grid--three">
        <TextField v-model="draft.jolt.physicsDt" label="Physics dt" path="jolt.physicsDt" numeric />
        <TextField v-model="draft.jolt.threads" label="Worker threads" path="jolt.threads" optional numeric />
        <TextField v-model="draft.jolt.collisionSteps" label="Collision steps" path="jolt.collisionSteps" numeric />
      </div>
    </section>
  </div>
</template>

<script setup lang="ts">
import { storeToRefs } from "pinia";
import PathField from "../components/PathField.vue";
import ProcessCard from "../components/ProcessCard.vue";
import SectionCard from "../components/SectionCard.vue";
import TextField from "../components/TextField.vue";
import { useOperatorConfigStore } from "../stores/config";
import { useOperatorRuntimeStore } from "../stores/runtime";
import { useOperatorUiStore } from "../stores/ui";
import type { OperatorAction } from "../types";
const config = useOperatorConfigStore(); const runtime = useOperatorRuntimeStore(); const ui = useOperatorUiStore(); const { draft } = storeToRefs(config);
const run = (action: OperatorAction) => runtime.execute(action);
const actionHint = (action: OperatorAction) => runtime.canExecute(action) ? "" : runtime.actionReason(action);
</script>
