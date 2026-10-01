import type { ManeuverInteractionSnapshot, ManeuverPreview, ManeuverReference } from "../types/maneuvers";

const slots = ["preview", "displayPreview", "reference", "previousDisplayPreview"] as const;
type Slot = typeof slots[number];
type Prediction = ManeuverPreview | ManeuverReference;
export type PredictionPayload = { id: number; value: Prediction };
export type ManeuverEditSnapshot = Omit<ManeuverInteractionSnapshot, Slot> & {
  predictionIds: Record<Slot, number | null>;
};

const frozen = new WeakSet<object>();
/** Accepted prediction arrays are immutable and shared only inside the UI. */
export function freezeManeuverSnapshot<T>(value: T): T {
  if (value && typeof value === "object" && !frozen.has(value)) {
    frozen.add(value);
    // Lazy flat trajectory getters materialize only at a public/serialization
    // boundary; all captured chunks have already been deeply sealed.
    for (const descriptor of Object.values(Object.getOwnPropertyDescriptors(value)))
      if ("value" in descriptor) freezeManeuverSnapshot(descriptor.value);
    Object.freeze(value);
  }
  return value;
}

/** Large arrays travel once when introduced, independently of edit ACKs. */
export function createPredictionPublisher() {
  const identities = new WeakMap<Prediction, number>();
  let sequence = 0;
  let published = new Set<number>();
  let active: PredictionPayload[] = [];
  return {
    encode(snapshot: ManeuverInteractionSnapshot): { state: ManeuverEditSnapshot; payloads: PredictionPayload[] } {
      const { preview, displayPreview, reference, previousDisplayPreview, ...edit } = snapshot;
      const values = { preview, displayPreview, reference, previousDisplayPreview };
      const predictionIds = {} as Record<Slot, number | null>;
      const payloads = new Map<number, PredictionPayload>();
      for (const slot of slots) {
        const value = values[slot];
        if (!value) { predictionIds[slot] = null; continue; }
        let id = identities.get(value);
        if (id === undefined) { id = ++sequence; identities.set(value, id); }
        predictionIds[slot] = id;
        payloads.set(id, { id, value });
      }
      active = [...payloads.values()];
      const introduced = active.filter(({ id }) => !published.has(id));
      published = new Set(payloads.keys());
      return { state: { ...edit, predictionIds }, payloads: introduced };
    },
    current(): PredictionPayload[] { return active; },
  };
}

export function createPredictionReceiver() {
  const payloads = new Map<number, Prediction>();
  return {
    accept(payload: PredictionPayload): void { payloads.set(payload.id, freezeManeuverSnapshot(payload.value)); },
    decode(edit: ManeuverEditSnapshot): ManeuverInteractionSnapshot | null {
      const { predictionIds, ...small } = edit;
      if (!predictionIds || slots.some(slot => predictionIds[slot] != null && !payloads.has(predictionIds[slot]!))) return null;
      const result = { ...small } as ManeuverInteractionSnapshot;
      for (const slot of slots) Object.assign(result, { [slot]: predictionIds[slot] == null ? null : payloads.get(predictionIds[slot]!) });
      const active = new Set(Object.values(predictionIds));
      for (const id of payloads.keys()) if (!active.has(id)) payloads.delete(id);
      return freezeManeuverSnapshot(result);
    },
  };
}
