import { expect, test } from "../../src/frontend/test-support/playwright";

test("published prediction chunks preserve ownership, FP64 and clone isolation", async ({ page }) => {
  await page.goto("/static/");
  const result = await page.evaluate(async () => {
    "use strict";
    const deliveryPath = "/static/src/domain/predictionDelivery.ts";
    const syncPath = "/static/src/domain/maneuverPredictionSync.ts";
    const { PredictionAssembly, predictionProtocol } = await import(deliveryPath);
    const { freezeManeuverSnapshot } = await import(syncPath);
    const reader = new PredictionAssembly("owned");
    const packet = (sequence: number) => ({ command: "maneuver.preview", ok: true, progress: true,
      trajectory: { schema: predictionProtocol, job_id: "owned", generation: "g", sequence,
        kind: "chunk", start_index: 2*sequence, body_ids: ["ship"], required_ids: ["ship"],
        coverage: [2*sequence, 2*sequence+1] },
      preview: { times_s: [2*sequence, 2*sequence+1], sample_kinds: [0, 3],
        tracks_m: { ship: [[-0, Number.MIN_VALUE, 1e100], [1, -1e100, 3]] },
        velocities_m_s: { ship: [[1, 2, 3], [4, 5, 6]] }, trajectory_events: [],
        trajectory_id: "physics", sampling_kind: "ias15-accepted-trajectory-v1", complete: false } });
    const input = packet(0);
    const first = reader.accept(input).preview;
    const frozen = freezeManeuverSnapshot({ displayPreview: first });
    input.preview.tracks_m.ship[0]![0] = 99;
    input.preview.times_s[0] = 99;
    const second = reader.accept(packet(1)).preview;
    freezeManeuverSnapshot({ displayPreview: second, previousDisplayPreview: first });
    const final = reader.accept({ command: "maneuver.preview", ok: true,
      trajectory: { schema: predictionProtocol, job_id: "owned", generation: "g", sequence: 2,
        kind: "final", total_points: 4, body_ids: ["ship"], required_ids: ["ship"], coverage: [0, 3] },
      preview: { trajectory_events: [], trajectory_id: "physics", sampling_kind: "ias15-accepted-trajectory-v1", complete: true } });
    const publicCopy = structuredClone(final.preview);
    publicCopy.trajectory_chunks[0].tracks_m.ship[0][0] = 17;
    publicCopy.tracks_m.ship[0][1] = 0;
    // Cross-window structured clones have no local ownership proof and must
    // still be sealed recursively before use by a readonly consumer.
    freezeManeuverSnapshot(publicCopy);
    const allFrozen = (value: any): boolean => !value || typeof value !== "object" ||
      Object.isFrozen(value) && Object.values(Object.getOwnPropertyDescriptors(value)).every(
        descriptor => !("value" in descriptor) || allFrozen(descriptor.value));
    return { firstCount: first.times_s.length, finalCount: final.preview.times_s.length,
      prefixShared: second.trajectory_chunks[0] === first.trajectory_chunks[0],
      producerIsolated: first.times_s[0] === 0 && Object.is(first.tracks_m.ship[0][0], -0),
      fp64: first.tracks_m.ship[0][1] === Number.MIN_VALUE && first.tracks_m.ship[0][2] === 1e100,
      publicIsolated: first.tracks_m.ship[0][1] === Number.MIN_VALUE,
      readonly: allFrozen(frozen) && allFrozen(second) && allFrozen(publicCopy), complete: final.ok };
  });
  expect(result).toEqual({ firstCount: 2, finalCount: 4, prefixShared: true,
    producerIsolated: true, fp64: true, publicIsolated: true, readonly: true, complete: true });
});

test("snapshot sealing traverses unknown shallow-frozen data without invoking getters", async ({ page }) => {
  await page.goto("/static/");
  const result = await page.evaluate(async () => {
    "use strict";
    const path = "/static/src/domain/maneuverPredictionSync.ts";
    const { freezeManeuverSnapshot } = await import(path);
    const array = [[-0, 1, 2]], child = { array };
    const shallow = Object.freeze({ child });
    const snapshot = { shallow, get compatibilityView() { throw Error("Do not materialize lazy data"); } };
    freezeManeuverSnapshot(snapshot);
    let rejected = false;
    try { array[0]![0] = 12; } catch { rejected = true; }
    return { readonly: [snapshot, shallow, child, array, array[0]].every(Object.isFrozen),
      rejected, negativeZero: Object.is(array[0]![0], -0) };
  });
  expect(result).toEqual({ readonly: true, rejected: true, negativeZero: true });
});
