<template>
  <div class="op-page" data-testid="operator-components-page">
    <div class="op-page__intro"><div><p class="op-eyebrow">ADVANCED COMPONENTS</p><h1>Dashboard 与 Streamer</h1><p>分别配置、预览和启停底层组件。实时组合请优先使用“运行”页。</p></div></div>

    <SectionCard title="Dashboard" description="HTTP/WebSocket server 与上游 JSONL adapter。" accent>
      <div class="op-segmented" role="group" aria-label="Dashboard source">
        <button type="button" :class="{ active: draft.dashboard.source === 'listen' }" @click="draft.dashboard.source = 'listen'">监听 TCP</button>
        <button type="button" :class="{ active: draft.dashboard.source === 'connect' }" @click="draft.dashboard.source = 'connect'">连接 TCP</button>
        <button type="button" :class="{ active: draft.dashboard.source === 'replay' }" @click="draft.dashboard.source = 'replay'">回放 JSONL</button>
      </div>
      <div class="op-form-grid op-form-grid--three">
        <template v-if="draft.dashboard.source === 'listen'">
          <TextField v-model="draft.dashboard.listenHost" label="Listen host" path="dashboard.listenHost" />
          <TextField v-model="draft.dashboard.listenPort" label="Listen port" path="dashboard.listenPort" numeric />
        </template>
        <TextField v-else-if="draft.dashboard.source === 'connect'" v-model="draft.dashboard.connectEndpoint" label="Connect endpoint" path="dashboard.connectEndpoint" placeholder="127.0.0.1:7777" />
        <template v-else>
          <PathField v-model="draft.dashboard.replayPath" label="Replay JSONL" path="dashboard.replayPath" :filters="[{ name: 'JSONL', patterns: ['*.jsonl'] }]" />
          <TextField v-model="draft.dashboard.replaySpeed" label="Replay speed" path="dashboard.replaySpeed" numeric />
        </template>
        <TextField v-model="draft.dashboard.webPort" label="Web port" path="dashboard.webPort" numeric />
        <TextField v-model="draft.dashboard.gravityConstant" label="Gravity constant" path="dashboard.gravityConstant" numeric />
        <TagListField v-model="draft.dashboard.controlTargets" label="Runtime control targets" path="dashboard.controlTargets" hint="host:port，使用逗号分隔" />
      </div>
      <template #footer>
        <button type="button" class="op-button op-button--primary" :disabled="!config.canRun || Boolean(runtime.acting)" @click="run('process.startDashboard')">启动 Dashboard</button>
        <button type="button" class="op-button op-button--danger" :disabled="Boolean(runtime.safetyActing) || !runtime.canStop('dashboard')" @click="run('process.stopDashboard')">停止 Dashboard</button>
        <button v-if="runtime.actionAvailable('system.openDashboard')" type="button" class="op-button" :disabled="!runtime.canExecute('system.openDashboard') || Boolean(runtime.acting)" :title="actionHint('system.openDashboard')" @click="runtime.openDashboard()">打开网页</button>
      </template>
    </SectionCard>

    <SectionCard title="Trajectory Streamer" description="REBOUND 动态积分，或读取 data/rails 下的标准 ephemeris Rail，输出 JSONL。">
      <div class="op-form-grid">
        <TextField v-model="draft.streamer.source" label="Source" path="streamer.source" :options="[{ value: 'rebound', label: 'REBOUND input' }, { value: 'rails', label: 'CDE2TRK1 标准 Rail' }]" />
        <PathField v-if="draft.streamer.source === 'rebound'" v-model="draft.streamer.inputPath" label="REBOUND input" path="streamer.inputPath" :filters="[{ name: 'REBOUND input', patterns: ['*.bin'] }]" />
        <PathField v-else v-model="draft.streamer.railsPath" label="标准 Rail 输入（data/rails）" path="streamer.railsPath" :filters="[{ name: 'CDE2 rails', patterns: ['*.trk'] }]" />
      </div>

      <h3 class="op-form-heading">时间与缩放</h3>
      <div class="op-form-grid op-form-grid--three">
        <TextField v-if="draft.streamer.source === 'rebound'" v-model="draft.streamer.snapshot" label="Snapshot index" path="streamer.snapshot" numeric />
        <TextField v-if="draft.streamer.source === 'rebound'" v-model="draft.streamer.integrator" label="Integrator" path="streamer.integrator" optional />
        <TextField v-if="draft.streamer.source === 'rebound'" v-model="draft.streamer.dt" label="Integrator dt" path="streamer.dt" optional numeric />
        <TextField v-model="draft.streamer.tEnd" label="End time (s)" path="streamer.tEnd" numeric />
        <TextField v-model="draft.streamer.dtOut" label="Output interval (s)" path="streamer.dtOut" numeric />
        <TextField v-model="draft.streamer.timeScale" label="Time scale" path="streamer.timeScale" numeric />
        <TextField v-model="draft.streamer.positionScale" label="Position scale" path="streamer.positionScale" numeric />
        <TextField v-model="draft.streamer.radiusScale" label="Radius scale" path="streamer.radiusScale" numeric />
        <TextField v-model="draft.streamer.defaultRadius" label="Default radius" path="streamer.defaultRadius" numeric />
        <TextField v-model="draft.streamer.objectLayer" label="Object layer" path="streamer.objectLayer" />
        <TextField v-if="draft.streamer.source === 'rails'" v-model="draft.streamer.dynamicBackend" label="Dynamic backend" path="streamer.dynamicBackend" :options="['rebound', 'rk4', 'constant']" />
        <TextField v-model="draft.streamer.epochUtcGregorian" label="Epoch UTCGregorian" path="streamer.epochUtcGregorian" optional />
        <label v-if="draft.streamer.source === 'rebound'" class="op-toggle"><input v-model="draft.streamer.includeStatic" type="checkbox"><span><strong>Include static source</strong></span></label>
        <label class="op-toggle"><input v-model="draft.streamer.realtime" type="checkbox"><span><strong>Realtime pacing</strong></span></label>
      </div>

      <h3 class="op-form-heading">输出</h3>
      <div class="op-form-grid op-form-grid--three">
        <TextField v-model="draft.streamer.mode" label="Output mode" path="streamer.mode" :options="['stdout', 'file', 'tcp', 'udp']" />
        <PathField v-if="draft.streamer.mode === 'file'" v-model="draft.streamer.outputPath" label="JSONL output" path="streamer.outputPath" kind="save" default-extension=".jsonl" />
        <template v-if="draft.streamer.mode === 'tcp' || draft.streamer.mode === 'udp'">
          <TextField v-model="draft.streamer.host" label="Output host" path="streamer.host" />
          <TextField v-model="draft.streamer.port" label="Output port" path="streamer.port" numeric />
        </template>
        <TextField v-model="draft.streamer.controlHost" label="Control host" path="streamer.controlHost" />
        <TextField v-model="draft.streamer.controlPort" label="Control port" path="streamer.controlPort" numeric />
      </div>

      <section class="op-advanced op-advanced--nested">
        <button type="button" class="op-advanced__toggle" :aria-expanded="Boolean(ui.advanced.future)" @click="ui.toggleAdvanced('future')"><span><strong>Future trail prediction</strong><small>异步预测 horizon、采样上限与 GMAT backend</small></span><b>{{ ui.advanced.future ? "−" : "+" }}</b></button>
        <div v-if="ui.advanced.future" class="op-advanced__body op-form-grid op-form-grid--three">
          <TextField v-model="draft.streamer.future.horizon" label="Future horizon" path="streamer.future.horizon" numeric />
          <TextField v-model="draft.streamer.future.samples" label="Future samples" path="streamer.future.samples" numeric />
          <TextField v-model="draft.streamer.future.every" label="Future every" path="streamer.future.every" numeric />
          <TextField v-model="draft.streamer.future.maxPoints" label="Future max points" path="streamer.future.maxPoints" numeric />
          <TextField v-model="draft.streamer.future.workers" label="Future workers" path="streamer.future.workers" numeric />
          <TextField v-if="draft.streamer.source === 'rebound'" v-model="draft.streamer.future.backend" label="Future backend" path="streamer.future.backend" :options="['native', 'gmat', 'auto']" />
          <div v-if="draft.streamer.source === 'rebound' && draft.streamer.future.backend !== 'native' && runtime.servicesAdvertised && !runtime.gmatBridgeReady" class="op-notice op-notice--warning op-field--wide" data-testid="gmat-future-fallback" role="status">
            <strong>GMAT bridge 当前不可用</strong><span>{{ runtime.services.gmatBridge.message || "Future trail 将按运行时策略降级到 native backend；恢复 bridge 后可再次选择 GMAT。" }}</span>
          </div>
          <template v-if="draft.streamer.source === 'rebound' && draft.streamer.future.backend !== 'native'">
            <TextField v-model="draft.streamer.future.gmatCentralBody" label="GMAT central body" path="streamer.future.gmatCentralBody" />
            <TextField v-model="draft.streamer.future.gmatCentralIndex" label="Central body index" path="streamer.future.gmatCentralIndex" numeric />
            <TextField v-model="draft.streamer.future.gmatUnits" label="GMAT units" path="streamer.future.gmatUnits" :options="['auto', 'cm', 'm', 'km']" />
            <TagListField v-model="draft.streamer.future.gmatGroups" label="Eligible metadata groups" path="streamer.future.gmatGroups" />
          </template>
        </div>
      </section>

      <template #footer>
        <button type="button" class="op-button op-button--primary" :disabled="!config.canRun || Boolean(runtime.acting)" @click="run('process.startStreamer')">启动 Streamer</button>
        <button type="button" class="op-button op-button--danger" :disabled="Boolean(runtime.safetyActing) || !runtime.canStop('streamer')" @click="run('process.stopStreamer')">停止 Streamer</button>
      </template>
    </SectionCard>
  </div>
</template>

<script setup lang="ts">
import { storeToRefs } from "pinia";
import PathField from "../components/PathField.vue"; import SectionCard from "../components/SectionCard.vue"; import TagListField from "../components/TagListField.vue"; import TextField from "../components/TextField.vue";
import { useOperatorConfigStore } from "../stores/config"; import { useOperatorRuntimeStore } from "../stores/runtime"; import { useOperatorUiStore } from "../stores/ui"; import type { OperatorAction } from "../types";
const config = useOperatorConfigStore(); const runtime = useOperatorRuntimeStore(); const ui = useOperatorUiStore(); const { draft } = storeToRefs(config); const run = (action: OperatorAction) => runtime.execute(action);
const actionHint = (action: OperatorAction) => runtime.canExecute(action) ? "" : runtime.actionReason(action);
</script>
