<template>
  <div class="op-page" data-testid="operator-gmat-page">
    <div class="op-page__intro">
      <div>
        <p class="op-eyebrow">MISSION ANALYSIS</p>
        <h1>Windows GMAT bridge</h1>
        <p>Operator、轨道运行时与路径配置保留在 WSL；GMAT future prediction 与 finite burn 通过受限的 Windows bridge 执行。</p>
      </div>
    </div>

    <div class="op-service-status" data-testid="gmat-bridge-status" :data-state="bridge.state" role="status">
      <strong>{{ bridgeTitle }}</strong>
      <span>{{ bridgeDetails }}</span>
      <span v-if="bridge.endpoint">Endpoint: {{ bridge.endpoint }}</span>
      <span v-if="bridgeVersions">{{ bridgeVersions }}</span>
      <span v-if="bridgeSource">Source: {{ bridgeSource }}</span>
      <span v-if="bridge.capabilities?.length">Capabilities: {{ capabilitySummary }}</span>
      <span v-if="bridge.queueDepth !== undefined || bridge.generation !== undefined">
        Queue {{ bridge.queueDepth ?? "?" }} · generation {{ bridge.generation ?? "?" }}
      </span>
    </div>

    <div v-if="sourceMismatch" class="op-notice op-notice--warning" data-testid="gmat-source-mismatch" role="status">
      <strong>Worker 版本不匹配</strong>
      <span>WSL {{ shortCommit(bridge.localSourceCommit) }} · Windows {{ shortCommit(bridge.sourceCommit) }}。请让两侧使用同一 source commit。</span>
    </div>

    <SectionCard title="Bridge 配置" description="这里只配置 WSL 到 Windows bridge 的 loopback 连接；不会在 WSL 启动或管理 Windows GMAT 进程。" accent>
      <div class="op-form-grid">
        <TextField v-model="draft.gmat.mode" label="GMAT mode" path="gmat.mode" :options="[{ value: 'bridge', label: 'Windows bridge' }, { value: 'disabled', label: 'Disabled' }]" />
        <TextField v-model="draft.gmat.bridgeUrl" label="Bridge URL" path="gmat.bridgeUrl" placeholder="http://127.0.0.1:8791" />
        <PathField v-model="draft.gmat.tokenFile" label="Bridge token file (WSL path)" path="gmat.tokenFile" />
        <TextField v-model="draft.gmat.expectedVersion" label="Expected GMAT version" path="gmat.expectedVersion" />
        <TextField v-model="draft.gmat.futureFallback" label="Future fallback" path="gmat.futureFallback" :options="[{ value: 'native', label: 'Native fallback' }, { value: 'disabled', label: 'No fallback' }]" />
      </div>

      <h3 class="op-form-heading">Timeouts</h3>
      <div class="op-form-grid op-form-grid--three">
        <TextField v-model="draft.gmat.healthTimeoutS" label="Health timeout (s)" path="gmat.healthTimeoutS" numeric />
        <TextField v-model="draft.gmat.futureTimeoutS" label="Future timeout (s)" path="gmat.futureTimeoutS" numeric />
        <TextField v-model="draft.gmat.finiteBurnTimeoutS" label="Finite burn timeout (s)" path="gmat.finiteBurnTimeoutS" numeric />
      </div>

      <div class="op-notice op-notice--warning op-advanced--nested">
        <strong>Secret boundary</strong>
        <span>浏览器只保存 token 文件的 WSL 路径；token 内容、Windows 路径与 GMAT engine PID 不会进入 bootstrap 或页面状态。</span>
      </div>

      <template #footer>
        <button v-if="runtime.actionAvailable('gmat.validate')" type="button" class="op-button op-button--primary" :disabled="Boolean(runtime.acting)" @click="run('gmat.validate')">
          {{ runtime.acting === "gmat.validate" ? "检测中…" : "重新检测 bridge" }}
        </button>
      </template>
    </SectionCard>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted } from "vue";
import { storeToRefs } from "pinia";
import PathField from "../components/PathField.vue";
import SectionCard from "../components/SectionCard.vue";
import TextField from "../components/TextField.vue";
import { useOperatorConfigStore } from "../stores/config";
import { useOperatorRuntimeStore } from "../stores/runtime";
import type { OperatorAction } from "../types";

const config = useOperatorConfigStore();
const runtime = useOperatorRuntimeStore();
const { draft } = storeToRefs(config);
const bridge = computed(() => runtime.services.gmatBridge);
const run = (action: OperatorAction) => runtime.execute(action);
let serviceTimer = 0;

const refreshService = () => { void runtime.refreshGmatService({ silent: true }); };
onMounted(() => {
  refreshService();
  serviceTimer = window.setInterval(refreshService, 10_000);
});
onBeforeUnmount(() => window.clearInterval(serviceTimer));

const bridgeTitle = computed(() => ({
  unknown: "GMAT bridge 状态未知",
  checking: "正在检测 GMAT bridge",
  online: "GMAT bridge 在线",
  degraded: "GMAT bridge 降级",
  offline: "GMAT bridge 离线",
}[bridge.value.state]));

const bridgeDetails = computed(() => {
  if (bridge.value.message) return bridge.value.message;
  if (bridge.value.state === "online") return "Windows GMAT worker 已通过健康检查。";
  if (bridge.value.state === "degraded") return "Bridge 可达，但版本或 worker 状态不满足完整能力。";
  if (bridge.value.state === "checking") return "等待 Windows bridge 健康检查结果。";
  if (bridge.value.state === "offline") return "请在 Windows 侧启动 GMAT bridge，然后重新检测。";
  return "尚未收到 bridge 健康状态。";
});

const bridgeVersions = computed(() => [
  bridge.value.bridgeVersion && `worker ${bridge.value.bridgeVersion}`,
  bridge.value.runtimeVersion && `GMAT ${bridge.value.runtimeVersion}`,
].filter(Boolean).join(" · "));
const shortCommit = (value?: string) => {
  if (!value) return "unknown";
  return value.endsWith("-dirty") ? `${value.slice(0, 12)}-dirty` : value.slice(0, 12);
};
const bridgeSource = computed(() => bridge.value.sourceCommit ? shortCommit(bridge.value.sourceCommit) : "");
const sourceMismatch = computed(() => Boolean(
  bridge.value.sourceCommit
  && bridge.value.localSourceCommit
  && bridge.value.sourceCommit !== bridge.value.localSourceCommit,
));
const capabilityLabels: Record<string, string> = {
  future_prediction: "future prediction",
  finite_burn: "finite burn",
  health: "health",
  version: "version",
};
const capabilitySummary = computed(() => (bridge.value.capabilities || []).map((capability) => capabilityLabels[capability] || capability).join(" · "));
</script>
