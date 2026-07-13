import { computed, ref } from "vue";
import { defineStore } from "pinia";
import type { CommandDispatchResult, InboundPacket, UiEvent } from "../types/dashboard";
import { formatNumber } from "../domain/dashboard";

const MAX_EVENTS = 500;
const DISPLAY_EVENTS = 50;

function safeSummary(packet: InboundPacket): string {
  const entries = Object.entries(packet)
    .filter(([key]) => !["type", "trail", "final_state"].includes(key))
    .slice(0, 5)
    .map(([key, value]) => `${key}=${typeof value === "object" ? "[data]" : String(value)}`);
  return entries.join(" | ") || "event received";
}

function describe(packet: InboundPacket): Pick<UiEvent, "label" | "detail"> {
  if (packet.type === "collision") {
    return { label: `t=${formatNumber(packet.t, 3)}`, detail: `collision: body ${String(packet.p1 ?? "?")} → body ${String(packet.p2 ?? "?")}` };
  }
  if (packet.type === "command_ack") {
    return { label: "cmd", detail: `${packet.ok ? "ok" : "failed"}: ${String(packet.command || "command")}${packet.error ? ` | ${packet.error}` : ""}` };
  }
  if (packet.type === "runtime_timing") {
    return { label: "time", detail: `${packet.ok === false ? "failed" : "ok"}: ${packet.paused ? "paused" : "run"} ${formatNumber(packet.time_scale, 4)}x @ ${formatNumber(packet.output_fps, 3)} fps${packet.error ? ` | ${packet.error}` : ""}` };
  }
  if (packet.type === "runtime_seek") {
    const target = Number.isFinite(Number(packet.target_time)) ? `t=${formatNumber(packet.target_time, 3)}` : "queued";
    const delta = Number.isFinite(Number(packet.delta_seconds)) ? ` +${formatNumber(packet.delta_seconds, 3)}s` : "";
    return { label: "seek", detail: `${packet.ok === false ? "failed" : "ok"}: ${target}${delta}${packet.paused ? " paused" : ""}${packet.error ? ` | ${packet.error}` : ""}` };
  }
  const maneuverLabels: Record<string, string> = { maneuver_plan: "plan", maneuver_commit: "burn", maneuver_complete: "done" };
  if (packet.type in maneuverLabels) {
    return { label: maneuverLabels[packet.type]!, detail: `${packet.ok === false ? "failed" : "ok"}: ${String(packet.command || packet.type)} ${String(packet.body_id || "")}${packet.error ? ` | ${packet.error}` : ""}` };
  }
  return { label: packet.type || "event", detail: safeSummary(packet) };
}

export const useEventsStore = defineStore("events", () => {
  const events = ref<UiEvent[]>([]);
  let nextId = 1;

  const recentEvents = computed(() => events.value.slice(-DISPLAY_EVENTS));

  function append(packet: InboundPacket): UiEvent {
    const description = describe(packet);
    const event: UiEvent = {
      id: nextId++,
      type: packet.type,
      ok: packet.ok,
      raw: packet,
      ...description,
    };
    events.value.push(event);
    if (events.value.length > MAX_EVENTS) events.value.splice(0, events.value.length - MAX_EVENTS);
    return event;
  }

  function appendDispatch(result: CommandDispatchResult): UiEvent {
    return append({ type: "command_ack", ok: result.ok, command: result.command, error: result.error });
  }

  function clear(): void {
    events.value = [];
  }

  return { events, recentEvents, append, appendDispatch, clear };
});
