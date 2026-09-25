<template>
  <section class="panel maneuver-panel">
    <div class="panel-header"><span>Maneuver · 机动计划</span><span class="muted">{{ m.currentCraft?.status || '草稿' }}</span></div>
    <fieldset class="panel-scroll maneuver-content" :disabled="locked" @focusin="focus" @focusout="blur" @keydown="key">
      <div class="plan-stages" aria-label="机动执行流程"><span>1 草稿</span><span :class="{ current: m.preview }">2 预览</span><span :class="{ current: m.canConfirm }">3 确认执行</span></div>
      <div v-if="!m.capabilities.enabled" class="inline-error">机动不可用：{{ capabilityReason }}</div>
      <label class="field"><span>目标飞船</span><select aria-label="目标飞船" :value="m.plan.body_id" @change="settings({ body: value($event) })"><option value="">选择动态飞船</option><option v-for="body in m.targets" :key="body.id" :value="body.id">{{ body.label }}</option></select></label>
      <div class="button-row"><button type="button" @click="run({op:'focus'})">使用焦点</button><button type="button" @click="run({op:'new'})">新方案</button><button type="button" @click="run({op:'pause'})">暂停并规划</button></div>
      <div class="form-grid">
        <label class="field"><span>规划方式</span><select aria-label="规划方式" :value="m.mode" @change="settings({ mode: value($event) as 'paused' | 'scheduled' })"><option value="paused">暂停规划</option><option value="scheduled">运行中预约</option></select></label>
        <label class="field"><span>生效时刻 · 仿真秒</span><NumericInput :model-value="m.effectiveTimeS" @update:model-value="settings({effective:$event})" min="0" step="any" :disabled="m.mode === 'paused'" /></label>
      </div>
      <div v-if="m.currentCraft" class="muted">燃料 {{ formatNumber(m.currentCraft.fuel_mass_kg, 5) }} kg · 推力 {{ formatNumber(m.currentCraft.thrust_n, 3) }} N</div>
      <div v-if="m.active" class="button-row"><button type="button" @click="run({op:'remaining'})">编辑生效后的剩余计划</button><button type="button" @click="run({op:'abort'})">终止机动</button></div>
      <label class="field"><span>方案名称 · 版本 {{ m.plan.revision }}</span><input :value="m.plan.name" @input="settings({name:value($event)})" maxlength="200" /></label>
      <div class="maneuver-timeline" aria-label="机动时间线">
        <button v-for="(segment, index) in m.plan.segments" :key="segment.id" type="button" :class="{ selected: segment.id === m.selectedSegmentId }"
          :style="{ left: (segment.start_s / timelineEnd * 95) + '%', width: Math.max(4, segment.duration_s / timelineEnd * 95) + '%' }"
          @click="run({op:'select',id:segment.id})" :aria-label="'选择机动段 ' + (index + 1)">{{ index + 1 }}</button>
      </div>
      <div class="button-row"><button type="button" @click="addSegment('burn')">＋燃烧段</button><button type="button" @click="addSegment('impulse')">＋脉冲</button><button type="button" @click="run({op:'remove',id:m.selectedSegmentId})" :disabled="!s">删除当前段</button></div>
      <fieldset v-if="s" class="segment-editor" :disabled="m.visual && !m.planningReady">
        <div class="form-grid">
          <label class="field"><span>当前机动段</span><select aria-label="当前机动段" :value="m.selectedSegmentId" @change="run({op:'select',id:value($event)})"><option v-for="(segment,index) in m.plan.segments" :key="segment.id" :value="segment.id">{{ index+1 }} · {{ segment.kind === 'burn' ? '燃烧' : '脉冲' }}</option></select></label>
          <label class="field"><span>开始偏移 s</span><NumericInput :model-value="s.start_s" @update:model-value="patch({start_s:$event})" min="0" step="any" /></label>
          <label v-if="s.kind === 'burn'" class="field"><span>持续时间 s</span><NumericInput :model-value="s.duration_s" @update:model-value="resize" min="0.001" step="any" /></label>
          <label v-else class="field"><span>Δv m/s</span><NumericInput :model-value="s.delta_v_m_s" @update:model-value="patch({delta_v_m_s:$event})" min="0" step="any" /></label>
          <label class="field"><span>比冲 s</span><NumericInput :model-value="s.isp_s" @update:model-value="patch({isp_s:$event})" min="0.001" step="any" /></label>
        </div>
        <ManeuverCurveEditor v-if="s.kind === 'burn'" :keys="s.thrust_curve" @update:keys="patch({thrust_curve:$event as ThrustKey[]})" :duration="s.duration_s" />
        <div class="form-grid">
          <label class="field"><span>方向控制</span><select aria-label="方向控制" :value="s.direction.mode" @change="changeDirection"><option value="frame">参考系 · 轨道局部轴</option><option value="vector">绝对坐标 · 方向向量</option><option value="target">绝对坐标 · 空间目标点</option><option v-if="s.kind === 'burn'" value="curve">方向曲线</option></select></label>
          <label v-if="s.direction.mode === 'frame' || s.direction.mode === 'curve'" class="field"><span>坐标轴</span><select aria-label="坐标轴" :value="s.direction.frame" @change="direction({frame:value($event) as ManeuverDirection['frame']})"><option v-if="s.direction.mode === 'curve'" value="inertial">全局惯性系</option><option>RTN</option><option>VNB</option></select></label>
          <label v-if="s.direction.frame !== 'inertial'" class="field"><span>参考天体</span><select aria-label="参考天体" :value="s.direction.reference_body_id" @change="direction({reference_body_id:value($event)})"><option value="">选择参考天体</option><option v-for="body in references" :key="body.id" :value="body.id">{{ body.label }}</option></select></label>
        </div>
        <ManeuverCurveEditor v-if="s.direction.mode === 'curve'" :keys="s.direction.keys" @update:keys="direction({keys:$event as DirectionKey[]})" :duration="s.duration_s" direction />
        <div v-else class="vector-grid"><label v-for="(axis,index) in axes" :key="axis" class="field"><span>{{ axis }}{{ s.direction.mode === 'target' ? ' m' : '' }}</span><NumericInput :model-value="s.direction.mode === 'target' ? s.direction.point_m[index]! : s.direction.vector[index]!" @update:model-value="vector(index,$event)" step="any" /></label></div>
        <div class="muted">{{ frameDescription }}</div>
      </fieldset>
      <div v-else class="muted">空草稿：点击轨道添加节点，或添加机动段。</div>
      <div class="form-grid"><label class="field"><span>预览时长 s</span><NumericInput :model-value="m.horizon" @update:model-value="settings({horizon:$event})" min="0" step="any" /></label><label class="field"><span>预览采样数</span><NumericInput :model-value="m.samples" @update:model-value="settings({samples:$event})" min="2" max="8192" step="1" /></label></div>
      <div v-if="m.displayPreview" class="preview-summary">{{ predictionLabel }} · {{ predictionCoverage }} · 该时刻剩余燃料 {{ formatNumber(previewFuel,5) }} kg</div>
      <details><summary>保存与装载方案</summary><div class="button-row"><button type="button" @click="run({op:'save'})" :disabled="!s">保存到数据目录</button><button type="button" @click="run({op:'list'})">刷新列表</button><button type="button" @click="download" :disabled="!s">导出 JSON</button><label class="import-label">导入 JSON<input type="file" accept="application/json,.json" @change="upload" /></label></div>
        <div class="button-row"><select aria-label="已保存方案" v-model="selectedSavedId"><option value="">选择已保存方案</option><option v-for="plan in m.savedPlans" :key="plan.id" :value="plan.id">{{ plan.name }} · v{{ plan.revision }}</option></select><button type="button" @click="run({op:'load',id:selectedSavedId})" :disabled="!selectedSavedId">装载草稿</button></div>
      </details>
      <div v-if="m.error || interaction.localError" class="inline-error" role="alert">{{ interaction.localError || m.error }}</div>
      <div class="muted" role="status">{{ locked && m.gestureOwner ? editingLocation+'正在编辑' : m.awaitingPause ? '等待运行时暂停确认…' : m.busy ? '等待运行时处理…' : m.notice }}</div>
    </fieldset>
    <div class="panel-actions"><button type="button" :disabled="locked || !m.canPreview" @click="run({op:'preview'})">预览 Preview</button><button class="primary" type="button" :disabled="locked || !m.canConfirm" @click="run({op:'confirm'})">确认 {{ m.replaceActive ? '修改' : '执行' }}</button></div>
  </section>
