import { isRecord, type InboundPacket, type UnknownRecord } from "../types/dashboard";
import { sealTrajectoryEvents, trajectoryView, type TrajectoryChunk } from "./trajectoryChunks";
import type { Vector3 } from "../types/maneuvers";

export const predictionProtocol = "cde2.prediction-chunks.v1";

/** One request owns one bounded generation. A failed/finished generation stays closed. */
export class PredictionAssembly {
  private generation: string | null = null;
  private sequence = 0;
  private ids: string[] = [];
  private required: string[] = [];
  private chunks: TrajectoryChunk[] = [];
  private count = 0;
  private start = 0;
  private end = -Infinity;
  private closed = false;
  private physics: string | undefined;
  private sampling: string | undefined;
  constructor(private readonly job: string) {}

  accept(packet: InboundPacket): InboundPacket {
    const descriptor = packet.trajectory;
    if (!isRecord(descriptor)) return packet; // Legacy complete baseline.
    const key = packet.command === "maneuver.reference" ? "reference" : "preview";
    const value = packet[key];
    try {
      if (this.closed || descriptor.schema !== predictionProtocol || descriptor.job_id !== this.job
          || typeof descriptor.generation !== "string" || descriptor.sequence !== this.sequence || !isRecord(value)) throw Error();
      const ids = descriptor.body_ids, required = descriptor.required_ids;
      if (!Array.isArray(ids) || !ids.every((x) => typeof x === "string") || new Set(ids).size !== ids.length
          || !Array.isArray(required) || !required.every((x) => ids.includes(x))) throw Error();
      if (this.generation === null) {
        this.generation = descriptor.generation; this.ids = ids; this.required = required;
        this.physics = value.trajectory_id as string | undefined;
        this.sampling = value.sampling_kind as string | undefined;
      }
      if (this.generation !== descriptor.generation || JSON.stringify(ids) !== JSON.stringify(this.ids)
          || JSON.stringify(required) !== JSON.stringify(this.required)
          || value.trajectory_id !== this.physics || value.sampling_kind !== this.sampling) throw Error();
      const coverage = descriptor.coverage;
      if (!Array.isArray(coverage) || coverage.length !== 2 || !coverage.every(Number.isFinite)) throw Error();
      if (descriptor.kind === "chunk") {
        const times = value.times_s;
        if (descriptor.start_index !== this.count || !Array.isArray(times) || !times.length
            || !times.every(Number.isFinite) || (this.count+times.length)*Math.max(1, ids.length) > 262144
            || times.some((t, i) => t < (i ? times[i-1] : this.end))
            || times[0] !== coverage[0] || times.at(-1) !== coverage[1]) throw Error();
        const block: TrajectoryChunk = { times_s: Object.freeze(times.slice()) as number[], tracks_m: {}, velocities_m_s: {} };
        if (value.sample_kinds !== undefined) {
          if (!Array.isArray(value.sample_kinds) || value.sample_kinds.length !== times.length
              || !value.sample_kinds.every(kind => [0, 1, 2, 3].includes(kind))) throw Error();
          block.sample_kinds = Object.freeze(value.sample_kinds.slice()) as number[];
        }
        for (const [field, target, entities] of [["tracks_m", block.tracks_m, ids], ["velocities_m_s", block.velocities_m_s, required]] as const) {
          const source = value[field];
          if (!isRecord(source) || Object.keys(source).length !== entities.length) throw Error();
          for (const id of entities) {
            const rows = source[id];
            if (!Array.isArray(rows) || rows.length !== times.length
                || !rows.every((p) => Array.isArray(p) && p.length === 3 && p.every(Number.isFinite))) throw Error();
            target[id] = Object.freeze(rows.map(p => Object.freeze(p.slice()))) as unknown as Vector3[];
          }
          Object.freeze(target);
        }
        if (!this.count) this.start = times[0]!;
        this.end = times.at(-1)!;
        this.count += times.length; this.sequence++;
        this.chunks.push(Object.freeze(block));
      } else {
        if (descriptor.kind !== "final" || descriptor.total_points !== this.count || !this.count
            || coverage[0] !== this.start || coverage[1] !== this.end) throw Error();
        this.closed = true;
      }
      const { times_s: _times, sample_kinds: _kinds, tracks_m: _tracks, velocities_m_s: _velocities, ...metadata } = value;
      metadata.trajectory_events = sealTrajectoryEvents(value.trajectory_events, ids, this.count*Math.max(1, ids.length));
      const result: UnknownRecord = trajectoryView({ ...metadata, coverage_start_s: this.start, coverage_end_s: this.end }, this.chunks);
      return { ...packet, [key]: result };
    } catch {
      this.closed = true; this.chunks = []; this.count = 0;
      return { ...packet, ok: false, progress: false, preview_token: undefined,
        code: "prediction_delivery_incomplete", error: "轨迹交付不完整或已过期，请重新预览" };
    }
  }
}
