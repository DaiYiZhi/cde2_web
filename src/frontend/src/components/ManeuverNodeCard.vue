<template>
  <aside v-liquid-glass class="maneuver-node-card glass-surface" data-testid="maneuver-node-card" aria-label="轨道机动编辑器">
    <div class="node-card-title"><strong>机动计划 · {{ m.plan.segments.length }} 个节点</strong><span>{{ predictionLabel }}</span></div>
    <fieldset :disabled="locked" @focusin="focus" @focusout="blur" @keydown="key">
      <label>飞船<select aria-label="节点目标飞船" :value="m.plan.body_id" @change="settings({body:value($event)})"><option value="">选择动态飞船</option><option v-for="body in m.targets" :key="body.id" :value="body.id">{{ body.label }}</option></select></label>
      <label>参考天体<select aria-label="节点参考天体" :value="m.referenceBodyId" @change="settings({reference:value($event)})"><option value="">选择参考天体</option><option v-for="body in m.bodies.filter(b=>b.id!==m.plan.body_id)" :key="body.id" :value="body.id">{{ body.label }}</option></select></label>
      <label>规划方式<select aria-label="节点规划方式" :value="m.mode" @change="settings({mode:value($event) as 'paused'|'scheduled'})"><option value="paused">暂停规划</option><option value="scheduled">运行中预约</option></select></label>
      <div class="node-card-buttons"><button type="button" @click="run({op:'new',empty:true})">新建节点计划</button><button v-if="m.mode==='paused'" type="button" @click="run({op:'pause'})">暂停并规划</button></div>
      <label v-if="m.mode==='scheduled'">生效时刻 s<NumericInput aria-label="节点计划生效时刻" :model-value="m.effectiveTimeS" @update:model-value="settings({effective:$event})" /></label>
      <div v-if="m.mode==='scheduled'" :class="expired?'inline-error':'muted'">{{ expired ? '生效边界已过期，请选择未来时刻' : '生效倒计时 '+(m.effectiveTimeS-m.runtimeTime).toFixed(1)+' s' }}</div>
      <button v-if="m.active" type="button" @click="run({op:'remaining'})" :disabled="m.currentCraft?.pending_revision!=null">编辑生效后的剩余计划</button>
      <label>放置节点类型<select aria-label="放置节点类型" :value="m.placementKind" @change="settings({placementKind:value($event) as 'burn'|'impulse'})"><option value="impulse">脉冲 · 瞬时 Δv</option><option value="burn">燃烧段 · 持续推力</option></select></label>
      <button type="button" :disabled="!m.planningReady || !m.referenceBodyId || m.plan.segments.length>=128" @click="append">追加{{ m.placementKind==='burn'?'燃烧段':'脉冲节点' }}</button>
      <p class="muted">点击未来轨道插入节点，或追加到计划末尾。选择已有节点继续编辑。</p>
      <ol v-if="m.plan.segments.length" class="node-list" aria-label="机动节点列表">
        <li v-for="(segment,index) in m.plan.segments" :key="segment.id"><button type="button" :aria-label="'选择节点 '+(index+1)" :aria-pressed="segment.id===m.selectedSegmentId" @click="run({op:'select',id:segment.id})"><span>{{ index+1 }} · {{ segment.kind==='burn'?'燃烧段':'脉冲' }}</span><span>{{ (m.effectiveTimeS+segment.start_s).toFixed(1) }} s{{ segment.kind==='burn'?' · '+segment.duration_s.toFixed(1)+' s':'' }}</span></button></li>
      </ol>
      <fieldset v-if="s" :disabled="!m.planningReady">
        <label>当前节点<select aria-label="轨道当前节点" :value="m.selectedSegmentId" @change="run({op:'select',id:value($event)})"><option v-for="(segment,index) in m.plan.segments" :key="segment.id" :value="segment.id">{{ index+1 }} · {{ segment.kind==='impulse'?'脉冲':'燃烧' }}</option></select></label>
        <label>{{ s.kind==='burn'?'点火时刻 s':'节点时刻 s' }}<NumericInput aria-label="节点时刻 s" :model-value="m.effectiveTimeS+s.start_s" @update:model-value="run({op:'time',id:s.id,time:$event})" /></label>
        <template v-if="s.kind==='impulse'">
          <template v-if="isRtn"><label v-for="(axis,index) in ['R','T','N']" :key="axis" class="node-delta"><span :style="{color:colors[index]}">{{ axis }} Δv m/s</span><NumericInput :aria-label="axis+' Δv m/s'" :model-value="components[index]!" @update:model-value="delta(index,$event)" /></label></template>
          <button v-else type="button" :disabled="!m.preview" @click="run({op:'convert'})">转换为 RTN 编辑</button>
          <div class="node-total">总 Δv <strong>{{ s.delta_v_m_s.toFixed(3) }} m/s</strong></div>
        </template>
        <template v-else>
          <label>持续时间 s<NumericInput aria-label="燃烧持续时间 s" :model-value="s.duration_s" @update:model-value="run({op:'duration',id:s.id,duration:$event})" min="0.001" /></label>
          <div class="muted">关机时刻 {{ (m.effectiveTimeS+s.start_s+s.duration_s).toFixed(3) }} s</div>
          <label>峰值推力 N<NumericInput aria-label="燃烧峰值推力 N" :model-value="peakThrust" @update:model-value="thrust" min="0" /></label>
          <template v-if="isRtn"><label v-for="(axis,index) in ['R','T','N']" :key="axis" class="node-delta"><span :style="{color:colors[index]}">{{ axis }} 方向</span><NumericInput commit-on-blur :aria-label="axis+' 燃烧方向'" :model-value="s.direction.vector[index]!" @update:model-value="direction(index,$event)" /></label><p class="muted">方向自动归一化；RTN 轴随轨道变化。拖动方向手柄不改变推力大小。</p></template>
          <p v-else class="muted">当前方向使用{{ s.direction.mode==='curve'?'方向曲线':s.direction.mode==='target'?'空间目标点':s.direction.frame }}；可在高级面板编辑，点火和时长仍可拖动。</p>
          <details class="burn-curve"><summary>推力曲线 · {{ s.thrust_curve.length }} 个关键帧</summary><ManeuverCurveEditor :keys="s.thrust_curve" :duration="s.duration_s" @update:keys="run({op:'segment',id:s.id,patch:{thrust_curve:$event as ThrustKey[]}})" /></details>
        </template>
        <label>比冲 s<NumericInput aria-label="节点比冲 s" :model-value="s.isp_s" @update:model-value="run({op:'segment',id:s.id,patch:{isp_s:$event}})" min="0.001" /></label>
        <button type="button" @click="run({op:'remove',id:s.id})">删除节点</button>
      </fieldset>
      <p v-else class="muted">在未来轨道上悬停查看时刻，点击放置{{ m.placementKind==='burn'?'60 秒燃烧段':'零 Δv 节点' }}。</p>
      <p class="muted">R 径向 · T 顺轨切向 · N 法向<br>{{ s?.kind==='burn'?'拖动中心改点火时刻 · 拖动「关」改时长':'拖动中心改时刻 · 方向手柄调整 Δv' }}<br>Shift 精调 · Esc 取消</p>
      <div v-if="predictionCoverage" class="muted" data-testid="maneuver-prediction-coverage">{{ predictionCoverage }}</div>
      <div v-if="fuel!=null">该时刻剩余燃料 {{ fuel.toFixed(3) }} kg</div>
      <div class="node-card-buttons"><button type="button" :disabled="!m.canPreview" @click="run({op:'preview'})">更新预览</button><button class="primary" type="button" :disabled="!m.canConfirm" @click="run({op:'confirm'})">确认{{ m.replaceActive?'修改':'执行' }}</button></div>
    </fieldset>
    <div class="muted" role="status">{{ m.awaitingPause?'等待暂停确认…':m.gestureOwner?editingLocation+'正在编辑':m.busy?'正在计算预测…':m.notice }}</div>
    <div v-if="!m.capabilities.enabled" class="inline-error">{{ m.capabilities.reason }}</div>
    <div v-if="m.error || interaction.localError" class="inline-error" role="alert">{{ interaction.localError || m.error }}</div>
    <button type="button" @click="advanced=!advanced">{{ advanced?'收起':'展开' }}高级机动面板</button>
    <NativeManeuverPanel v-if="advanced" />
  </aside>
