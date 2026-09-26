import { isRecord, type InboundPacket, type UnknownRecord } from "../types/dashboard";

export const predictionProtocol = "cde2.prediction-chunks.v1";

/** One request owns one bounded generation. A failed/finished generation stays closed. */
export class PredictionAssembly {
  private generation: string | null = null;
  private sequence = 0;
  private ids: string[] = [];
  private required: string[] = [];
  private times: number[] = [];
  private tracks: Record<string, number[][]> = Object.create(null);
  private velocities: Record<string, number[][]> = Object.create(null);
  private closed = false;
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
        for (const id of ids) this.tracks[id] = [];
        for (const id of required) this.velocities[id] = [];
      }
      if (this.generation !== descriptor.generation || JSON.stringify(ids) !== JSON.stringify(this.ids)
          || JSON.stringify(required) !== JSON.stringify(this.required)) throw Error();
      const coverage = descriptor.coverage;
      if (!Array.isArray(coverage) || coverage.length !== 2 || !coverage.every(Number.isFinite)) throw Error();
      if (descriptor.kind === "chunk") {
        const times = value.times_s;
        if (descriptor.start_index !== this.times.length || !Array.isArray(times) || !times.length
            || !times.every(Number.isFinite) || (this.times.length+times.length)*Math.max(1, ids.length) > 262144
            || times.some((t, i) => t < (i ? times[i-1] : this.times.at(-1) ?? -Infinity))
            || times[0] !== coverage[0] || times.at(-1) !== coverage[1]) throw Error();
        for (const [field, target, entities] of [["tracks_m", this.tracks, ids], ["velocities_m_s", this.velocities, required]] as const) {
          const source = value[field];
          if (!isRecord(source) || Object.keys(source).length !== entities.length) throw Error();
          for (const id of entities) {
            const rows = source[id];
            if (!Array.isArray(rows) || rows.length !== times.length
                || !rows.every((p) => Array.isArray(p) && p.length === 3 && p.every(Number.isFinite))) throw Error();
            target[id]!.push(...rows);
          }
        }
        this.times.push(...times); this.sequence++;
      } else {
        if (descriptor.kind !== "final" || descriptor.total_points !== this.times.length || !this.times.length
            || coverage[0] !== this.times[0] || coverage[1] !== this.times.at(-1)) throw Error();
        this.closed = true;
      }
      const result: UnknownRecord = { ...value, times_s: this.times.slice(),
        tracks_m: Object.fromEntries(this.ids.map((id) => [id, this.tracks[id]!.slice()])),
        velocities_m_s: Object.fromEntries(this.required.map((id) => [id, this.velocities[id]!.slice()])),
        coverage_start_s: this.times[0], coverage_end_s: this.times.at(-1) };
      return { ...packet, [key]: result };
    } catch {
      this.closed = true; this.times = []; this.tracks = {}; this.velocities = {};
      return { ...packet, ok: false, progress: false, preview_token: undefined,
        code: "prediction_delivery_incomplete", error: "轨迹交付不完整或已过期，请重新预览" };
    }
  }
}
