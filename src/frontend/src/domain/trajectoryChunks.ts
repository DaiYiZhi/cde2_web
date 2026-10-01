import type { Vector3 } from "../types/maneuvers";

export type TrajectoryChunk = {
  times_s: number[];
  sample_kinds?: number[];
  tracks_m: Record<string, Vector3[]>;
  velocities_m_s: Record<string, Vector3[]>;
};
export type TrajectoryEvent = {
  time_s: number;
  kind: "exact-event";
  continuous: boolean;
  left: Record<string, [Vector3, Vector3]>;
  right: Record<string, [Vector3, Vector3]>;
};

/** Event sides are mandatory physical boundaries, outside the display grid. */
export function sealTrajectoryEvents(value: unknown, ids: string[], gridPoints: number): TrajectoryEvent[] {
  if (value === undefined) return [];
  if (!Array.isArray(value)) throw Error("Invalid trajectory events");
  let points = gridPoints, previous = -Infinity;
  for (const event of value) {
    if (!event || !Number.isFinite(event.time_s) || event.time_s <= previous
        || event.kind !== "exact-event" || typeof event.continuous !== "boolean") throw Error("Invalid event boundary");
    previous = event.time_s;
    for (const side of ["left", "right"] as const) {
      if (!event[side] || typeof event[side] !== "object") throw Error("Missing event side");
      for (const id of ids) if (!event[side][id]) throw Error("Missing required event entity");
      for (const state of Object.values(event[side])) {
        if (!Array.isArray(state) || state.length !== 2 || !state.every(vector =>
          Array.isArray(vector) && vector.length === 3 && vector.every(Number.isFinite))) throw Error("Invalid event state");
        points++;
      }
    }
  }
  if (points > 262144) throw Error("Trajectory event budget exceeded");
  return Object.freeze(value.map(event => Object.freeze({ ...event, ...Object.fromEntries(
    ["left", "right"].map(side => [side, Object.freeze(Object.fromEntries(Object.entries(event[side]).map(([id, state]) =>
      [id, Object.freeze((state as number[][]).map(vector => Object.freeze(vector.slice()))) ]))) ]),
  ) }))) as unknown as TrajectoryEvent[];
}

/** Each published view captures sealed blocks, never mutable assembler arrays.
 * Flat arrays are a lazy compatibility/public-copy boundary, not a per-chunk
 * assembly cost. The renderer reads blocks directly. */
export function trajectoryView(metadata: Record<string, unknown>, chunks: TrajectoryChunk[]): Record<string, unknown> {
  const blocks = Object.freeze(chunks.slice());
  let times: number[] | undefined;
  let kinds: number[] | undefined;
  let tracks: Record<string, Vector3[]> | undefined;
  let velocities: Record<string, Vector3[]> | undefined;
  const flatten = (field: "tracks_m" | "velocities_m_s") => Object.freeze(Object.fromEntries(
    Object.keys(blocks[0]?.[field] || {}).map(id => [id, Object.freeze(blocks.flatMap(block => block[field][id]!))]),
  ));
  return Object.defineProperties({ ...metadata, trajectory_chunks: blocks }, {
    times_s: { enumerable: true, get: () => times ||= Object.freeze(blocks.flatMap(block => block.times_s)) as unknown as number[] },
    sample_kinds: { enumerable: true, get: () => kinds ||= Object.freeze(blocks.flatMap(block => block.sample_kinds || block.times_s.map(() => 3))) as unknown as number[] },
    tracks_m: { enumerable: true, get: () => tracks ||= flatten("tracks_m") as Record<string, Vector3[]> },
    velocities_m_s: { enumerable: true, get: () => velocities ||= flatten("velocities_m_s") as Record<string, Vector3[]> },
  });
}

export function copyTrajectoryView(value: Record<string, unknown>, metadata: Record<string, unknown>): Record<string, unknown> {
  return Object.assign(Object.defineProperties({}, Object.getOwnPropertyDescriptors(value)), metadata);
}
