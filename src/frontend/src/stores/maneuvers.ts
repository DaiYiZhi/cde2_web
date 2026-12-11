import { computed, ref, shallowRef, watch } from "vue";
import { defineStore } from "pinia";
import { clonePlan, importDraft, newPlan, newSegment, remainingPlan, resizeSegment, unitVector, validatePlacement } from "../domain/maneuvers";
import { nodeBasis, dot } from "../domain/maneuverGeometry";
import { PredictionAssembly, predictionProtocol } from "../domain/predictionDelivery";
import { copyTrajectoryView } from "../domain/trajectoryChunks";
import type { CraftManeuverState, ManeuverCapabilities, ManeuverEditorPort, ManeuverEditorSnapshot, ManeuverPlan, ManeuverPreview, ManeuverReference, ManeuverInteractionSnapshot, ManeuverEditCommand, ManeuverPredictionPurpose, ManeuverPredictionFeedback } from "../types/maneuvers";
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
  const stateProtocol = "cde2.maneuver-state-delta.v1";
  let stateRevision: number | null = null;
  let craftIndexes = new Map<string, number>();
  let resyncPending = false;
  const preview = shallowRef<ManeuverPreview | null>(null);
  const displayPreview = shallowRef<ManeuverPreview | null>(null);
  const previousDisplayPreview = shallowRef<ManeuverPreview | null>(null);
  const reference = shallowRef<ManeuverReference | null>(null);
  const referenceBodyId = ref("");
  const gestureActive = ref(false);
  const referenceSignature = ref("");
  const visual = ref(false);
  const placementKind = ref<"burn" | "impulse">("impulse");
  let previewTimer: number | null = null;
  let settleTimer: number | null = null;
  let desiredPurpose: ManeuverPredictionPurpose | null = null;
  let generation = 0;
  let editRevision = 0;
  let lastInputAt = 0;
  let lastPreviewSentAt = -Infinity;
  let displayedRevision = -1;
  let displayedCoverage = -Infinity;
  let displayedRequestId = "";
  const predictionFeedback = shallowRef<ManeuverPredictionFeedback>({ purpose: null, phase: "idle", desiredRevision: 0, displayedRevision: -1, gestureActive: false, inputToResultMs: null, requestLatencyMs: null });
  let authoredPlan = false;
  let failedReference = "";
  const token = ref("");
  const previewSignature = ref("");
  const savedPlans = ref<Array<{ id: string; name: string; revision: number }>>([]);
  const selectedSavedId = ref("");
  const pending = new Map<string, { command: string; signature: string; bodyId: string; instance: string; context: number; timer: number;
    assembly: PredictionAssembly;
    purpose: ManeuverPredictionPurpose | null; revision: number; generation: number; selectedId: string; sentAt: number; inputAt: number; onTimeout: () => void; cancelRequested: boolean }>();
  let gesture: { plan: ManeuverPlan; selectedId: string; effective: number; reference: string; mode: "paused" | "scheduled"; replace: boolean; samples: number; horizon: number; display: ManeuverPreview | null } | null = null;
  const unknownDeliveries = new Map<string, string>();
  const selectedSegment = computed(() => draft.value.segments.find((s) => s.id === selectedSegmentId.value) || draft.value.segments[0]!);
  const currentCraft = computed(() => crafts.value.find((c) => c.body_id === draft.value.body_id));
  const targets = computed(() => stream.catalog.filter((body) => capabilities.value.target_ids.includes(body.bodyId || body.id)));
  const viewReferenceBodyId = computed(() => { const body = stream.catalog.find((b) => sameBodyIndex(b.idx, workspace.referenceBodyIdx)); return body ? body.bodyId || body.id : ""; });
  const signature = computed(() => JSON.stringify([draft.value, effectiveTime.value, mode.value, replaceActive.value, samples.value, horizon.value, referenceBodyId.value, viewReferenceBodyId.value]));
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
    if (hard) { displayPreview.value = null; previousDisplayPreview.value = null; reference.value = null; referenceSignature.value = ""; failedReference = ""; stream.setManeuverPreview(null); }
  }
  function feedback(patch: Partial<ManeuverPredictionFeedback> = {}): void {
    predictionFeedback.value = { ...predictionFeedback.value, desiredRevision: editRevision, displayedRevision, gestureActive: gestureActive.value, ...patch };
  }
  function stopScheduling(): void {
    desiredPurpose = null;
    if (previewTimer != null) window.clearTimeout(previewTimer);
    if (settleTimer != null) window.clearTimeout(settleTimer);
    previewTimer = settleTimer = null;
  }
  function queuePreview(immediate = false): void {
    if (!visual.value) return;
    desiredPurpose = gestureActive.value && !immediate ? "interactive" : "confirm";
    feedback({ purpose: desiredPurpose, phase: "queued" });
    if (settleTimer != null) window.clearTimeout(settleTimer);
    settleTimer = null;
    if (immediate) {
      if (previewTimer != null) window.clearTimeout(previewTimer);
      previewTimer = null;
      queueMicrotask(pump);
      return;
    }
    if (gestureActive.value) {
      // Throttle against the previous dispatch. Repeated input must never push
      // this deadline forward, including while an older prediction is running.
      if (previewTimer == null) previewTimer = window.setTimeout(() => { previewTimer = null; pump(); }, Math.max(0, lastPreviewSentAt + 100 - performance.now()));
    }
    settleTimer = window.setTimeout(() => {
      settleTimer = null; desiredPurpose = "confirm"; feedback({ purpose: "confirm", phase: "queued" }); pump();
    }, 250);
  }
  function cancelObsoletePrediction(): void {
    for (const [requestId, request] of pending) {
      if (request.cancelRequested || request.command !== "maneuver.reference" && request.purpose !== "confirm") continue;
      const key = request.command === "maneuver.reference" ? referenceKey.value : signature.value;
      if (request.signature === key && request.generation === generation) continue;
      request.cancelRequested = true;
      // A matching terminal result releases the prediction slot. The separate
      // cancel ACK is never a preview, a flight operation or a new busy lock.
      send("maneuver.cancel_preview", { prediction_request_id: requestId, body_id: request.bodyId });
    }
  }
  watch(signature, () => { editRevision++; lastInputAt = performance.now(); clearPreview(false); feedback(); queuePreview(); cancelObsoletePrediction(); }, { flush: "sync" });
  watch(selectedSegmentId, () => {
    generation++; clearPreview(false); feedback(); queuePreview(); cancelObsoletePrediction();
  }, { flush: "sync" });
  watch(() => [draft.value.id, draft.value.revision, draft.value.body_id, referenceBodyId.value, viewReferenceBodyId.value,
    effectiveTime.value, mode.value, replaceActive.value, samples.value, horizon.value], () => {
    generation++; displayedRevision = -1; displayedCoverage = -Infinity; clearPreview(); feedback(); queuePreview(); cancelObsoletePrediction();
  }, { flush: "sync" });
  watch([referenceKey, canPlan], () => { if (visual.value) queueMicrotask(pump); });

  function send(command: string, fields: UnknownRecord = {}): void {
    const requestId = crypto.randomUUID();
    const result = stream.sendCommand({ type: "command", target: "streamer", command, request_id: requestId,
      ...(command === "maneuver.abort" && stream.tableFrame.streamInfo.sim_core_protocol
        ? { expected_revision: currentCraft.value?.entity_revision } : {}),
      stream_instance_id: instanceId.value, body_id: draft.value.body_id, progress_protocol: predictionProtocol,
      ...(command === "maneuver.status" ? { state_protocol: stateProtocol } : {}), ...fields });
    if (!result.ok) { error.value = result.error || "发送失败"; return; }
    const sentAt = performance.now();
    if (command === "maneuver.preview") lastPreviewSentAt = sentAt;
    const request = { command, assembly: new PredictionAssembly(requestId), signature: command === "maneuver.reference" ? referenceKey.value : signature.value,
      bodyId: draft.value.body_id, instance: instanceId.value, context: contextRevision.value, timer: 0,
      purpose: command === "maneuver.preview" ? fields.purpose as ManeuverPredictionPurpose || "confirm" : null,
      revision: editRevision, generation, selectedId: selectedSegmentId.value, sentAt, inputAt: lastInputAt, onTimeout: () => {}, cancelRequested: false };
    request.onTimeout = () => {
      if (!pending.delete(requestId)) return;
      if (command === "maneuver.cancel_preview") return;
      if (["maneuver.reference","maneuver.preview","maneuver.commit","maneuver.update"].includes(command)) busy.value = false;
      if (request.generation !== generation || request.instance !== instanceId.value || request.context !== contextRevision.value
        || request.signature !== (command === "maneuver.reference" ? referenceKey.value : signature.value)) { pump(); return; }
      if (command === "maneuver.reference") failedReference = request.signature;
      else clearPreview(false);
      error.value = "运行时响应超时，请检查状态后重新预览；确认请求不会自动重发";
      desiredPurpose = null; feedback({ phase: "idle" });
      if (["maneuver.commit","maneuver.update","maneuver.abort"].includes(command)) {
        unknownDeliveries.set(requestId, request.instance);
        error.value = "命令交付状态未知，正在按请求编号核对运行时结果";
        send("maneuver.result", { target_request_id: requestId });
      }
    };
    request.timer = window.setTimeout(request.onTimeout,45000);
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
    const sameInstance = !!nextId && nextId === instanceId.value;
    const nextContext = Number(packet.context_revision || 0);
    const delta = packet.type === "maneuver_state_delta";
    if (delta && (packet.schema !== stateProtocol || nextId !== instanceId.value || stateRevision === null
      || packet.base_state_revision !== stateRevision || packet.state_revision !== stateRevision + 1
      || !Array.isArray(packet.crafts) || packet.crafts.some(row => !isRecord(row) || !craftIndexes.has(String(row.body_id))))) {
      if (!resyncPending) {
        resyncPending = true;
        send("maneuver.status");
      }
      return;
    }
    // Worker table frames repeat the last init metadata. Once authoritative
    // state advances the revision, that older init must not roll it back.
    if (nextId === instanceId.value && nextContext < contextRevision.value) return;
    if (nextId && nextId !== instanceId.value) {
      clearPending(); busy.value = false; runtimeTime.value = 0; crafts.value = [];
      craftIndexes.clear(); stateRevision = null; resyncPending = false;
    }
    if (nextId && (nextId !== instanceId.value || nextContext !== contextRevision.value)) {
      generation++; displayedRevision = -1; displayedCoverage = -Infinity; clearPreview(); feedback({ phase: "idle" });
    }
    if (nextId) instanceId.value = nextId;
    contextRevision.value = nextContext;
    if (isRecord(packet.maneuver_capabilities)) capabilities.value = packet.maneuver_capabilities as unknown as ManeuverCapabilities;
    if (Array.isArray(packet.crafts)) {
      const rows = packet.crafts as CraftManeuverState[];
      if (delta) {
        if (rows.length) {
          const updated = crafts.value.slice();
          for (const row of rows) updated[craftIndexes.get(row.body_id)!] = row;
          crafts.value = updated;
        }
      } else {
        crafts.value = rows;
        craftIndexes = new Map(rows.map((row, index) => [row.body_id, index]));
      }
      if (typeof packet.state_revision === "number") {
        stateRevision = packet.state_revision;
        resyncPending = false;
      }
    }
    const sampledAt = Number(packet.time_s);
    if (Number.isFinite(sampledAt)) {
      // A late subscriber can receive a newer position before the last fuel sample.
      runtimeTime.value = sameInstance && typeof packet.state_revision === "number"
        ? Math.max(runtimeTime.value, sampledAt) : sampledAt;
    }
    if (awaitingPause.value && stream.tableFrame.runtimeTiming.paused) {
      effectiveTime.value = runtimeTime.value;
      awaitingPause.value = false;
      notice.value = "已暂停，可以编辑并预览";
    }
  }

  function handleEvent(packet: InboundPacket): void {
    if (packet.type === "stream_delivery") {
      if (packet.connected) {
        send("maneuver.status");
        for (const [id, instance] of unknownDeliveries) {
          if (instance === packet.stream_instance_id) send("maneuver.result", { target_request_id: id });
        }
      } else {
        stateRevision = null;
        resyncPending = false;
        for (const [id, request] of pending) {
          if (["maneuver.commit", "maneuver.update", "maneuver.abort"].includes(request.command)) unknownDeliveries.set(id, request.instance);
        }
        stopScheduling(); generation++; clearPending(); clearPreview(); busy.value = false;
        notice.value = "运行时交付连接中断，命令交付状态未知；恢复后核对权威状态";
      }
      return;
    }
    if (packet.type === "maneuver_state" || packet.type === "maneuver_state_delta") { applyState(packet); return; }
    if (packet.type === "runtime_timing" && awaitingPause.value && packet.ok === false) { awaitingPause.value = false; error.value = String(packet.error); }
    if (packet.type !== "maneuver_result" && !(packet.type === "command_ack" && packet.ok === false)) return;
    const request = pending.get(String(packet.request_id));
    if (!request || request.command !== packet.command || (packet.body_id && packet.body_id !== request.bodyId)) return;
    if (packet.queued) return;
    packet = request.assembly.accept(packet);
    const progress = packet.progress === true;
    if (!progress) {
      window.clearTimeout(request.timer);
      pending.delete(String(packet.request_id));
      if (["maneuver.reference", "maneuver.preview", "maneuver.commit", "maneuver.update"].includes(request.command)) { busy.value = false; queueMicrotask(pump); }
    } else {
      window.clearTimeout(request.timer);
      request.timer = window.setTimeout(request.onTimeout,45000);
    }
    if (request.command === "maneuver.cancel_preview") return;
    // A reference query anchors node geometry; only its complete result applies.
    if (progress && request.command === "maneuver.reference") return;
    const prediction = ["maneuver.preview", "maneuver.reference"].includes(request.command);
    const interactive = request.purpose === "interactive";
    if (prediction && (request.generation !== generation || request.bodyId !== draft.value.body_id || request.selectedId !== selectedSegmentId.value
      || request.instance !== instanceId.value || request.context !== contextRevision.value
      || packet.stream_instance_id !== instanceId.value || packet.context_revision !== contextRevision.value
      || effectiveTime.value < runtimeTime.value
      || packet.edit_revision != null && packet.edit_revision !== request.revision
      || request.command === "maneuver.preview" && packet.purpose != null && packet.purpose !== request.purpose
      || (interactive ? !gestureActive.value : request.signature !== (request.command === "maneuver.reference" ? referenceKey.value : signature.value)))) return;
    if (request.command === "maneuver.load" && (gestureActive.value || request.signature !== signature.value)) {
      notice.value = "装载期间草稿已进入编辑，已保留当前草稿；需要时重新装载"; return;
    }
    if (packet.ok === false) {
      if (interactive && request.signature !== signature.value) return;
      if (request.command === "maneuver.reference") failedReference = request.signature;
      else clearPreview(false);
      feedback({ phase: "idle" }); error.value = String(packet.error || packet.code || "机动请求失败"); return;
    }
    const committedDisplay = displayPreview.value;
    if (isRecord(packet.state)) applyState(packet.state);
    if (request.command === "maneuver.result") {
      unknownDeliveries.delete(String(packet.target_request_id));
      notice.value = packet.delivery_status === "known" ? "已找回原请求结果并同步权威状态" : "结果已超出重放窗口；已同步权威状态，请核对执行记录，命令不会自动重发";
      if (isRecord(packet.result) && packet.result.ok === false) error.value = String(packet.result.error || "原请求未成功");
      else error.value = "";
    } else if (request.command === "maneuver.reference") {
      reference.value = packet.reference as unknown as ManeuverReference; referenceSignature.value = request.signature; failedReference = "";
    } else if (request.command === "maneuver.preview") {
      if (!isRecord(packet.preview)) return;
      const result = copyTrajectoryView(packet.preview, { purpose: request.purpose || "confirm", edit_revision: request.revision,
        snapshot_id: String(packet.snapshot_id || "") }) as unknown as ManeuverPreview;
      const coverage = result.coverage_end_s ?? result.times_s.at(-1) ?? -Infinity;
      // Cumulative chunks replace geometry; delayed/duplicate chunks can never
      // restore an older edit or shorten coverage already shown for this edit.
      if (request.revision < displayedRevision || String(packet.request_id) === displayedRequestId && coverage < displayedCoverage) return;
      if (String(packet.request_id) !== displayedRequestId && displayPreview.value) {
        const previousEnd = previousDisplayPreview.value?.coverage_end_s ?? previousDisplayPreview.value?.times_s.at(-1) ?? -Infinity;
        const currentEnd = displayPreview.value.coverage_end_s ?? displayPreview.value.times_s.at(-1) ?? -Infinity;
        if (currentEnd >= previousEnd) previousDisplayPreview.value = displayPreview.value;
      }
      displayPreview.value = result;
      displayedRevision = request.revision; displayedCoverage = coverage; displayedRequestId = String(packet.request_id);
      feedback({ purpose: request.purpose, phase: progress ? "progress" : "ready", inputToResultMs: performance.now() - request.inputAt, requestLatencyMs: performance.now() - request.sentAt });
      if (!interactive && !progress && result.complete !== false && request.signature === signature.value) {
        preview.value = result;
        previousDisplayPreview.value = null;
        token.value = String(packet.preview_token || ""); previewSignature.value = request.signature;
      }
      const body = stream.catalog.find((b) => (b.bodyId || b.id) === request.bodyId);
      const factor = Number(stream.tableFrame.streamInfo.position_scale ?? 1) / Number(capabilities.value.meters_per_unit ?? 1);
      if (!visual.value) stream.setManeuverPreview({ type: "maneuver_preview_display", body_id: request.bodyId, source_index: body?.idx,
        trail: { kind: "native_preview", points: (result.tracks_m[request.bodyId] || []).map((p, i) => [result.times_s[i], ...p.map((v) => v * factor)]) } });
      notice.value = interactive ? "交互轨迹已更新；结束编辑后生成完整预览" : progress ? "正在扩展完整预览覆盖范围" : "预览就绪，请检查轨迹与耗油后确认";
    } else if (["maneuver.commit", "maneuver.update"].includes(request.command)) {
      stopScheduling(); clearPreview(); displayPreview.value = committedDisplay; notice.value = "计划已由运行时确认";
    } else if (request.command === "maneuver.list") savedPlans.value = packet.plans as typeof savedPlans.value;
    else if (request.command === "maneuver.load") importPlan(packet.plan);
    else if (request.command === "maneuver.save") { notice.value = "方案已保存"; send("maneuver.list"); }
  }

  watch(() => stream.eventSerial, () => { if (stream.lastEvent) handleEvent(stream.lastEvent); }, { flush: "sync" });
  watch(() => stream.tableFrame.streamInfo, (info) => { if (info.stream_instance_id) applyState(info); });
  watch(() => stream.connectionEpoch, () => {
    send("maneuver.status");
    for (const [id, instance] of unknownDeliveries) {
      if (instance === instanceId.value) send("maneuver.result", { target_request_id: id });
    }
  });
  watch(() => stream.status, (status) => {
    if (status !== "connected") {
      stateRevision = null;
      resyncPending = false;
      for (const [id, request] of pending) {
        if (["maneuver.commit", "maneuver.update", "maneuver.abort"].includes(request.command)) unknownDeliveries.set(id, request.instance);
      }
      stopScheduling(); generation++;
      clearPreview(); clearPending(); busy.value = false; awaitingPause.value = false; feedback({ phase: "idle" });
      notice.value = unknownDeliveries.size ? "命令交付状态未知；连接恢复后按请求编号核对，不会自动重发" : "连接恢复后将查询运行时；未确认的请求不会自动重发";
    }
  });
  watch(() => stream.tableFrame.authoritativeTime ?? stream.tableFrame.simTime, (t) => {
    runtimeTime.value = Math.max(runtimeTime.value, t);
  });
  watch(runtimeTime, (time) => { if (time > effectiveTime.value) { clearPreview(false); stopScheduling(); feedback({ phase: "idle" }); } }, { flush: "sync" });
  watch(() => stream.tableFrame.runtimeTiming.paused, (paused) => {
    if (paused && awaitingPause.value) send("maneuver.status");
  });

  function bindTarget(bodyId: string): void {
    draft.value.body_id = bodyId;
    draft.value.scene_frame = capabilities.value.scene_frame;
    if (stream.tableFrame.streamInfo.sim_core_protocol) send("maneuver.status");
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
  function requestPreview(purpose: ManeuverPredictionPurpose = "confirm"): void {
    if (!canPreview.value) { error.value = "先选择可机动飞船，并暂停规划或指定未来生效时刻"; return; }
    if (mode.value === "paused") effectiveTime.value = runtimeTime.value;
    if (mode.value === "scheduled" && effectiveTime.value <= runtimeTime.value) { error.value = "请选择未来的点火或修改生效时刻"; return; }
    clearPreview(false);
    desiredPurpose = null;
    if (previewTimer != null) window.clearTimeout(previewTimer);
    previewTimer = null;
    feedback({ purpose, phase: "running" });
    send("maneuver.preview", { plan: clonePlan(draft.value), effective_time_s: effectiveTime.value,
      reference_body_id: referenceBodyId.value, view_reference_body_id: viewReferenceBodyId.value,
      replace_active: replaceActive.value, samples: samples.value, horizon_s: horizon.value,
      purpose, edit_revision: editRevision, selected_node_id: selectedSegmentId.value });
  }
  function pump(): void {
    if (!visual.value || busy.value || !canPlan.value || effectiveTime.value < runtimeTime.value) return;
    if (desiredPurpose && draft.value.segments.length) {
      if (desiredPurpose === "confirm" && token.value && previewSignature.value === signature.value) { desiredPurpose = null; feedback({ purpose: "confirm", phase: "ready" }); return; }
      if (desiredPurpose === "interactive" && performance.now() < lastPreviewSentAt + 100) {
        if (previewTimer == null) previewTimer = window.setTimeout(() => { previewTimer = null; pump(); }, lastPreviewSentAt + 100 - performance.now());
        return;
      }
      if (desiredPurpose === "confirm" && settleTimer != null && !gestureActive.value) return;
      requestPreview(desiredPurpose); return;
    }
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
    subscribe(listener) { return watch([signature, preview, displayPreview, selectedSegmentId, canConfirm, error], () => listener(editor.snapshot()), { immediate: true }); },
    selectNode(id) { if (draft.value.segments.some((s) => s.id === id)) selectedSegmentId.value = id; },
    addNode(timeS, kind) {
      if (!Number.isFinite(timeS) || timeS < effectiveTime.value) throw new Error("无效节点时刻");
      if (draft.value.segments.length >= 128) throw new Error("一个计划最多包含 128 个机动节点");
      const segment = newSegment(kind, timeS - effectiveTime.value);
      validatePlacement(draft.value.segments,segment);
      draft.value.segments.push(segment); draft.value.segments.sort((a, b) => a.start_s - b.start_s);
      selectedSegmentId.value = segment.id; return segment.id;
    },
    removeNode(id) {
      const index = draft.value.segments.findIndex(s => s.id === id);
      draft.value.segments = draft.value.segments.filter((s) => s.id !== id);
      if (selectedSegmentId.value === id) selectedSegmentId.value = draft.value.segments[Math.min(index,draft.value.segments.length-1)]?.id || "";
    },
    setNodeTime(id, timeS) {
      const s = draft.value.segments.find((s) => s.id === id);
      if (!s || !Number.isFinite(timeS) || timeS < effectiveTime.value) throw new Error("无效节点时刻");
      validatePlacement(draft.value.segments,{...s,start_s:timeS-effectiveTime.value});
      s.start_s = timeS-effectiveTime.value;
    },
    setNodeDeltaV(id, v, referenceBodyId) { const s = draft.value.segments.find((s) => s.id === id); if (!s || s.kind !== "impulse") throw new Error("Δv 手柄用于脉冲节点"); const vector: [number, number, number] = [v.radial, v.prograde, v.normal]; const magnitude = Math.hypot(...vector); if (!Number.isFinite(magnitude) || !referenceBodyId) throw new Error("无效 Δv 或参考天体"); const direction = magnitude ? unitVector(vector) : [0, 1, 0] as [number, number, number]; s.delta_v_m_s = magnitude; s.direction = { ...s.direction, mode: "frame", frame: "RTN", reference_body_id: referenceBodyId, vector: direction }; },
    setNodeDirection(id, direction) { const s = draft.value.segments.find((s) => s.id === id); if (s) s.direction = clonePlan(direction); },
    beginGesture() {
      if (gesture) throw new Error("已有编辑操作进行中");
      generation++; gestureActive.value = true; feedback();
      gesture = { plan: clonePlan(draft.value), selectedId: selectedSegmentId.value, effective: effectiveTime.value, reference: referenceBodyId.value, mode: mode.value, replace: replaceActive.value, samples: samples.value, horizon: horizon.value, display: displayPreview.value };
    },
    cancelGesture() {
      generation++; stopScheduling();
      const canceled = gesture;
      if (canceled) {
        draft.value = canceled.plan; selectedSegmentId.value = canceled.selectedId; effectiveTime.value = canceled.effective;
        referenceBodyId.value = canceled.reference; mode.value = canceled.mode; replaceActive.value = canceled.replace;
        samples.value = canceled.samples; horizon.value = canceled.horizon;
      }
      clearPreview(false); displayPreview.value = canceled?.display || null; previousDisplayPreview.value = null;
      displayedRevision = -1; displayedCoverage = -Infinity;
      gesture = null; gestureActive.value = false; feedback(); queuePreview(true);
    },
    endGesture() { gesture = null; gestureActive.value = false; feedback(); queuePreview(true); },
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
  function interactionRenderSnapshot(): ManeuverInteractionSnapshot {
    return { schema: "cde2.maneuver-editor.v1", plan: clonePlan(draft.value), effectiveTimeS: effectiveTime.value,
      selectedSegmentId: selectedSegmentId.value, nodes: nodes.value, preview: preview.value, canConfirm: canConfirm.value, error: error.value,
      version: 0, online: stream.isConnected, gestureOwner: "", visual: visual.value, placementKind: placementKind.value,
      mode: mode.value, replaceActive: replaceActive.value, referenceBodyId: referenceBodyId.value, viewReferenceBodyId: viewReferenceBodyId.value,
      reference: reference.value, referenceFresh: referenceSignature.value === referenceKey.value,
      displayPreview: displayPreview.value, previousDisplayPreview: previousDisplayPreview.value, predictionFeedback: predictionFeedback.value,
      previewStale: !preview.value, canPreview: canPreview.value, planningReady: canPlan.value,
      busy: busy.value, awaitingPause: awaitingPause.value, runtimeTime: runtimeTime.value, instanceId: instanceId.value,
      contextRevision: contextRevision.value, capabilities: clonePlan(capabilities.value), samples: samples.value, horizon: horizon.value,
      metersToRaw: Number(stream.tableFrame.streamInfo.position_scale ?? 1)/Number(capabilities.value.meters_per_unit ?? 1),
      targets: targets.value.map((b) => ({ id: b.bodyId || b.id, label: b.id })),
      bodies: stream.catalog.map((b) => ({ id: b.bodyId || b.id, label: b.id })), currentCraft: currentCraft.value ? clonePlan(currentCraft.value) : null,
      active: !!active.value, notice: notice.value, savedPlans: clonePlan(savedPlans.value) };
  }
  function interactionSnapshot(): ManeuverInteractionSnapshot { return clonePlan(interactionRenderSnapshot()); }
  function applyEdit(command: ManeuverEditCommand): unknown {
    if (!["begin","end","cancel"].includes(command.op)) error.value = "";
    if (visual.value && ["add","time","delta","direction","duration","segment","convert"].includes(command.op) && !canPlan.value)
      throw new Error("等待运行时确认暂停，或选择运行中预约后编辑");
    if (["add","remove","time","delta","direction","duration","segment","convert","new","import","remaining","load"].includes(command.op)) authoredPlan = true;
    switch (command.op) {
      case "begin": editor.beginGesture(); break;
      case "end": editor.endGesture(); break;
      case "cancel": editor.cancelGesture(); break;
      case "select": editor.selectNode(command.id); if (selectedSegment.value?.direction.reference_body_id) referenceBodyId.value = selectedSegment.value.direction.reference_body_id; break;
      case "add": {
        const offset = command.time-effectiveTime.value;
        if (draft.value.segments.some((s) => s.kind === "burn" ? offset >= s.start_s && offset < s.start_s+s.duration_s : Math.abs(offset-s.start_s)<1e-9)) throw new Error("此时刻已有机动，请选择相邻轨道上的时刻");
        if (visual.value && !referenceBodyId.value) throw new Error("请先选择参考天体");
        const id = editor.addNode(command.time,command.kind);
        if (visual.value && command.kind === "impulse") editor.setNodeDeltaV(id,{radial:0,prograde:0,normal:0},referenceBodyId.value);
        if (visual.value && command.kind === "burn") {
          const segment = draft.value.segments.find(s => s.id === id)!;
          editor.setNodeDirection(id,{...segment.direction,mode:"frame",frame:"RTN",reference_body_id:referenceBodyId.value,vector:[0,1,0]});
        }
        return id;
      }
      case "remove": editor.removeNode(command.id); break;
      case "time": {
        editor.setNodeTime(command.id,command.time); break;
      }
      case "delta": editor.setNodeDeltaV(command.id,{radial:command.value[0],prograde:command.value[1],normal:command.value[2]},command.reference); break;
      case "direction": {
        const segment = draft.value.segments.find(s => s.id === command.id);
        if (!segment || segment.kind !== "burn" || segment.direction.mode !== "frame" || segment.direction.frame !== "RTN"
          || !command.reference) throw new Error("方向手柄用于 RTN 燃烧段");
        editor.setNodeDirection(command.id,{...segment.direction,reference_body_id:command.reference,vector:unitVector(command.value)});
        break;
      }
      case "duration": {
        const segment = draft.value.segments.find(s => s.id === command.id);
        if (!segment || segment.kind !== "burn") throw new Error("请选择燃烧段");
        const resized = clonePlan(segment);
        resizeSegment(resized,command.duration); validatePlacement(draft.value.segments,resized);
        Object.assign(segment,resized); break;
      }
      case "segment": {
        const segment = draft.value.segments.find((s) => s.id === command.id);
        if (!segment) throw new Error("节点已不存在");
        const patch = clonePlan(command.patch);
        delete patch.id; delete patch.kind;
        validatePlacement(draft.value.segments,{...segment,...patch});
        Object.assign(segment,patch); break;
      }
      case "settings": {
        const p = command.patch;
        if (p.placementKind !== undefined) placementKind.value = p.placementKind;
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
      case "visual": visual.value = command.enabled; if (command.enabled) { if (!authoredPlan && !active.value) newDraft(true); stream.setManeuverPreview(null); chooseReference(); if (mode.value === "paused") pauseAndPlan(); else pump(); } else { generation++; stopScheduling(); clearPreview(false); feedback({ phase: "idle" }); } break;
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
    editor, interactionSnapshot, interactionRenderSnapshot, applyEdit, visual, bindTarget, useFocus, pauseAndPlan, requestPreview, confirm, editRemaining, newDraft, importPlan,
    save: () => send("maneuver.save", { plan: clonePlan(draft.value) }), listSaved: () => send("maneuver.list"),
    loadSaved: () => send("maneuver.load", { plan_id: selectedSavedId.value }) };
});