</template>
<script setup lang="ts">
import { computed,ref } from "vue";
import { useManeuverUi } from "./useManeuverUi";
import NumericInput from "./NumericInput.vue";
import NativeManeuverPanel from "./NativeManeuverPanel.vue";
import ManeuverCurveEditor from "./ManeuverCurveEditor.vue";
import { scenePalette } from "../appearance";
import { vLiquidGlass } from "../domain/liquidGlass";
import { axisColors } from "../domain/visualTheme";
import type { ManeuverEditCommand,ThrustKey,Vector3 } from "../types/maneuvers";
const {interaction,locked,editingLocation,predictionLabel,predictionCoverage,run,focus,blur,key}=useManeuverUi();
const advanced=ref(false),m=computed(()=>interaction.state);
const s=computed(()=>m.value.plan.segments.find(segment=>segment.id===m.value.selectedSegmentId));
const isRtn=computed(()=>s.value?.direction.mode==='frame'&&s.value.direction.frame==='RTN');
const components=computed(()=>s.value?.direction.vector.map(x=>x*s.value!.delta_v_m_s) || [0,0,0]);
const peakThrust=computed(()=>Math.max(0,...(s.value?.thrust_curve.map(key=>key.thrust_n) || [])));
const fuel=computed(()=>m.value.displayPreview?.crafts.find(c=>c.body_id===m.value.plan.body_id)?.fuel_mass_kg);
const expired=computed(()=>m.value.effectiveTimeS<=m.value.runtimeTime);
const colors=computed(()=>axisColors(scenePalette.value));
const value=(event:Event)=>(event.target as HTMLSelectElement).value;
function settings(patch:Extract<ManeuverEditCommand,{op:'settings'}>['patch']):void{void run({op:'settings',patch});}
function delta(index:number,value:number):void{if(!s.value)return;const vector=[...components.value] as Vector3;vector[index]=value;void run({op:'delta',id:s.value.id,value:vector,reference:s.value.direction.reference_body_id});}
function direction(index:number,value:number):void{if(!s.value)return;const vector=[...s.value.direction.vector] as Vector3;vector[index]=value;void run({op:'direction',id:s.value.id,value:vector,reference:s.value.direction.reference_body_id});}
function thrust(value:number):void{if(!s.value || !Number.isFinite(value) || value<0)return;void run({op:'segment',id:s.value.id,patch:{thrust_curve:s.value.thrust_curve.map(key=>({...key,thrust_n:peakThrust.value?key.thrust_n*value/peakThrust.value:value}))}});}
function append():void{const end=Math.max(0,...m.value.plan.segments.map(segment=>segment.start_s+segment.duration_s));void run({op:'add',time:m.value.effectiveTimeS+end+60,kind:m.value.placementKind});}
</script>
<style scoped>
.maneuver-node-card{position:absolute;right:10px;top:56px;z-index:5;width:288px;max-width:46%;max-height:max(240px, calc(100% - 96px));overflow:auto;padding:12px;border-radius:var(--radius-panel);font-size:11px;}
/* The card scrolls, so its rim is an inset shadow rather than the shared ::after ring. */
.maneuver-node-card.glass-surface::after{display:none;}.maneuver-node-card.glass-surface{box-shadow:var(--glass-shadow),inset 0 1px 0 var(--glass-highlight),inset 0 0 0 1px var(--glass-rim-lo);}
.node-list{list-style:none;padding:0;margin:8px 0;max-height:112px;overflow:auto;}.node-list button{display:flex;justify-content:space-between;gap:6px;width:100%;margin:2px 0;text-align:left;}.node-list button[aria-pressed=true]{border-color:var(--accent);background:var(--cde-control-active);}.burn-curve{margin:8px 0;}.burn-curve summary{cursor:pointer;margin-bottom:6px;}
.node-card-title,.node-total{display:flex;justify-content:space-between;gap:8px;margin-bottom:8px;}.node-card-title span{color:var(--muted);}
fieldset{border:0;margin:0;padding:0;min-width:0;}label{display:grid;grid-template-columns:82px 1fr;align-items:center;gap:6px;margin:6px 0;}input,select{min-width:0;width:100%;box-sizing:border-box;font-size:11px;}
.node-card-buttons{display:flex;gap:5px;margin:8px 0;}.node-card-buttons button{flex:1;}button{font-size:11px;}p{line-height:1.5;}.inline-error{margin:7px 0;overflow-wrap:anywhere;}.maneuver-panel{min-height:350px;margin-top:8px;}
</style>
