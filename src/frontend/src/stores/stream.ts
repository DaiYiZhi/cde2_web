import { computed, markRaw, ref, shallowRef } from "vue";
import { defineStore } from "pinia";
import { LIVE_STATE_FORMAT, KINEMATIC_FORMAT } from "../domain/liveStateWire";
import { TrailPatchReader } from "../domain/viewerTrailDelivery";
import StreamStoreWorker from "../workers/streamStore.worker.ts?worker";
import type {
  BodyMetadata,
  CommandDispatchResult,
  ConnectionStatus,
  DashboardCommand,
  InboundPacket,
  TableFrame,
  UnknownRecord,
  ViewerFrame,
  WorkerConfig,
  WorkerRequest,
} from "../types/dashboard";
import { isInboundPacket, isRecord, isWorkerResponse } from "../types/dashboard";

const EMPTY_TIMING = { time_scale: 1, output_fps: 30, dt_out: 1 / 30, paused: false };
const EMPTY_TABLE: TableFrame = {
  catalogVersion: 0,
  bodyState: {},
  bodyOrbit: {},
  displayBodyState: {},
  displayBodyOrbit: {},
  displayFrames: {},
  simTime: 0,
  G: 1,
  streamInfo: {},
  runtimeTiming: EMPTY_TIMING,
  totalHistoryPoints: 0,
  futureAvailableHorizon: 0,
  futureDt: 0,
  futureSourceTime: 0,
  energyHistory: [],
};

