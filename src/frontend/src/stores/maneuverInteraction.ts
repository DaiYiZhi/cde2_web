import { computed, shallowRef, watch } from "vue";
import { defineStore } from "pinia";
import { useManeuversStore } from "./maneuvers";
import { clonePlan, newPlan } from "../domain/maneuvers";
import { maneuverOwnerId, maneuverSessionId, maneuverWindowId } from "../domain/maneuverSession";
import { createPredictionPublisher, createPredictionReceiver, freezeManeuverSnapshot } from "../domain/maneuverPredictionSync";
import type { ManeuverEditSnapshot, PredictionPayload } from "../domain/maneuverPredictionSync";
import type { ManeuverEditCommand, ManeuverInteractionPort, ManeuverInteractionSnapshot } from "../types/maneuvers";

function emptySnapshot(): ManeuverInteractionSnapshot {
  return { schema:"cde2.maneuver-editor.v1",plan:newPlan(),effectiveTimeS:0,selectedSegmentId:"",nodes:[],preview:null,
    canConfirm:false,error:"",version:0,online:false,gestureOwner:"",visual:false,placementKind:"impulse",mode:"paused",replaceActive:false,
    referenceBodyId:"",viewReferenceBodyId:"",reference:null,referenceFresh:false,displayPreview:null,previewStale:true,
    canPreview:false,planningReady:false,busy:false,awaitingPause:false,runtimeTime:0,instanceId:"",contextRevision:0,
    capabilities:{enabled:false,reason:"等待编辑主窗口",scene_frame:"simulation_inertial",meters_per_unit:null,target_ids:[]},
    bodies:[],targets:[],currentCraft:null,active:false,samples:256,horizon:3600,metersToRaw:1,notice:"等待编辑主窗口",savedPlans:[] };
}

