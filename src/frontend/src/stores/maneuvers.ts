import { computed, ref, shallowRef, watch } from "vue";
import { defineStore } from "pinia";
import { clonePlan, importDraft, newPlan, newSegment, remainingPlan, unitVector } from "../domain/maneuvers";
import { nodeBasis, dot } from "../domain/maneuverGeometry";
import type { CraftManeuverState, ManeuverCapabilities, ManeuverEditorPort, ManeuverEditorSnapshot, ManeuverPlan, ManeuverPreview, ManeuverReference, ManeuverInteractionSnapshot, ManeuverEditCommand } from "../types/maneuvers";
import type { InboundPacket, UnknownRecord } from "../types/dashboard";
import { isRecord, sameBodyIndex } from "../types/dashboard";
import { useStreamStore } from "./stream";
import { useWorkspaceStore } from "./workspace";

export const useManeuversStore = defineStore("maneuvers", () => {
  const stream = useStreamStore();
  const workspace = useWorkspaceStore();
  const draft = ref<ManeuverPlan>(newPlan());
  const selectedSegmentId = ref(draft.value.segments[0]!.id);
  const effectiveTime = ref(0);
  const mode = ref<"paused" | "scheduled">("paused");
  const replaceActive = ref(false);
  const samples = ref(256);
  const horizon = ref(3600);
  const error = ref("");
  const notice = ref("");
  const busy = ref(false);
  const awaitingPause = ref(false);
  const instanceId = ref("");
  const contextRevision = ref(0);
  const runtimeTime = ref(0);
  const capabilities = shallowRef<ManeuverCapabilities>({ enabled: false, reason: "等待运行时", scene_frame: "simulation_inertial", meters_per_unit: null, target_ids: [] });
  const crafts = shallowRef<CraftManeuverState[]>([]);
  const preview = shallowRef<ManeuverPreview | null>(null);
  const displayPreview = shallowRef<ManeuverPreview | null>(null);
  const reference = shallowRef<ManeuverReference | null>(null);
  const referenceBodyId = ref("");
  const gestureActive = ref(false);
  const referenceSignature = ref("");
  const visual = ref(false);
  let previewTimer: number | null = null;
  let wantPreview = false;
  let authoredPlan = false;
  let failedReference = "";
  const token = ref("");
  const previewSignature = ref("");
  const savedPlans = ref<Array<{ id: string; name: string; revision: number }>>([]);
  const selectedSavedId = ref("");
  const pending = new Map<string, { command: string; signature: string; bodyId: string; instance: string; context: number; timer: number }>();
  let gesture: { plan: ManeuverPlan; selectedId: string; effective: number; reference: string; mode: "paused" | "scheduled"; replace: boolean; samples: number; horizon: number } | null = null;
  const selectedSegment = computed(() => draft.value.segments.find((s) => s.id === selectedSegmentId.value) || draft.value.segments[0]!);
  const currentCraft = computed(() => crafts.value.find((c) => c.body_id === draft.value.body_id));
  const targets = computed(() => stream.catalog.filter((body) => capabilities.value.target_ids.includes(body.bodyId || body.id)));
  const viewReferenceBodyId = computed(() => { const body = stream.catalog.find((b) => sameBodyIndex(b.idx, workspace.referenceBodyIdx)); return body ? body.bodyId || body.id : ""; });
  const signature = computed(() => JSON.stringify([draft.value, effectiveTime.value, replaceActive.value, samples.value, horizon.value, referenceBodyId.value, viewReferenceBodyId.value]));
  const referenceKey = computed(() => {
    const index = draft.value.segments.findIndex((s) => s.id === selectedSegmentId.value);
    return JSON.stringify([instanceId.value, contextRevision.value, draft.value.id, draft.value.revision, draft.value.body_id,
      effectiveTime.value, replaceActive.value, referenceBodyId.value, viewReferenceBodyId.value, samples.value, horizon.value,
      selectedSegmentId.value, draft.value.segments.slice(0,index < 0 ? undefined : index)]);
  });
  const canPlan = computed(() => stream.isConnected && capabilities.value.enabled && !!draft.value.body_id && !awaitingPause.value
    && (mode.value === "scheduled" || stream.tableFrame.runtimeTiming.paused));
  const canPreview = computed(() => canPlan.value && !!draft.value.segments.length && !busy.value);
  const canConfirm = computed(() => canPreview.value && !gestureActive.value && !!token.value && signature.value === previewSignature.value && runtimeTime.value <= effectiveTime.value);
  const active = computed(() => currentCraft.value && (["scheduled", "running"].includes(currentCraft.value.status) || currentCraft.value.pending_revision != null));
  const nodes = computed(() => displayPreview.value?.nodes.filter((n) => n.plan_id === draft.value.id && n.revision === draft.value.revision && draft.value.segments.some((s) => s.id === n.segment_id)) || []);

  function clearPreview(hard = true): void {
    preview.value = null; token.value = ""; previewSignature.value = "";
    if (hard) { displayPreview.value = null; reference.value = null; referenceSignature.value = ""; failedReference = ""; stream.setManeuverPreview(null); }
  }
  function queuePreview(immediate = false): void {
    if (!visual.value) return;
    wantPreview = false;
    if (previewTimer != null) window.clearTimeout(previewTimer);
    previewTimer = window.setTimeout(() => { previewTimer = null; wantPreview = !!draft.value.segments.length; pump(); }, immediate ? 0 : 250);
  }
  watch(signature, () => { clearPreview(false); queuePreview(); }, { flush: "sync" });
  watch([referenceKey, canPlan], () => { if (visual.value) queueMicrotask(pump); });

  function send(command: string, fields: UnknownRecord = {}): void {
    const requestId = crypto.randomUUID();
    const result = stream.sendCommand({ type: "command", target: "streamer", command, request_id: requestId,
      stream_instance_id: instanceId.value, body_id: draft.value.body_id, ...fields });
    if (!result.ok) { error.value = result.error || "发送失败"; return; }
    const request = { command, signature: command === "maneuver.reference" ? referenceKey.value : signature.value,
      bodyId: draft.value.body_id, instance: instanceId.value, context: contextRevision.value, timer: 0 };
    request.timer = window.setTimeout(() => {
      if (!pending.delete(requestId)) return;
      if (["maneuver.reference","maneuver.preview","maneuver.commit","maneuver.update"].includes(command)) busy.value = false;
      if (request.instance !== instanceId.value || request.context !== contextRevision.value
        || request.signature !== (command === "maneuver.reference" ? referenceKey.value : signature.value)) { pump(); return; }
      if (command === "maneuver.reference") failedReference = request.signature;
      else clearPreview(false);
      error.value = "运行时响应超时，请检查状态后重新预览；确认请求不会自动重发";
      wantPreview = false;
      if (["maneuver.commit","maneuver.update"].includes(command)) send("maneuver.status");
    },45000);
    pending.set(requestId, request);
    if (["maneuver.reference", "maneuver.preview", "maneuver.commit", "maneuver.update"].includes(command)) busy.value = true;
    error.value = "";
  }
  function clearPending(): void {
    for (const request of pending.values()) window.clearTimeout(request.timer);
    pending.clear();
  }

  function applyState(packet: UnknownRecord): void {
    const nextId = String(packet.stream_instance_id || "");
    const nextContext = Number(packet.context_revision || 0);
    // Worker table frames repeat the last init metadata. Once authoritative
    // state advances the revision, that older init must not roll it back.
    if (nextId === instanceId.value && nextContext < contextRevision.value) return;
    if (nextId && nextId !== instanceId.value) { clearPending(); busy.value = false; runtimeTime.value = 0; crafts.value = []; }
    if (nextId && (nextId !== instanceId.value || nextContext !== contextRevision.value)) clearPreview();
    if (nextId) instanceId.value = nextId;
    contextRevision.value = nextContext;
    if (isRecord(packet.maneuver_capabilities)) capabilities.value = packet.maneuver_capabilities as unknown as ManeuverCapabilities;
    if (Array.isArray(packet.crafts)) crafts.value = packet.crafts as unknown as CraftManeuverState[];
    if (Number.isFinite(Number(packet.time_s))) runtimeTime.value = Number(packet.time_s);
    if (awaitingPause.value && stream.tableFrame.runtimeTiming.paused) {
      effectiveTime.value = runtimeTime.value;
      awaitingPause.value = false;
      notice.value = "已暂停，可以编辑并预览";
    }
  }

  function handleEvent(packet: InboundPacket): void {
    if (packet.type === "maneuver_state") { applyState(packet); return; }
    if (packet.type === "runtime_timing" && awaitingPause.value && packet.ok === false) { awaitingPause.value = false; error.value = String(packet.error); }
    if (packet.type !== "maneuver_result" && !(packet.type === "command_ack" && packet.ok === false)) return;
    const request = pending.get(String(packet.request_id));
    if (!request || request.command !== packet.command || (packet.body_id && packet.body_id !== request.bodyId)) return;
    if (packet.queued) return;
    window.clearTimeout(request.timer);
    pending.delete(String(packet.request_id));
    if (["maneuver.reference", "maneuver.preview", "maneuver.commit", "maneuver.update"].includes(request.command)) { busy.value = false; queueMicrotask(pump); }
    const prediction = ["maneuver.preview", "maneuver.reference"].includes(request.command);
    if (prediction && (request.signature !== (request.command === "maneuver.reference" ? referenceKey.value : signature.value)
      || request.instance !== instanceId.value || request.context !== contextRevision.value
      || packet.stream_instance_id !== instanceId.value || packet.context_revision !== contextRevision.value)) return;
    if (request.command === "maneuver.load" && (gestureActive.value || request.signature !== signature.value)) {
      notice.value = "装载期间草稿已进入编辑，已保留当前草稿；需要时重新装载"; return;
    }
    if (packet.ok === false) {
      if (request.command === "maneuver.reference") failedReference = request.signature;
      else clearPreview(false);
      error.value = String(packet.error || packet.code || "机动请求失败"); return;
    }
    const committedDisplay = displayPreview.value;
    if (isRecord(packet.state)) applyState(packet.state);
    if (request.command === "maneuver.reference") {
      reference.value = packet.reference as unknown as ManeuverReference; referenceSignature.value = request.signature; failedReference = "";
    } else if (request.command === "maneuver.preview") {
      if (request.signature !== signature.value || packet.stream_instance_id !== instanceId.value || packet.context_revision !== contextRevision.value) return;
      preview.value = packet.preview as unknown as ManeuverPreview;
      displayPreview.value = preview.value;
      token.value = String(packet.preview_token || ""); previewSignature.value = request.signature;
      const body = stream.catalog.find((b) => (b.bodyId || b.id) === request.bodyId);
      const factor = Number(stream.tableFrame.streamInfo.position_scale ?? 1) / Number(capabilities.value.meters_per_unit ?? 1);
      if (!visual.value) stream.setManeuverPreview({ type: "maneuver_preview_display", body_id: request.bodyId, source_index: body?.idx,
        trail: { kind: "native_preview", points: (preview.value.tracks_m[request.bodyId] || []).map((p, i) => [preview.value!.times_s[i], ...p.map((v) => v * factor)]) } });
      notice.value = "预览就绪，请检查轨迹与耗油后确认";
    } else if (["maneuver.commit", "maneuver.update"].includes(request.command)) {
      wantPreview = false; clearPreview(); displayPreview.value = committedDisplay; notice.value = "计划已由运行时确认";
    } else if (request.command === "maneuver.list") savedPlans.value = packet.plans as typeof savedPlans.value;
    else if (request.command === "maneuver.load") importPlan(packet.plan);
    else if (request.command === "maneuver.save") { notice.value = "方案已保存"; send("maneuver.list"); }
  }

  watch(() => stream.eventSerial, () => { if (stream.lastEvent) handleEvent(stream.lastEvent); }, { flush: "sync" });
  watch(() => stream.tableFrame.streamInfo, (info) => { if (info.stream_instance_id) applyState(info); });
  watch(() => stream.connectionEpoch, () => send("maneuver.status"));
  watch(() => stream.status, (status) => {
    if (status !== "connected") {
      wantPreview = false;
      if (previewTimer != null) window.clearTimeout(previewTimer);
      clearPreview(false); referenceSignature.value = ""; clearPending(); busy.value = false; awaitingPause.value = false;
      notice.value = "连接恢复后将查询运行时；未确认的请求不会自动重发";
    }
  });
  watch(() => stream.tableFrame.simTime, (t) => { runtimeTime.value = Math.max(runtimeTime.value, t); });
  watch(() => stream.tableFrame.runtimeTiming.paused, (paused) => {
    if (paused && awaitingPause.value) send("maneuver.status");
  });

  function bindTarget(bodyId: string): void {
    draft.value.body_id = bodyId;
    draft.value.scene_frame = capabilities.value.scene_frame;
  }
  function useFocus(): void {
    const body = targets.value.find((b) => sameBodyIndex(b.idx, workspace.focusBodyIdx));
    if (body) bindTarget(body.bodyId || body.id);
    else error.value = "当前焦点不是可机动飞船";
  }
  function pauseAndPlan(): void {
    mode.value = "paused";
    awaitingPause.value = true;
    const result = stream.sendCommand({ type: "command", target: "streamer", command: "runtime_timing", paused: true });
    if (!result.ok) { awaitingPause.value = false; error.value = result.error || "暂停失败"; }
    else send("maneuver.status");
  }
  function requestPreview(): void {
    if (!canPreview.value) { error.value = "先选择可机动飞船，并暂停规划或指定未来生效时刻"; return; }
    if (mode.value === "paused") effectiveTime.value = runtimeTime.value;
    if (mode.value === "scheduled" && effectiveTime.value <= runtimeTime.value) { error.value = "请选择未来的点火或修改生效时刻"; return; }
    wantPreview = false;
    send("maneuver.preview", { plan: clonePlan(draft.value), effective_time_s: effectiveTime.value,
      reference_body_id: referenceBodyId.value, view_reference_body_id: viewReferenceBodyId.value,
      replace_active: replaceActive.value, samples: samples.value, horizon_s: horizon.value });
  }
  function pump(): void {
    if (!visual.value || busy.value || !canPlan.value || effectiveTime.value < runtimeTime.value) return;
    if (wantPreview && draft.value.segments.length) { requestPreview(); return; }
    if (!referenceBodyId.value || active.value && !replaceActive.value || referenceSignature.value === referenceKey.value || failedReference === referenceKey.value) return;
    send("maneuver.reference", { plan: draft.value.segments.length || replaceActive.value ? clonePlan(draft.value) : null,
      before_segment_id: selectedSegmentId.value, reference_body_id: referenceBodyId.value, view_reference_body_id: viewReferenceBodyId.value,
      effective_time_s: effectiveTime.value, replace_active: replaceActive.value,
      samples: samples.value, horizon_s: Math.max(horizon.value, effectiveTime.value-runtimeTime.value+horizon.value) });
  }
  function confirm(): void {
    if (!canConfirm.value) { error.value = "预览已过期或参数已改变，请重新预览"; return; }
    send(replaceActive.value ? "maneuver.update" : "maneuver.commit", { preview_token: token.value });
  }
  function editRemaining(): void {
    const craft = currentCraft.value;
    if (!craft?.plan || craft.start_time_s == null) return;
    if (effectiveTime.value < runtimeTime.value) { error.value = "修改生效时刻不能早于当前仿真时间"; return; }
    try {
      draft.value = remainingPlan(craft.plan, craft.start_time_s, effectiveTime.value, visual.value);
      selectedSegmentId.value = draft.value.segments[0]?.id || "";
      replaceActive.value = true;
      notice.value = "正在编辑生效时刻之后的剩余计划；原计划继续执行";
    } catch (cause) { error.value = String(cause); }
  }
  function importPlan(value: unknown): void {
    try { draft.value = importDraft(value); }
    catch (cause) { error.value = String(cause); return; }
    selectedSegmentId.value = draft.value.segments[0]!.id;
    replaceActive.value = false;
    clearPreview(); notice.value = "方案已装载为草稿，请绑定目标、选择起点并重新预览";
  }
  function newDraft(empty = false): void {
    const target = draft.value.body_id;
    draft.value = newPlan(); bindTarget(target);
    if (empty) draft.value.segments = [];
    selectedSegmentId.value = draft.value.segments[0]?.id || "";
    replaceActive.value = false;
    clearPreview();
  }
  const editor: ManeuverEditorPort = {
    snapshot: (): ManeuverEditorSnapshot => clonePlan({ schema: "cde2.maneuver-editor.v1", plan: draft.value, effectiveTimeS: effectiveTime.value,
      selectedSegmentId: selectedSegmentId.value, nodes: nodes.value, preview: preview.value, canConfirm: canConfirm.value, error: error.value }),
    subscribe(listener) { return watch([signature, preview, selectedSegmentId, canConfirm, error], () => listener(editor.snapshot()), { immediate: true }); },
    selectNode(id) { if (draft.value.segments.some((s) => s.id === id)) selectedSegmentId.value = id; },
    addNode(timeS, kind) { if (!Number.isFinite(timeS) || timeS < effectiveTime.value) throw new Error("无效节点时刻"); const segment = newSegment(kind, timeS - effectiveTime.value); draft.value.segments.push(segment); draft.value.segments.sort((a, b) => a.start_s - b.start_s); selectedSegmentId.value = segment.id; return segment.id; },
    removeNode(id) { draft.value.segments = draft.value.segments.filter((s) => s.id !== id); selectedSegmentId.value = draft.value.segments[0]?.id || ""; },
    setNodeTime(id, timeS) { const s = draft.value.segments.find((s) => s.id === id); if (!s || !Number.isFinite(timeS) || timeS < effectiveTime.value) throw new Error("无效节点时刻"); s.start_s = timeS - effectiveTime.value; draft.value.segments.sort((a, b) => a.start_s - b.start_s); },
    setNodeDeltaV(id, v, referenceBodyId) { const s = draft.value.segments.find((s) => s.id === id); if (!s || s.kind !== "impulse") throw new Error("Δv 手柄用于脉冲节点"); const vector: [number, number, number] = [v.radial, v.prograde, v.normal]; const magnitude = Math.hypot(...vector); if (!Number.isFinite(magnitude) || !referenceBodyId) throw new Error("无效 Δv 或参考天体"); const direction = magnitude ? unitVector(vector) : [0, 1, 0] as [number, number, number]; s.delta_v_m_s = magnitude; s.direction = { ...s.direction, mode: "frame", frame: "RTN", reference_body_id: referenceBodyId, vector: direction }; },
    setNodeDirection(id, direction) { const s = draft.value.segments.find((s) => s.id === id); if (s) s.direction = clonePlan(direction); },
    beginGesture() { if (gesture) throw new Error("已有编辑操作进行中"); gestureActive.value = true; gesture = { plan: clonePlan(draft.value), selectedId: selectedSegmentId.value, effective: effectiveTime.value, reference: referenceBodyId.value, mode: mode.value, replace: replaceActive.value, samples: samples.value, horizon: horizon.value }; },
    cancelGesture() { if (gesture) { draft.value = gesture.plan; selectedSegmentId.value = gesture.selectedId; effectiveTime.value = gesture.effective; referenceBodyId.value = gesture.reference; mode.value = gesture.mode; replaceActive.value = gesture.replace; samples.value = gesture.samples; horizon.value = gesture.horizon; } gesture = null; gestureActive.value = false; queuePreview(true); },
    endGesture() { gesture = null; gestureActive.value = false; queuePreview(true); },
    preview: requestPreview, confirm,
    abort() { send("maneuver.abort"); },
  };
  function chooseReference(): void {
    const segment = selectedSegment.value;
    const target = stream.catalog.find((b) => (b.bodyId || b.id) === draft.value.body_id);
    const auto = target ? stream.tableFrame.displayFrames[String(target.idx)]?.refIdx : null;
    const autoBody = stream.catalog.find((b) => sameBodyIndex(b.idx,auto));
    const ids = [segment?.direction.reference_body_id, viewReferenceBodyId.value, autoBody?.bodyId || autoBody?.id];
    referenceBodyId.value = ids.find((id) => id && id !== draft.value.body_id && stream.catalog.some((b) => (b.bodyId || b.id) === id)) || "";
  }
  function interactionSnapshot(): ManeuverInteractionSnapshot {
    return clonePlan({ ...editor.snapshot(), version: 0, online: stream.isConnected, gestureOwner: "", visual: visual.value,
      mode: mode.value, replaceActive: replaceActive.value, referenceBodyId: referenceBodyId.value, viewReferenceBodyId: viewReferenceBodyId.value,
      reference: reference.value, referenceFresh: referenceSignature.value === referenceKey.value,
      displayPreview: displayPreview.value, previewStale: !preview.value, canPreview: canPreview.value, planningReady: canPlan.value,
      busy: busy.value, awaitingPause: awaitingPause.value, runtimeTime: runtimeTime.value, instanceId: instanceId.value,
      contextRevision: contextRevision.value, capabilities: capabilities.value, samples: samples.value, horizon: horizon.value,
      metersToRaw: Number(stream.tableFrame.streamInfo.position_scale ?? 1)/Number(capabilities.value.meters_per_unit ?? 1),
      targets: targets.value.map((b) => ({ id: b.bodyId || b.id, label: b.id })),
      bodies: stream.catalog.map((b) => ({ id: b.bodyId || b.id, label: b.id })), currentCraft: currentCraft.value || null,
      active: !!active.value, notice: notice.value, savedPlans: savedPlans.value });
  }
  function applyEdit(command: ManeuverEditCommand): unknown {
    if (!["begin","end","cancel"].includes(command.op)) error.value = "";
    if (visual.value && ["add","time","delta","segment","convert"].includes(command.op) && !canPlan.value)
      throw new Error("等待运行时确认暂停，或选择运行中预约后编辑");
    if (["add","remove","time","delta","segment","convert","new","import","remaining","load"].includes(command.op)) authoredPlan = true;
    switch (command.op) {
      case "begin": editor.beginGesture(); break;
      case "end": editor.endGesture(); break;
      case "cancel": editor.cancelGesture(); break;
      case "select": editor.selectNode(command.id); if (selectedSegment.value?.direction.reference_body_id) referenceBodyId.value = selectedSegment.value.direction.reference_body_id; break;
      case "add": {
        const offset = command.time-effectiveTime.value;
        if (draft.value.segments.some((s) => s.kind === "burn" ? offset >= s.start_s && offset < s.start_s+s.duration_s : Math.abs(offset-s.start_s)<1e-9)) throw new Error("此时刻已有机动，请选择相邻轨道上的时刻");
        if (visual.value && command.kind === "impulse" && !referenceBodyId.value) throw new Error("请先选择参考天体");
        const id = editor.addNode(command.time,command.kind);
        if (visual.value && command.kind === "impulse") editor.setNodeDeltaV(id,{radial:0,prograde:0,normal:0},referenceBodyId.value);
        return id;
      }
      case "remove": editor.removeNode(command.id); break;
      case "time": {
        const index = draft.value.segments.findIndex((s) => s.id === command.id), previous = draft.value.segments[index-1], next = draft.value.segments[index+1];
        const offset = command.time-effectiveTime.value;
        if (visual.value && (previous && offset <= previous.start_s+previous.duration_s || next && offset >= next.start_s)) throw new Error("节点时刻必须位于相邻机动之间");
        editor.setNodeTime(command.id,command.time); break;
      }
      case "delta": editor.setNodeDeltaV(command.id,{radial:command.value[0],prograde:command.value[1],normal:command.value[2]},command.reference); break;
      case "segment": {
        const segment = draft.value.segments.find((s) => s.id === command.id);
        if (!segment) throw new Error("节点已不存在");
        const patch = clonePlan(command.patch);
        delete patch.id; delete patch.kind;
        if (patch.start_s != null) { applyEdit({op:"time",id:command.id,time:effectiveTime.value+patch.start_s}); delete patch.start_s; }
        Object.assign(segment,patch); break;
      }
      case "settings": {
        const p = command.patch;
        if (p.body !== undefined) { bindTarget(p.body); clearPreview(); chooseReference(); }
        if (p.reference !== undefined) {
          if (p.reference === draft.value.body_id) throw new Error("飞船不能作为自己的参考天体");
          referenceBodyId.value = p.reference;
          if (selectedSegment.value?.direction.mode === "frame" && selectedSegment.value.direction.frame === "RTN" && p.reference) selectedSegment.value.direction.reference_body_id = p.reference;
        }
        if (p.name !== undefined) draft.value.name = p.name;
        if (p.mode !== undefined) { mode.value = p.mode; if (p.mode === "scheduled") effectiveTime.value = runtimeTime.value+60*Math.max(1,stream.tableFrame.runtimeTiming.time_scale); }
        if (p.effective !== undefined) effectiveTime.value = p.effective;
        if (p.samples !== undefined) samples.value = p.samples;
        if (p.horizon !== undefined) horizon.value = p.horizon;
        break;
      }
      case "visual": visual.value = command.enabled; if (command.enabled) { if (!authoredPlan && !active.value) newDraft(true); stream.setManeuverPreview(null); chooseReference(); if (mode.value === "paused") pauseAndPlan(); else pump(); } break;
      case "new": newDraft(command.empty ?? visual.value); chooseReference(); break;
      case "focus": useFocus(); chooseReference(); break;
      case "pause": pauseAndPlan(); break;
      case "remaining": editRemaining(); break;
      case "preview": failedReference = ""; requestPreview(); break;
      case "confirm": confirm(); break;
      case "abort": editor.abort(); break;
      case "import": importPlan(command.plan); chooseReference(); break;
      case "save": if (!draft.value.segments.length) throw new Error("空草稿不能保存"); send("maneuver.save",{plan:clonePlan(draft.value)}); break;
      case "list": send("maneuver.list"); break;
      case "load": send("maneuver.load",{plan_id:command.id}); break;
      case "convert": {
        const node = preview.value?.nodes.find((n) => n.segment_id === selectedSegmentId.value);
        const basis = node && nodeBasis(node,referenceBodyId.value);
        if (!node || !basis || !referenceBodyId.value) throw new Error("请先选择参考天体并完成最新预览");
        editor.setNodeDeltaV(node.segment_id,{radial:dot(node.direction_inertial,basis[0])*node.delta_v_m_s,prograde:dot(node.direction_inertial,basis[1])*node.delta_v_m_s,normal:dot(node.direction_inertial,basis[2])*node.delta_v_m_s},referenceBodyId.value); break;
      }
    }
  }
  return { draft, selectedSegmentId, selectedSegment, effectiveTime, mode, replaceActive, samples, horizon, error, notice, busy, awaitingPause,
    capabilities, instanceId, runtimeTime, targets, currentCraft, active, preview, nodes, canPreview, canConfirm, savedPlans, selectedSavedId,
    editor, interactionSnapshot, applyEdit, visual, bindTarget, useFocus, pauseAndPlan, requestPreview, confirm, editRemaining, newDraft, importPlan,
    save: () => send("maneuver.save", { plan: clonePlan(draft.value) }), listSaved: () => send("maneuver.list"),
    loadSaved: () => send("maneuver.load", { plan_id: selectedSavedId.value }) };
});
