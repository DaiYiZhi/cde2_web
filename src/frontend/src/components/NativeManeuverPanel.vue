<template>
  <section class="panel maneuver-panel">
    <div class="panel-header"><span>Maneuver · 机动计划</span><span class="muted">{{ m.currentCraft?.status || '草稿' }}</span></div>
    <div class="panel-scroll maneuver-content">
      <div v-if="!m.capabilities.enabled" class="inline-error">机动不可用：{{ capabilityReason }}</div>
      <label class="field"><span>目标飞船</span><select aria-label="目标飞船" :value="m.draft.body_id" @change="m.bindTarget(($event.target as HTMLSelectElement).value)"><option value="">选择动态飞船</option><option v-for="body in m.targets" :key="String(body.idx)" :value="body.bodyId || body.id">{{ body.id }}</option></select></label>
      <div class="button-row"><button type="button" @click="m.useFocus">使用焦点</button><button type="button" @click="m.newDraft">新方案</button><button type="button" @click="m.pauseAndPlan" :disabled="!stream.isConnected">暂停并规划</button></div>
      <div class="form-grid">
        <label class="field"><span>规划方式</span><select aria-label="规划方式" v-model="m.mode" @change="changeMode"><option value="paused">暂停规划</option><option value="scheduled">运行中预约</option></select></label>
        <label class="field"><span>生效时刻 · 仿真秒</span><NumericInput v-model="m.effectiveTime" min="0" step="any" :disabled="m.mode === 'paused'" /></label>
      </div>
      <div v-if="m.currentCraft" class="muted">燃料 {{ formatNumber(m.currentCraft.fuel_mass_kg, 5) }} kg · 推力 {{ formatNumber(m.currentCraft.thrust_n, 3) }} N</div>
      <div v-if="m.active" class="button-row"><button type="button" @click="m.editRemaining">编辑生效后的剩余计划</button><button type="button" @click="m.editor.abort">终止机动</button></div>
      <label class="field"><span>方案名称 · 版本 {{ m.draft.revision }}</span><input v-model="m.draft.name" maxlength="200" /></label>
      <div class="maneuver-timeline" aria-label="机动时间线">
        <button v-for="(segment, index) in m.draft.segments" :key="segment.id" type="button" :class="{ selected: segment.id === m.selectedSegmentId }"
          :style="{ left: (segment.start_s / timelineEnd * 95) + '%', width: Math.max(4, segment.duration_s / timelineEnd * 95) + '%' }"
          @click="m.editor.selectNode(segment.id)" :aria-label="'选择机动段 ' + (index + 1)">{{ index + 1 }}</button>
      </div>
      <div class="button-row"><button type="button" @click="addSegment('burn')">＋燃烧段</button><button type="button" @click="addSegment('impulse')">＋脉冲</button><button type="button" @click="m.editor.removeNode(m.selectedSegmentId)" :disabled="m.draft.segments.length < 2">删除当前段</button></div>
      <div v-if="s" class="segment-editor">
        <div class="form-grid">
          <label class="field"><span>当前机动段</span><select aria-label="当前机动段" v-model="m.selectedSegmentId"><option v-for="(segment, index) in m.draft.segments" :key="segment.id" :value="segment.id">{{ index + 1 }} · {{ segment.kind === 'burn' ? '燃烧' : '脉冲' }}</option></select></label>
          <label class="field"><span>开始偏移 s</span><NumericInput v-model="s.start_s" min="0" step="any" /></label>
          <label v-if="s.kind === 'burn'" class="field"><span>持续时间 s</span><NumericInput :model-value="s.duration_s" @update:model-value="resize" min="0.001" step="any" /></label>
          <label v-else class="field"><span>Δv m/s</span><NumericInput v-model="s.delta_v_m_s" min="0" step="any" /></label>
          <label class="field"><span>比冲 s</span><NumericInput v-model="s.isp_s" min="0.001" step="any" /></label>
        </div>
        <ManeuverCurveEditor v-if="s.kind === 'burn'" :keys="s.thrust_curve" :duration="s.duration_s" />
        <div class="form-grid">
          <label class="field"><span>方向控制</span><select aria-label="方向控制" :value="s.direction.mode" @change="changeDirection"><option value="frame">参考系 · 轨道局部轴</option><option value="vector">绝对坐标 · 方向向量</option><option value="target">绝对坐标 · 空间目标点</option><option v-if="s.kind === 'burn'" value="curve">方向曲线</option></select></label>
          <label v-if="s.direction.mode === 'frame' || s.direction.mode === 'curve'" class="field"><span>坐标轴</span><select aria-label="坐标轴" v-model="s.direction.frame"><option v-if="s.direction.mode === 'curve'" value="inertial">全局惯性系</option><option>RTN</option><option>VNB</option></select></label>
          <label v-if="s.direction.frame !== 'inertial'" class="field"><span>参考天体</span><select aria-label="参考天体" v-model="s.direction.reference_body_id"><option value="">选择参考天体</option><option v-for="body in references" :key="String(body.idx)" :value="body.bodyId || body.id">{{ body.id }}</option></select></label>
        </div>
        <ManeuverCurveEditor v-if="s.direction.mode === 'curve'" :keys="s.direction.keys" :duration="s.duration_s" direction />
        <div v-else class="vector-grid"><label v-for="(axis, index) in axes" :key="axis" class="field"><span>{{ axis }}{{ s.direction.mode === 'target' ? ' m' : '' }}</span><NumericInput v-if="s.direction.mode === 'target'" v-model="s.direction.point_m[index]" step="any" /><NumericInput v-else v-model="s.direction.vector[index]" step="any" /></label></div>
        <div class="muted">{{ frameDescription }}</div>
      </div>
      <div class="form-grid"><label class="field"><span>预览时长 s</span><NumericInput v-model="m.horizon" min="0" step="any" /></label><label class="field"><span>预览采样数</span><NumericInput v-model="m.samples" min="2" max="8192" step="1" /></label></div>
      <div v-if="m.preview" class="preview-summary">预览包含 {{ m.nodes.length }} 个机动节点 · 结束燃料 {{ formatNumber(previewFuel, 5) }} kg</div>
      <details><summary>保存与装载方案</summary><div class="button-row"><button type="button" @click="m.save">保存到数据目录</button><button type="button" @click="m.listSaved">刷新列表</button><button type="button" @click="download">导出 JSON</button><label class="import-label">导入 JSON<input type="file" accept="application/json,.json" @change="upload" /></label></div>
        <div class="button-row"><select aria-label="已保存方案" v-model="m.selectedSavedId"><option value="">选择已保存方案</option><option v-for="plan in m.savedPlans" :key="plan.id" :value="plan.id">{{ plan.name }} · v{{ plan.revision }}</option></select><button type="button" @click="m.loadSaved" :disabled="!m.selectedSavedId">装载草稿</button></div>
      </details>
      <div v-if="m.error" class="inline-error" role="alert">{{ m.error }}</div>
      <div class="muted" role="status">{{ m.awaitingPause ? '等待运行时暂停确认…' : m.busy ? '等待运行时处理…' : m.notice }}</div>
    </div>
    <div class="panel-actions"><button type="button" :disabled="!m.canPreview" @click="m.requestPreview">预览 Preview</button><button class="primary" type="button" :disabled="!m.canConfirm" @click="m.confirm">确认 {{ m.replaceActive ? '修改' : '执行' }}</button></div>
  </section>