</template>
<script setup lang="ts">
import { computed, ref } from "vue";
import { formatNumber } from "../domain/dashboard";
import { clonePlan, resizeSegment, setDirectionMode } from "../domain/maneuvers";
import type { ManeuverDirection, ManeuverSegment, ManeuverEditCommand, DirectionKey, ThrustKey } from "../types/maneuvers";
import { useManeuverUi } from "./useManeuverUi";
import NumericInput from "./NumericInput.vue";
import ManeuverCurveEditor from "./ManeuverCurveEditor.vue";
const {interaction,locked,editingLocation,predictionLabel,predictionCoverage,run,focus,blur,key} = useManeuverUi();
const m = computed(() => interaction.state);
const s = computed(() => m.value.plan.segments.find((segment) => segment.id === m.value.selectedSegmentId));
const selectedSavedId = ref("");
const axes = ["X","Y","Z"] as const;
const references = computed(() => m.value.bodies.filter((body) => body.id !== m.value.plan.body_id));
const timelineEnd = computed(() => Math.max(1,...m.value.plan.segments.map((segment) => segment.start_s+Math.max(1,segment.duration_s))));
const previewFuel = computed(() => m.value.displayPreview?.crafts.find((craft) => craft.body_id === m.value.plan.body_id)?.fuel_mass_kg ?? 0);
const capabilityReason = computed(() => ({units_required:"请在 Operator 中为输入设置物理单位",integrator_required:"请使用 IAS15 动态积分",units_conflict:"输入单位与元数据冲突"}[m.value.capabilities.reason] || m.value.capabilities.reason));
const frameDescription = computed(() => s.value?.direction.frame === "RTN" ? "X 径向 R · Y 顺轨切向 T · Z 法向 N；偏心轨道上 T 不等同于速度方向" : s.value?.direction.frame === "VNB" ? "X 速度方向 · Y 轨道法向 · Z 副法向" : "全局惯性系："+m.value.plan.scene_frame);
const value = (event: Event) => (event.target as HTMLInputElement).value;
function settings(patch: Extract<ManeuverEditCommand,{op:"settings"}>["patch"]): void { void run({op:"settings",patch}); }
function patch(patch: Partial<ManeuverSegment>): void { if (s.value) void run({op:"segment",id:s.value.id,patch}); }
function direction(p: Partial<ManeuverDirection>): void { if (s.value) patch({direction:{...clonePlan(s.value.direction),...p}}); }
function vector(index: number, value: number): void { if (!s.value) return; const d = clonePlan(s.value.direction); (d.mode === "target" ? d.point_m : d.vector)[index] = value; direction(d); }
function addSegment(kind: "burn" | "impulse"): void { void run({op:"add",time:m.value.effectiveTimeS+timelineEnd.value+1,kind}); }
function resize(value: number): void { if (!s.value) return; try { const segment = clonePlan(s.value); resizeSegment(segment,value); patch(segment); } catch (cause) { interaction.localError = String(cause); } }
function changeDirection(event: Event): void { if (!s.value) return; try { const segment = clonePlan(s.value); setDirectionMode(segment,value(event) as ManeuverDirection["mode"]); patch(segment); } catch (cause) { interaction.localError = String(cause); } }
function download(): void { const url = URL.createObjectURL(new Blob([JSON.stringify(m.value.plan,null,2)],{type:"application/json"})); const a = document.createElement("a"); a.href = url; a.download = "maneuver-plan.json"; a.click(); URL.revokeObjectURL(url); }
async function upload(event: Event): Promise<void> { const file = (event.target as HTMLInputElement).files?.[0]; if (!file) return; if (file.size>1024*1024) { interaction.localError = "方案文件不能超过 1 MiB"; return; } try { await run({op:"import",plan:JSON.parse(await file.text())}); } catch (cause) { interaction.localError = String(cause); } }
</script>
<style scoped>
.maneuver-content { display: flex; flex-direction: column; gap: 9px; padding: 10px; border: 0; margin: 0; min-width: 0; }
.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.vector-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
.field { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.field span, .muted { font-size: 11px; }
.button-row { display: flex; flex-wrap: wrap; gap: 5px; align-items: center; }
.button-row button { font-size: 11px; padding: 4px 7px; }
.plan-stages { display: flex; flex-wrap: wrap; gap: 5px; color: var(--muted); font-size: 11px; }
.plan-stages span { padding: 3px 6px; border-radius: 5px; background: var(--panel-strong); }
.plan-stages .current { color: var(--accent-strong); background: var(--cde-accent-soft); }
.maneuver-timeline { position: relative; height: 30px; border-bottom: 1px solid var(--line); margin: 4px 0; }
.maneuver-timeline button { position: absolute; bottom: 1px; min-width: 18px; min-height: 24px; height: 24px; padding: 0; background: var(--cde-accent-soft); border: 1px solid var(--line); }
.maneuver-timeline button.selected { border-color: var(--accent); color: var(--accent-strong); background: var(--cde-control-active); }
.segment-editor { display: flex; flex-direction: column; gap: 8px; border: 1px solid var(--line-soft); border-radius: 10px; padding: 8px; background: var(--cde-inset); }
.preview-summary { padding: 7px 8px; border-radius: 7px; font-size: 11px; color: var(--warn); background: var(--cde-warn-soft); }
details summary { cursor: pointer; font-size: 12px; margin-bottom: 8px; }
.import-label { font-size: 11px; cursor: pointer; text-decoration: underline; }
.import-label input { display: none; }
</style>
