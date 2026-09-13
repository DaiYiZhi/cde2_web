<template>
  <aside class="maneuver-node-card" data-testid="maneuver-node-card" aria-label="轨道机动编辑器">
    <div class="node-card-title"><strong>机动节点 · RTN</strong><span>{{ predictionLabel }}</span></div>
    <fieldset :disabled="locked" @focusin="focus" @focusout="blur" @keydown="key">
      <label>飞船<select aria-label="节点目标飞船" :value="m.plan.body_id" @change="settings({body:value($event)})"><option value="">选择动态飞船</option><option v-for="body in m.targets" :key="body.id" :value="body.id">{{ body.label }}</option></select></label>
      <label>参考天体<select aria-label="节点参考天体" :value="m.referenceBodyId" @change="settings({reference:value($event)})"><option value="">选择参考天体</option><option v-for="body in m.bodies.filter(b=>b.id!==m.plan.body_id)" :key="body.id" :value="body.id">{{ body.label }}</option></select></label>
      <label>规划方式<select aria-label="节点规划方式" :value="m.mode" @change="settings({mode:value($event) as 'paused'|'scheduled'})"><option value="paused">暂停规划</option><option value="scheduled">运行中预约</option></select></label>
      <div class="node-card-buttons"><button type="button" @click="run({op:'new',empty:true})">新建节点计划</button><button v-if="m.mode==='paused'" type="button" @click="run({op:'pause'})">暂停并规划</button></div>
      <label v-if="m.mode==='scheduled'">生效时刻 s<NumericInput aria-label="节点计划生效时刻" :model-value="m.effectiveTimeS" @update:model-value="settings({effective:$event})" /></label>
      <div v-if="m.mode==='scheduled'" :class="expired?'inline-error':'muted'">{{ expired ? '生效边界已过期，请选择未来时刻' : '生效倒计时 '+(m.effectiveTimeS-m.runtimeTime).toFixed(1)+' s' }}</div>
      <button v-if="m.active" type="button" @click="run({op:'remaining'})" :disabled="m.currentCraft?.pending_revision!=null">编辑生效后的剩余计划</button>
      <fieldset v-if="s" :disabled="!m.planningReady">
        <label>当前节点<select aria-label="轨道当前节点" :value="m.selectedSegmentId" @change="run({op:'select',id:value($event)})"><option v-for="(segment,index) in m.plan.segments" :key="segment.id" :value="segment.id">{{ index+1 }} · {{ segment.kind==='impulse'?'脉冲':'燃烧' }}</option></select></label>
        <label>节点时刻 s<NumericInput aria-label="节点时刻 s" :model-value="m.effectiveTimeS+s.start_s" @update:model-value="run({op:'time',id:s.id,time:$event})" :disabled="s.kind!=='impulse'" /></label>
        <template v-if="s.kind==='impulse'">
          <template v-if="isRtn"><label v-for="(axis,index) in ['R','T','N']" :key="axis" class="node-delta"><span :style="{color:colors[index]}">{{ axis }} Δv m/s</span><NumericInput :aria-label="axis+' Δv m/s'" :model-value="components[index]!" @update:model-value="delta(index,$event)" /></label></template>
          <button v-else type="button" :disabled="!m.preview" @click="run({op:'convert'})">转换为 RTN 编辑</button>
          <label>比冲 s<NumericInput aria-label="节点比冲 s" :model-value="s.isp_s" @update:model-value="run({op:'segment',id:s.id,patch:{isp_s:$event}})" min="0.001" /></label>
          <div class="node-total">总 Δv <strong>{{ s.delta_v_m_s.toFixed(3) }} m/s</strong></div>
          <button type="button" @click="run({op:'remove',id:s.id})">删除节点</button>
        </template>
        <p v-else class="muted">有限燃烧的方向、推力和持续时间在高级面板编辑。</p>
      </fieldset>
      <p v-else class="muted">在未来轨道上悬停查看时刻，点击放置零 Δv 节点。</p>
      <p class="muted">R 径向 · T 顺轨切向 · N 法向<br>拖动中心改时刻 · Shift 精调 · Esc 取消</p>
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
import { ORBIT_VISUAL_THEME } from "../domain/visualTheme";
import type { ManeuverEditCommand,Vector3 } from "../types/maneuvers";
const {interaction,locked,editingLocation,predictionLabel,predictionCoverage,run,focus,blur,key}=useManeuverUi();
const advanced=ref(false),m=computed(()=>interaction.state);
const s=computed(()=>m.value.plan.segments.find(segment=>segment.id===m.value.selectedSegmentId));
const isRtn=computed(()=>s.value?.direction.mode==='frame'&&s.value.direction.frame==='RTN');
const components=computed(()=>s.value?.direction.vector.map(x=>x*s.value!.delta_v_m_s) || [0,0,0]);
const fuel=computed(()=>m.value.displayPreview?.crafts.find(c=>c.body_id===m.value.plan.body_id)?.fuel_mass_kg);
const expired=computed(()=>m.value.effectiveTimeS<=m.value.runtimeTime);
const colors=[ORBIT_VISUAL_THEME.axes.x,ORBIT_VISUAL_THEME.axes.y,ORBIT_VISUAL_THEME.axes.z];
const value=(event:Event)=>(event.target as HTMLSelectElement).value;
function settings(patch:Extract<ManeuverEditCommand,{op:'settings'}>['patch']):void{void run({op:'settings',patch});}
function delta(index:number,value:number):void{if(!s.value)return;const vector=[...components.value] as Vector3;vector[index]=value;void run({op:'delta',id:s.value.id,value:vector,reference:s.value.direction.reference_body_id});}
</script>
<style scoped>
.maneuver-node-card{position:absolute;right:10px;top:56px;z-index:5;width:258px;max-width:46%;max-height:calc(100% - 72px);overflow:auto;padding:12px;border:1px solid var(--line,#cbd5e2);border-radius:12px;background:var(--panel,#fff);box-shadow:0 6px 24px #23355018;font-size:11px;}
.node-card-title,.node-total{display:flex;justify-content:space-between;gap:8px;margin-bottom:8px;}.node-card-title span{color:var(--muted);}
fieldset{border:0;margin:0;padding:0;min-width:0;}label{display:grid;grid-template-columns:82px 1fr;align-items:center;gap:6px;margin:6px 0;}input,select{min-width:0;width:100%;box-sizing:border-box;font-size:11px;}
.node-card-buttons{display:flex;gap:5px;margin:8px 0;}.node-card-buttons button{flex:1;}button{font-size:11px;}p{line-height:1.5;}.inline-error{margin:7px 0;overflow-wrap:anywhere;}.maneuver-panel{min-height:350px;margin-top:8px;}
</style>