</template>
<script setup lang="ts">
import { computed } from "vue";
import { formatNumber } from "../domain/dashboard";
import { resizeSegment, setDirectionMode } from "../domain/maneuvers";
import { useManeuversStore } from "../stores/maneuvers";
import { useStreamStore } from "../stores/stream";
import type { ManeuverDirection } from "../types/maneuvers";
import NumericInput from "./NumericInput.vue";
import ManeuverCurveEditor from "./ManeuverCurveEditor.vue";
const m = useManeuversStore();
const stream = useStreamStore();
const s = computed(() => m.selectedSegment);
const axes = ["X", "Y", "Z"] as const;
const references = computed(() => stream.catalog.filter((b) => (b.bodyId || b.id) !== m.draft.body_id));
const timelineEnd = computed(() => Math.max(1, ...m.draft.segments.map((s) => s.start_s + Math.max(1, s.duration_s))));
const previewFuel = computed(() => m.preview?.crafts.find((c) => c.body_id === m.draft.body_id)?.fuel_mass_kg ?? 0);
const capabilityReason = computed(() => ({ units_required: "请在 Operator 中为输入设置物理单位", integrator_required: "请使用 IAS15 动态积分", units_conflict: "输入单位与元数据冲突" }[m.capabilities.reason] || m.capabilities.reason));
const frameDescription = computed(() => s.value.direction.frame === "RTN" ? "X 径向 · Y 顺轨 · Z 轨道法向，随轨道旋转" : s.value.direction.frame === "VNB" ? "X 速度方向 · Y 轨道法向 · Z 副法向，随轨道旋转" : "全局惯性系：" + m.draft.scene_frame);
function addSegment(kind: "burn" | "impulse"): void { m.editor.addNode(m.effectiveTime + timelineEnd.value + 1, kind); }
function resize(value: number): void { try { resizeSegment(s.value, value); } catch (e) { m.error = String(e); } }
function changeDirection(event: Event): void { setDirectionMode(s.value, (event.target as HTMLSelectElement).value as ManeuverDirection["mode"]); }
function changeMode(): void { if (m.mode === "scheduled") m.effectiveTime = m.runtimeTime + 60 * Math.max(1, stream.tableFrame.runtimeTiming.time_scale); }
function download(): void { const url = URL.createObjectURL(new Blob([JSON.stringify(m.draft, null, 2)], { type: "application/json" })); const a = document.createElement("a"); a.href = url; a.download = "maneuver-plan.json"; a.click(); URL.revokeObjectURL(url); }
async function upload(event: Event): Promise<void> { const file = (event.target as HTMLInputElement).files?.[0]; if (!file) return; if (file.size > 1024 * 1024) { m.error = "方案文件不能超过 1 MiB"; return; } try { m.importPlan(JSON.parse(await file.text())); } catch (e) { m.error = String(e); } }
</script>
<style scoped>
.maneuver-content { display: flex; flex-direction: column; gap: 9px; padding: 10px; }
.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.vector-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
.field { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.field span, .muted { font-size: 11px; }
.button-row { display: flex; flex-wrap: wrap; gap: 5px; align-items: center; }
.button-row button { font-size: 11px; padding: 4px 7px; }
.maneuver-timeline { position: relative; height: 28px; border-bottom: 1px solid #40506a; margin: 4px 0; }
.maneuver-timeline button { position: absolute; bottom: 1px; min-width: 18px; height: 24px; padding: 0; background: #203750; border: 1px solid #507399; }
.maneuver-timeline button.selected { border-color: #ffd166; color: #ffd166; }
.segment-editor { display: flex; flex-direction: column; gap: 8px; border: 1px solid #35445b; border-radius: 5px; padding: 8px; }
.preview-summary { font-size: 11px; color: #ffd166; }
details summary { cursor: pointer; font-size: 12px; margin-bottom: 8px; }
.import-label { font-size: 11px; cursor: pointer; text-decoration: underline; }
.import-label input { display: none; }
</style>