export const useManeuverInteractionStore = defineStore("maneuver-interaction", () => {
  const owner = maneuverWindowId === maneuverOwnerId;
  const core = owner ? useManeuversStore() : null;
  const renderSnapshot = core ? computed(() => core.interactionRenderSnapshot()) : null;
  const state = shallowRef<ManeuverInteractionSnapshot>(renderSnapshot?.value || emptySnapshot());
  const localError = shallowRef("");
  const channel = typeof BroadcastChannel !== "undefined" ? new BroadcastChannel(`cde2.maneuver.${maneuverSessionId}`) : null;
  const pending = new Map<string,{resolve:(value:unknown)=>void; reject:(cause:Error)=>void; timer:number}>();
  const replies = new Map<string,Record<string,unknown>>();
  const peers = new Map<string,number>();
  const publisher = createPredictionPublisher(), receiver = createPredictionReceiver();
  let editSnapshot: ManeuverEditSnapshot | undefined;
  let version = 0, sequence = 0, lastSequence = -1, lastOwner = Date.now(), gestureOwner = "", closed = false;
  let chain: Promise<unknown> = Promise.resolve();
  function post(value: Record<string,unknown>): void {
    channel?.postMessage({session:maneuverSessionId,owner:maneuverOwnerId,source:maneuverWindowId,...value});
  }
  function refresh(target?: string): void {
    if (!renderSnapshot) return;
    const next = {...renderSnapshot.value,version,gestureOwner};
    next.canConfirm &&= !gestureOwner;
    state.value = freezeManeuverSnapshot(next);
    if (!peers.size && !target) { editSnapshot = undefined; return; }
    const encoded = publisher.encode(state.value);
    editSnapshot = encoded.state;
    // Prediction messages precede references on this ordered channel. A new
    // window receives the active payloads once even if no edit is pending.
    for (const payload of encoded.payloads) post({kind:"prediction",payload});
    if (target) {
      const sent = new Set(encoded.payloads.map(payload => payload.id));
      for (const payload of publisher.current()) if (!sent.has(payload.id)) post({kind:"prediction",payload,target});
    }
    post({kind:"snapshot",sequence:++sequence,state:editSnapshot,...target ? {target} : {}});
  }
  const unsubscribe = core && renderSnapshot ? watch(renderSnapshot, (next) => {
    if (!next.online && gestureOwner) { core.applyEdit({op:"cancel"}); gestureOwner = ""; version++; }
    refresh();
  }) : () => {};
  function apply(command: ManeuverEditCommand, source: string, expected: number): unknown {
    if (!core || closed) throw new Error("编辑主窗口已离线");
    if (expected !== version) throw new Error("计划已被更新，请使用最新状态重新操作");
    if (gestureOwner && gestureOwner !== source) throw new Error("另一窗口正在编辑，等待其完成");
    if (command.op === "begin") {
      if (gestureOwner) throw new Error("已有编辑操作进行中");
      core.applyEdit(command); gestureOwner = source; version++; refresh(); return;
    }
    if (command.op === "end" || command.op === "cancel") {
      if (gestureOwner !== source) return;
      core.applyEdit(command); gestureOwner = ""; version++; refresh(); return;
    }
    if (command.op === "confirm" && gestureOwner) throw new Error("请先结束当前编辑");
    const transactional = ["add","remove","time","delta","direction","duration","segment","settings","convert","new","import","remaining"].includes(command.op);
    const short = transactional && !gestureOwner;
    if (short) core.applyEdit({op:"begin"});
    try {
      const result = core.applyEdit(command);
      if (short) core.applyEdit({op:"end"});
      version++; refresh(); return result;
    } catch (cause) {
      if (short) core.applyEdit({op:"cancel"});
      version++; refresh(); throw cause;
    }
  }
  function offline(): void {
    if (owner) return;
    state.value = {...state.value,online:false,canConfirm:false,canPreview:false,gestureOwner:"",notice:"编辑主窗口离线；重新连接后需重新检查计划"};
    for (const p of pending.values()) { clearTimeout(p.timer); p.reject(new Error("编辑主窗口离线")); }
    pending.clear();
  }
  if (channel) channel.onmessage = ({data:message}) => {
    if (!message || message.session !== maneuverSessionId || message.owner !== maneuverOwnerId || message.source === maneuverWindowId) return;
    if (owner) {
      peers.set(message.source,Date.now());
      if (message.kind === "hello") { refresh(message.source); return; }
      if (message.kind === "heartbeat") { post({kind:"heartbeat",target:message.source}); return; }
      if (message.kind === "bye") {
        peers.delete(message.source);
        if (gestureOwner === message.source) { core!.applyEdit({op:"cancel"}); gestureOwner = ""; version++; refresh(); }
      }
      if (message.kind !== "command" || typeof message.id !== "string") return;
      if (!editSnapshot) refresh(message.source);
      const previous = replies.get(message.id);
      if (previous) { post({...previous,state:editSnapshot,sequence:++sequence}); return; }
      let reply: Record<string,unknown>;
      try { const result = apply(message.command as ManeuverEditCommand,message.source,message.version); reply = {kind:"ack",id:message.id,target:message.source,ok:true,result}; }
      catch (cause) { reply = {kind:"ack",id:message.id,target:message.source,ok:false,error:String(cause)}; }
      // Cache only the operation receipt; retaining 512 full prediction
      // snapshots here would multiply memory usage during a long drag.
      replies.set(message.id,{...reply});
      if (replies.size > 512) replies.delete(replies.keys().next().value!);
      reply.state = editSnapshot; reply.sequence = ++sequence;
      post(reply);
    } else if (message.source === maneuverOwnerId) {
      if (message.target && message.target !== maneuverWindowId) return;
      lastOwner = Date.now();
      if (message.kind === "bye") { offline(); return; }
      if (message.kind === "prediction") { receiver.accept(message.payload as PredictionPayload); return; }
      if (message.kind === "heartbeat" && !state.value.online) post({kind:"hello"});
      if (message.state && message.sequence > lastSequence) {
        const next = receiver.decode(message.state as ManeuverEditSnapshot);
        if (next) { lastSequence = message.sequence; state.value = next; }
        else { post({kind:"hello"}); return; }
      }
      if (message.kind === "ack" && message.target === maneuverWindowId) {
        const p = pending.get(message.id);
        if (p) { pending.delete(message.id); clearTimeout(p.timer); if (message.ok) p.resolve(message.result); else p.reject(new Error(message.error)); }
      }
    }
  };
  async function dispatch(command: ManeuverEditCommand): Promise<unknown> {
    if (closed) throw new Error("编辑会话已关闭");
    if (owner) return apply(command,maneuverWindowId,version);
    if (!channel || !state.value.online) throw new Error("编辑主窗口不可用");
    return new Promise((resolve,reject) => {
      const id = crypto.randomUUID();
      const timer = window.setTimeout(() => {
        pending.delete(id);
        // A lost ACK may leave a granted transaction at the owner even though
        // this window is still heartbeating. Explicitly relinquish that lease.
        post({kind:"bye"}); offline();
        reject(new Error("操作响应超时；已停止编辑，请检查最新状态"));
      },10000);
      pending.set(id,{resolve,reject,timer});
      post({kind:"command",id,version:state.value.version,command});
    });
  }
  const execute = (command: ManeuverEditCommand): Promise<unknown> => {
    const job = chain.then(() => dispatch(command));
    chain = job.catch((cause) => { localError.value = String(cause); });
    return job;
  };
  const port: ManeuverInteractionPort = {
    windowId:maneuverWindowId,snapshot:() => clonePlan(state.value),
    subscribe(listener) { return watch(state,() => listener(clonePlan(state.value)),{immediate:true}); },execute,
    readonlyState: {snapshot:() => state.value,subscribe(listener) { return watch(state,() => listener(state.value),{immediate:true}); }},
    async beginGesture() { await execute({op:"begin"}); },async endGesture() { await execute({op:"end"}); },async cancelGesture() { await execute({op:"cancel"}); },
    async addNode(time,kind) { return await execute({op:"add",time,kind}) as string; },
  };
  const heartbeat = window.setInterval(() => {
    if (owner) {
      for (const [peer, lastSeen] of peers) if (Date.now()-lastSeen > 10000) peers.delete(peer);
      if (gestureOwner && gestureOwner !== maneuverWindowId && Date.now()-(peers.get(gestureOwner) || 0)>10000) {
        core!.applyEdit({op:"cancel"}); gestureOwner = ""; version++; refresh();
      }
      post({kind:"heartbeat"});
    } else { if (Date.now()-lastOwner>10000) offline(); post({kind:"heartbeat"}); }
  },2000);
  function blur(): void { if (state.value.gestureOwner === maneuverWindowId) void port.cancelGesture().catch(() => {}); }
  function dispose(): void {
    if (closed) return;
    blur(); post({kind:"bye"}); closed = true; clearInterval(heartbeat); unsubscribe(); channel?.close();
    for (const p of pending.values()) { clearTimeout(p.timer); p.reject(new Error("编辑会话已关闭")); } pending.clear();
    window.removeEventListener("blur",blur); window.removeEventListener("pagehide",dispose);
  }
  window.addEventListener("blur",blur); window.addEventListener("pagehide",dispose);
  if (owner) refresh(); else post({kind:"hello"});
  return {state,port,localError,dispose};
});