export const useStreamStore = defineStore("stream", () => {
  const status = ref<ConnectionStatus>("disconnected");
  const catalog = shallowRef<BodyMetadata[]>([]);
  const catalogUpdateCount = ref(0);
  const tableFrame = shallowRef<TableFrame>(EMPTY_TABLE);
  const viewerFrame = shallowRef<ViewerFrame | null>(null);
  const lastEvent = shallowRef<InboundPacket | null>(null);
  const eventSerial = ref(0);
  const lastError = ref("");
  const connectionEpoch = ref(0);

  let worker: Worker | null = null;
  let ackFrame: number | null = null;
  let ackSequence = 0;
  const history = new TrailPatchReader(), future = new TrailPatchReader(), maneuvers = new TrailPatchReader();
  let socket: WebSocket | null = null;
  let reconnectTimer: number | null = null;
  let reconnectEnabled = false;
  let socketGeneration = 0;
  const exportRequests = new Map<string, { resolve: (snapshot: UnknownRecord) => void; reject: (error: Error) => void; timer: number }>();

  const isConnected = computed(() => status.value === "connected" && socket?.readyState === WebSocket.OPEN);

  function postWorker(message: WorkerRequest, transfers: Transferable[] = []): void {
    worker?.postMessage(message, transfers);
  }

  function handleWorkerMessage(value: unknown): void {
    if (!isWorkerResponse(value)) {
      lastError.value = "Worker returned an invalid message";
      return;
    }
    if (value.type === "viewer_frame") {
      const frame = value.frame;
      try {
        frame.historySegments = history.decode(frame.historySegments);
        frame.futureSegments = future.decode(frame.futureSegments);
        frame.maneuverSegments = maneuvers.decode(frame.maneuverSegments);
      } catch (error) {
        lastError.value = String(error);
        postWorker({ type: "enable_trail_patches", displayClock: true });
        postWorker({ type: "request_viewer" });
        return;
      }
      viewerFrame.value = markRaw(frame);
      if (value.sequence !== undefined) {
        ackSequence = value.sequence;
        if (ackFrame == null) ackFrame = requestAnimationFrame(() => {
          ackFrame = null;
          postWorker({ type: "viewer_frame_ack", sequence: ackSequence });
        });
      }
      return;
    }
    if (value.type === "table_frame") {
      if (Array.isArray(value.bodies)) {
        catalog.value = markRaw(value.bodies.slice());
        catalogUpdateCount.value += 1;
      }
      const { type: _type, bodies: _bodies, ...frame } = value;
      tableFrame.value = markRaw(frame as TableFrame);
      return;
    }
    if (value.type === "event") {
      if (value.event.type === "kinematic_received") {
        if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(value.event));
        return;
      }
      if (value.event.type === "sim_core_replay") {
        sendCommand({ type: "command", target: "streamer", command: "sim_core.events", command_id: crypto.randomUUID(),
          stream_instance_id: value.event.stream_instance_id, after_sequence: value.event.after_sequence });
        return;
      }
      lastEvent.value = markRaw(value.event);
      eventSerial.value += 1;
      return;
    }
    if (value.type === "parse_error") {
      lastError.value = value.error;
      lastEvent.value = { type: "command_ack", ok: false, command: "parse", error: value.error };
      eventSerial.value += 1;
      return;
    }
    const requestId = value.requestId;
    if (!requestId) return;
    const pending = exportRequests.get(requestId);
    if (!pending) return;
    window.clearTimeout(pending.timer);
    exportRequests.delete(requestId);
    pending.resolve(value.snapshot);
  }

  function initializeWorker(): void {
    if (worker) return;
    worker = markRaw(new StreamStoreWorker());
    postWorker({ type: "enable_trail_patches", displayClock: true });
    worker.onmessage = (event: MessageEvent<unknown>) => handleWorkerMessage(event.data);
    worker.onerror = (event: ErrorEvent) => {
      lastError.value = event.message || "Stream worker failed";
    };
  }

  function ingestWebSocketData(data: unknown, generation: number): void {
    if (!worker || generation !== socketGeneration) return;
    if (typeof data === "string") {
      postWorker({ type: "ingest", text: data });
      return;
    }
    if (data instanceof ArrayBuffer) {
      postWorker({ type: "ingest_binary", buffer: data }, [data]);
      return;
    }
    if (data instanceof Blob) {
      void data.arrayBuffer().then((buffer) => {
        if (generation === socketGeneration) postWorker({ type: "ingest_binary", buffer }, [buffer]);
      }).catch((error: unknown) => {
        lastError.value = error instanceof Error ? error.message : String(error);
      });
      return;
    }
    lastError.value = `Unsupported WebSocket payload: ${Object.prototype.toString.call(data)}`;
  }

  function websocketUrl(): string {
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${protocol}//${window.location.host}/ws`;
  }

  function clearReconnect(): void {
    if (reconnectTimer != null) window.clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }

  function scheduleReconnect(): void {
    if (!reconnectEnabled || reconnectTimer != null) return;
    reconnectTimer = window.setTimeout(() => {
      reconnectTimer = null;
      connect();
    }, 2_000);
  }

  function connect(): void {
    initializeWorker();
    clearReconnect();
    reconnectEnabled = true;
    socketGeneration += 1;
    const generation = socketGeneration;
    socket?.close();
    status.value = "connecting";
    try {
      const next = markRaw(new WebSocket(websocketUrl()));
      next.binaryType = "arraybuffer";
      next.onopen = () => {
        if (generation !== socketGeneration) return;
        next.send(JSON.stringify({ type: "display_subscribe", state_format: LIVE_STATE_FORMAT,
          kinematic_format: KINEMATIC_FORMAT, frame_credit: 1 }));
        status.value = "connected";
        lastError.value = "";
        connectionEpoch.value += 1;
      };
      next.onmessage = (event: MessageEvent<unknown>) => ingestWebSocketData(event.data, generation);
      next.onerror = () => {
        if (generation === socketGeneration) status.value = "error";
      };
      next.onclose = () => {
        if (generation !== socketGeneration) return;
        socket = null;
        status.value = "disconnected";
        scheduleReconnect();
      };
      socket = next;
    } catch (error: unknown) {
      lastError.value = error instanceof Error ? error.message : String(error);
      status.value = "error";
      scheduleReconnect();
    }
  }

  function sendCommand(command: DashboardCommand): CommandDispatchResult {
    if (!isRecord(command) || command.type !== "command" || typeof command.command !== "string") {
      return { ok: false, command: "unknown", error: "invalid command payload" };
    }
    if (!socket || socket.readyState !== WebSocket.OPEN) {
      return { ok: false, command: command.command, error: "websocket is not connected" };
    }
    try {
      const info = tableFrame.value.streamInfo;
      socket.send(JSON.stringify(info.sim_core_protocol
        ? { command_id: command.request_id || crypto.randomUUID(), stream_instance_id: info.stream_instance_id, ...command }
        : command));
      return { ok: true, command: command.command };
    } catch (error: unknown) {
      return { ok: false, command: command.command, error: error instanceof Error ? error.message : String(error) };
    }
  }

  function configure(config: WorkerConfig): void {
    initializeWorker();
    postWorker({ type: "configure", config });
  }

  function setSeekPreview(targetTime: number | null): void {
    postWorker({ type: "set_seek_preview", targetTime });
  }

  function setRenderOrigin(origin: [number, number, number]): void {
    postWorker({ type: "set_render_origin", origin });
  }

  function setTessellationScale(unitsPerPx: number): void {
    postWorker({ type: "set_tessellation_scale", unitsPerPx });
  }

  function setManeuverPreview(packet: UnknownRecord | null): void {
    postWorker({ type: "set_maneuver_preview", packet });
  }

  function clearHistory(): void {
    postWorker({ type: "clear_history" });
  }

  function compactHistory(): void {
    postWorker({ type: "compact_history" });
  }

  function exportState(): Promise<UnknownRecord> {
    initializeWorker();
    const requestId = `export_${Date.now().toString(36)}_${Math.random().toString(36).slice(2)}`;
    return new Promise((resolve, reject) => {
      const timer = window.setTimeout(() => {
        exportRequests.delete(requestId);
        reject(new Error("worker snapshot timed out"));
      }, 1_500);
      exportRequests.set(requestId, { resolve, reject, timer });
      postWorker({ type: "export_state", requestId });
    });
  }

  function importState(snapshot: unknown): void {
    if (isRecord(snapshot)) postWorker({ type: "import_state", snapshot });
  }

  function acceptExternalEvent(value: unknown): void {
    if (!isInboundPacket(value)) return;
    lastEvent.value = markRaw(value);
    eventSerial.value += 1;
  }

  function dispose(): void {
    reconnectEnabled = false;
    clearReconnect();
    socketGeneration += 1;
    const current = socket;
    socket = null;
    if (current) {
      current.onclose = null;
      current.close();
    }
    if (ackFrame != null) cancelAnimationFrame(ackFrame);
    ackFrame = null;
    worker?.terminate();
    worker = null;
    for (const pending of exportRequests.values()) {
      window.clearTimeout(pending.timer);
      pending.reject(new Error("stream store disposed"));
    }
    exportRequests.clear();
    status.value = "disconnected";
  }

  return {
    status,
    isConnected,
    catalog,
    catalogUpdateCount,
    tableFrame,
    viewerFrame,
    lastEvent,
    eventSerial,
    lastError,
    connectionEpoch,
    initializeWorker,
    connect,
    sendCommand,
    configure,
    setRenderOrigin,
    setTessellationScale,
    setSeekPreview,
    setManeuverPreview,
    clearHistory,
    compactHistory,
    exportState,
    importState,
    acceptExternalEvent,
    dispose,
  };
});
