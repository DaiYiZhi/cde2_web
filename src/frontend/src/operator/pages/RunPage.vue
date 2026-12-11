<template>
  <div class="op-page" data-testid="operator-run-page">
    <div class="op-page__intro">
      <div><p class="op-eyebrow">PRIMARY WORKFLOW</p><h1>运行实时可视化</h1><p>启动 Dashboard 并接入所选轨道数据源。</p></div>
      <span class="op-revision">配置 r{{ config.revision }}</span>
    </div>

    <section class="op-process-grid" aria-label="主要进程状态">
      <ProcessCard process-key="dashboard" label="Dashboard" short="DB" />
      <ProcessCard process-key="streamer" label="仿真数据流" short="SIM" />
      <ProcessCard process-key="jolt" label="JoltConsumer" short="JO" />
    </section>

    <div v-if="config.dirty" class="op-notice op-notice--warning" role="status">
      <strong>草稿有变更</strong><span>正在运行的进程继续使用其 active config；下次启动才会采用当前草稿。</span>
    </div>

    <SectionCard title="地月交会 · Godot" description="驾驶「隼」在 10 艘飞船的地月系中完成一次月轨交会。碰撞后两艘船移出场景。">
      <template #footer>
        <button type="button" class="op-button op-button--primary" :disabled="!config.canRun || !runtime.canExecute('workflow.startGame') || Boolean(runtime.acting)" :title="actionHint('workflow.startGame')" @click="run('workflow.startGame')">启动 Godot 游戏</button>
        <button type="button" class="op-button" :disabled="!runtime.process('game')?.runId || Boolean(runtime.safetyActing)" @click="run('process.stopGame')">关闭游戏</button>
        <span v-if="!runtime.canExecute('workflow.startGame')">{{ runtime.actionReason('workflow.startGame') }}</span>
      </template>
    </SectionCard>

    <SectionCard title="完整本地演示" description="由同一份 REBOUND 实况驱动 Dashboard 和 Jolt。" accent>
      <div class="op-notice" data-testid="operator-demo-boundary">
        <strong>碰撞与画面共享仿真状态</strong>
        <span>Jolt 从 7780 接收物理采样，Dashboard 从 7777 接收显示帧。新建飞船和已执行的机动会进入碰撞检测。接触事件可在 Jolt 日志中查看。</span>
      </div>
      <template #footer>
        <button type="button" class="op-button op-button--primary" :disabled="!config.canRun || Boolean(runtime.acting)" @click="run('workflow.startDemo')">{{ runtime.acting === "workflow.startDemo" ? "编排中…" : "启动完整演示" }}</button>
        <button v-if="runtime.actionAvailable('system.openDashboard')" type="button" class="op-button" :disabled="!runtime.canExecute('system.openDashboard') || Boolean(runtime.acting)" :title="actionHint('system.openDashboard')" @click="runtime.openDashboard()">打开演示 Dashboard</button>
        <button type="button" class="op-button op-button--danger" :disabled="Boolean(runtime.safetyActing)" title="停止演示工作负载；保留 Operator" @click="run('system.stopAll')">停止演示组件</button>
      </template>
    </SectionCard>

    <SectionCard title="实时数据链" description="选择 REBOUND、星历 Rail 或 sim_core 轨道星座。">
      <div class="op-form-grid">
        <TextField v-model="draft.streamer.source" label="轨道来源" path="streamer.source" :options="[{ value: 'rebound', label: 'REBOUND 动态积分' }, { value: 'rails', label: 'CDE2TRK1 标准 Rail' }, { value: 'sim_core', label: 'sim_core 轨道星座' }]" />
        <PathField v-if="draft.streamer.source === 'rebound'" v-model="draft.streamer.inputPath" label="REBOUND input" path="streamer.inputPath" :filters="[{ name: 'REBOUND input', patterns: ['*.bin'] }]" />
        <PathField v-else-if="draft.streamer.source === 'rails'" v-model="draft.streamer.railsPath" label="标准 Rail 输入（data/rails）" path="streamer.railsPath" :filters="[{ name: 'CDE2 rails', patterns: ['*.trk'] }]" />
        <template v-else>
          <TextField v-model="draft.streamer.simEntities" label="仿真航天器数量" path="streamer.simEntities" numeric />
          <TextField v-model="draft.streamer.displayLimit" label="显示名册上限（含地球）" path="streamer.displayLimit" numeric />
        </template>
        <TextField v-model="draft.dashboard.listenHost" label="Dashboard 数据监听地址" path="dashboard.listenHost" />
        <TextField v-model="draft.dashboard.listenPort" label="Dashboard 数据端口" path="dashboard.listenPort" numeric />
      </div>
      <template #footer>
        <button type="button" class="op-button op-button--primary" :disabled="!config.canRun || Boolean(runtime.acting)" @click="run('workflow.startRealtime')">{{ runtime.acting === "workflow.startRealtime" ? "启动中…" : "启动实时可视化" }}</button>
        <button v-if="runtime.actionAvailable('system.openDashboard')" type="button" class="op-button" :disabled="!runtime.canExecute('system.openDashboard') || Boolean(runtime.acting)" :title="actionHint('system.openDashboard')" @click="runtime.openDashboard()">打开 Dashboard</button>
        <button type="button" class="op-button op-button--danger" :disabled="Boolean(runtime.safetyActing)" title="停止实时工作负载；保留 Operator" @click="run('system.stopAll')">停止实时组件</button>
      </template>
    </SectionCard>

    <SectionCard title="运行时钟" description="同步调整 rail/streamer 时间倍率、输出频率与暂停状态。">
      <div class="op-form-grid op-form-grid--three">
        <TextField v-model="draft.runtime.timeScale" label="Time scale" path="runtime.timeScale" hint="每秒墙钟时间对应的模拟秒数" numeric />
        <TextField v-model="draft.runtime.outputFps" label="Output FPS" path="runtime.outputFps" numeric />
        <label class="op-toggle"><input v-model="draft.runtime.paused" type="checkbox"><span><strong>暂停模拟</strong><small>命令仍会保留当前 time scale</small></span></label>
      </div>
      <template #footer><button type="button" class="op-button" :disabled="Boolean(runtime.acting)" @click="run('runtime.applyTiming')">应用到运行时</button></template>
    </SectionCard>

    <section class="op-advanced">
      <button type="button" class="op-advanced__toggle" :aria-expanded="Boolean(ui.advanced.run)" @click="ui.toggleAdvanced('run')">
        <span><strong>高级运行设置</strong><small>时间范围、控制端口与 Dashboard Web 端口</small></span><b>{{ ui.advanced.run ? "−" : "+" }}</b>
      </button>
      <div v-if="ui.advanced.run" class="op-advanced__body op-form-grid op-form-grid--three">
        <TextField v-model="draft.streamer.tEnd" label="End time (s)" path="streamer.tEnd" numeric />
        <TextField v-model="draft.streamer.dtOut" :label="draft.streamer.source === 'sim_core' ? 'Physics step (s)' : 'Output interval (s)'" path="streamer.dtOut" numeric />
        <TextField v-model="draft.dashboard.webPort" label="Dashboard Web port" path="dashboard.webPort" numeric />
        <TextField v-model="draft.streamer.controlHost" label="Control host" path="streamer.controlHost" />
        <TextField v-model="draft.streamer.controlPort" label="Control port" path="streamer.controlPort" numeric />
        <label class="op-toggle"><input v-model="draft.streamer.realtime" type="checkbox"><span><strong>Realtime pacing</strong><small>跟随墙钟时间输出</small></span></label>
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
const config = useOperatorConfigStore();
const runtime = useOperatorRuntimeStore();
const ui = useOperatorUiStore();
const { draft } = storeToRefs(config);
const run = (action: OperatorAction) => runtime.execute(action);
const actionHint = (action: OperatorAction) => runtime.canExecute(action) ? "" : runtime.actionReason(action);
</script>
