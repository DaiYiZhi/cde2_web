import { computed, ref, shallowRef, watch } from "vue";
import { defineStore } from "pinia";
import { clonePlan, importDraft, newPlan, newSegment, remainingPlan, unitVector } from "../domain/maneuvers";
import type { CraftManeuverState, ManeuverCapabilities, ManeuverEditorPort, ManeuverEditorSnapshot, ManeuverPlan, ManeuverPreview } from "../types/maneuvers";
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
  const token = ref("");
  const previewSignature = ref("");
  const savedPlans = ref<Array<{ id: string; name: string; revision: number }>>([]);
  const selectedSavedId = ref("");
  const pending = new Map<string, { command: string; signature: string; bodyId: string }>();
  let gesture: { plan: ManeuverPlan; selectedId: string } | null = null;
  const selectedSegment = computed(() => draft.value.segments.find((s) => s.id === selectedSegmentId.value) || draft.value.segments[0]!);
  const currentCraft = computed(() => crafts.value.find((c) => c.body_id === draft.value.body_id));
  const targets = computed(() => stream.catalog.filter((body) => capabilities.value.target_ids.includes(body.bodyId || body.id)));
  const signature = computed(() => JSON.stringify([draft.value, effectiveTime.value, replaceActive.value, samples.value, horizon.value]));
  const canPreview = computed(() => stream.isConnected && capabilities.value.enabled && !!draft.value.body_id && !busy.value && !awaitingPause.value
    && (mode.value === "scheduled" || stream.tableFrame.runtimeTiming.paused));
  const canConfirm = computed(() => canPreview.value && !!token.value && signature.value === previewSignature.value && runtimeTime.value <= effectiveTime.value);
  const active = computed(() => currentCraft.value && (["scheduled", "running"].includes(currentCraft.value.status) || currentCraft.value.pending_revision != null));
  const nodes = computed(() => preview.value?.nodes.filter((n) => n.plan_id === draft.value.id && n.revision === draft.value.revision) || []);

  function clearPreview(): void {
    preview.value = null; token.value = ""; previewSignature.value = "";
    stream.setManeuverPreview(null);
  }
  watch(signature, clearPreview, { flush: "sync" });

  function send(command: string, fields: UnknownRecord = {}): void {
    const requestId = crypto.randomUUID();
    const result = stream.sendCommand({ type: "command", target: "streamer", command, request_id: requestId,
      stream_instance_id: instanceId.value, body_id: draft.value.body_id, ...fields });
    if (!result.ok) { error.value = result.error || "发送失败"; return; }
    pending.set(requestId, { command, signature: signature.value, bodyId: draft.value.body_id });
    if (["maneuver.preview", "maneuver.commit", "maneuver.update"].includes(command)) busy.value = true;
    error.value = "";
  }

  function applyState(packet: UnknownRecord): void {
    const nextId = String(packet.stream_instance_id || "");
    const nextContext = Number(packet.context_revision || 0);
    // Worker table frames repeat the last init metadata. Once authoritative
    // state advances the revision, that older init must not roll it back.
    if (nextId === instanceId.value && nextContext < contextRevision.value) return;
    if (nextId && nextId !== instanceId.value) { pending.clear(); busy.value = false; runtimeTime.value = 0; crafts.value = []; }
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
    pending.delete(String(packet.request_id));
    if (["maneuver.preview", "maneuver.commit", "maneuver.update"].includes(request.command)) busy.value = false;
    if (packet.ok === false) { clearPreview(); error.value = String(packet.error || packet.code || "机动请求失败"); return; }
    if (isRecord(packet.state)) applyState(packet.state);
    if (request.command === "maneuver.preview") {
      if (request.signature !== signature.value || packet.stream_instance_id !== instanceId.value || packet.context_revision !== contextRevision.value) return;
      preview.value = packet.preview as unknown as ManeuverPreview;
      token.value = String(packet.preview_token || ""); previewSignature.value = request.signature;
      const body = stream.catalog.find((b) => (b.bodyId || b.id) === request.bodyId);
      const factor = Number(stream.tableFrame.streamInfo.position_scale ?? 1) / Number(capabilities.value.meters_per_unit ?? 1);
      stream.setManeuverPreview({ type: "maneuver_preview_display", body_id: request.bodyId, source_index: body?.idx,
        trail: { kind: "native_preview", points: (preview.value.tracks_m[request.bodyId] || []).map((p, i) => [preview.value!.times_s[i], ...p.map((v) => v * factor)]) } });
      notice.value = "预览就绪，请检查轨迹与耗油后确认";
    } else if (["maneuver.commit", "maneuver.update"].includes(request.command)) {
      clearPreview(); notice.value = "计划已由运行时确认";
    } else if (request.command === "maneuver.list") savedPlans.value = packet.plans as typeof savedPlans.value;
    else if (request.command === "maneuver.load") importPlan(packet.plan);
    else if (request.command === "maneuver.save") { notice.value = "方案已保存"; send("maneuver.list"); }
  }

  watch(() => stream.eventSerial, () => { if (stream.lastEvent) handleEvent(stream.lastEvent); }, { flush: "sync" });
  watch(() => stream.tableFrame.streamInfo, (info) => { if (info.stream_instance_id) applyState(info); });
  watch(() => stream.connectionEpoch, () => send("maneuver.status"));
  watch(() => stream.status, (status) => {
    if (status !== "connected") {
      clearPreview(); pending.clear(); busy.value = false; awaitingPause.value = false;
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
    send("maneuver.preview", { plan: clonePlan(draft.value), effective_time_s: effectiveTime.value,
      replace_active: replaceActive.value, samples: samples.value, horizon_s: horizon.value });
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
      draft.value = remainingPlan(craft.plan, craft.start_time_s, effectiveTime.value);
      selectedSegmentId.value = draft.value.segments[0]!.id;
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
  function newDraft(): void {
    const target = draft.value.body_id;
    draft.value = newPlan(); bindTarget(target);
    selectedSegmentId.value = draft.value.segments[0]!.id;
    replaceActive.value = false;
  }
  const editor: ManeuverEditorPort = {
    snapshot: (): ManeuverEditorSnapshot => clonePlan({ schema: "cde2.maneuver-editor.v1", plan: draft.value, effectiveTimeS: effectiveTime.value,
      selectedSegmentId: selectedSegmentId.value, nodes: nodes.value, preview: preview.value, canConfirm: canConfirm.value, error: error.value }),
    subscribe(listener) { return watch([signature, preview, selectedSegmentId, canConfirm, error], () => listener(editor.snapshot()), { immediate: true }); },
    selectNode(id) { if (draft.value.segments.some((s) => s.id === id)) selectedSegmentId.value = id; },
    addNode(timeS, kind) { if (!Number.isFinite(timeS) || timeS < effectiveTime.value) throw new Error("无效节点时刻"); const segment = newSegment(kind, timeS - effectiveTime.value); draft.value.segments.push(segment); draft.value.segments.sort((a, b) => a.start_s - b.start_s); selectedSegmentId.value = segment.id; return segment.id; },
    removeNode(id) { if (draft.value.segments.length > 1) { draft.value.segments = draft.value.segments.filter((s) => s.id !== id); selectedSegmentId.value = draft.value.segments[0]!.id; } },
    setNodeTime(id, timeS) { const s = draft.value.segments.find((s) => s.id === id); if (!s || !Number.isFinite(timeS) || timeS < effectiveTime.value) throw new Error("无效节点时刻"); s.start_s = timeS - effectiveTime.value; draft.value.segments.sort((a, b) => a.start_s - b.start_s); },
    setNodeDeltaV(id, v, referenceBodyId) { const s = draft.value.segments.find((s) => s.id === id); if (!s || s.kind !== "impulse") throw new Error("Δv 手柄用于脉冲节点"); const vector: [number, number, number] = [v.radial, v.prograde, v.normal]; const magnitude = Math.hypot(...vector); if (!Number.isFinite(magnitude) || !referenceBodyId) throw new Error("无效 Δv 或参考天体"); const direction = magnitude ? unitVector(vector) : [0, 1, 0] as [number, number, number]; s.delta_v_m_s = magnitude; s.direction = { ...s.direction, mode: "frame", frame: "RTN", reference_body_id: referenceBodyId, vector: direction }; },
    setNodeDirection(id, direction) { const s = draft.value.segments.find((s) => s.id === id); if (s) s.direction = clonePlan(direction); },
    beginGesture() { gesture = { plan: clonePlan(draft.value), selectedId: selectedSegmentId.value }; },
    cancelGesture() { if (gesture) { draft.value = gesture.plan; selectedSegmentId.value = gesture.selectedId; } gesture = null; },
    endGesture() { gesture = null; },
    preview: requestPreview, confirm,
    abort() { send("maneuver.abort"); },
  };
  return { draft, selectedSegmentId, selectedSegment, effectiveTime, mode, replaceActive, samples, horizon, error, notice, busy, awaitingPause,
    capabilities, instanceId, runtimeTime, targets, currentCraft, active, preview, nodes, canPreview, canConfirm, savedPlans, selectedSavedId,
    editor, bindTarget, useFocus, pauseAndPlan, requestPreview, confirm, editRemaining, newDraft, importPlan,
    save: () => send("maneuver.save", { plan: clonePlan(draft.value) }), listSaved: () => send("maneuver.list"),
    loadSaved: () => send("maneuver.load", { plan_id: selectedSavedId.value }) };
});
