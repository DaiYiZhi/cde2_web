import { expect, test } from "../../src/frontend/test-support/playwright";

test("pointer bursts coalesce per frame and pointerup flush preserves the last input", async ({ page }) => {
  await page.goto("/static/");
  const result = await page.evaluate(async () => {
    const path = "/static/src/domain/frameCoalescer.ts";
    const { createFrameCoalescer } = await import(path);
    const callbacks = new Map<number, FrameRequestCallback>(), applied: number[] = [];
    let sequence = 0;
    const input = createFrameCoalescer((value: number) => applied.push(value),
      (callback: FrameRequestCallback) => { callbacks.set(++sequence, callback); return sequence; },
      (id: number) => callbacks.delete(id));
    for (let value = 0; value < 100; value++) input.push(value);
    const queued = callbacks.size;
    callbacks.values().next().value!(0);
    const afterFrame = [...applied];
    input.push(101); input.push(102); input.flush();
    input.push(103); input.clear();
    return { queued, afterFrame, applied, remaining: callbacks.size };
  });
  expect(result).toEqual({ queued: 1, afterFrame: [99], applied: [99, 102], remaining: 0 });
});

test("prediction payload identities survive edit snapshots, bootstrap and public isolation", async ({ page }) => {
  await page.goto("/static/");
  const result = await page.evaluate(async () => {
    const path = "/static/src/domain/maneuverPredictionSync.ts";
    const { createPredictionPublisher, createPredictionReceiver } = await import(path);
    const publisher = createPredictionPublisher(), receiver = createPredictionReceiver();
    const prediction = { time_s: 0, times_s: [0, 1], tracks_m: { ship: [[1, 2, 3], [4, 5, 6]] }, nodes: [], final_states: {}, crafts: [] };
    const base = { plan: { id: "plan", segments: [] }, preview: prediction, displayPreview: prediction, reference: null, previousDisplayPreview: null };
    const initial = publisher.encode(base);
    const missing = receiver.decode(initial.state);
    for (const payload of initial.payloads) receiver.accept(structuredClone(payload));
    const decoded = receiver.decode(initial.state);
    const edited = publisher.encode({ ...base, preview: null, version: 2 });
    const next = receiver.decode(edited.state);
    const isolated = structuredClone(next);
    isolated.displayPreview.tracks_m.ship[0][0] = 999;
    const stable = next.displayPreview === decoded.displayPreview;
    const refreshed = publisher.encode({ ...base, preview: null, displayPreview: { ...prediction, times_s: [0, 2] }, version: 3 });
    return { initial: initial.payloads.length, edited: edited.payloads.length, refreshed: refreshed.payloads.length,
      bootstrap: publisher.current().length, missing: missing === null, stable,
      isolated: next.displayPreview.tracks_m.ship[0][0] === 1,
      frozen: Object.isFrozen(next.displayPreview.tracks_m.ship[0]),
      small: !JSON.stringify(edited.state).includes("tracks_m") };
  });
  expect(result).toEqual({ initial: 1, edited: 0, refreshed: 1, bootstrap: 1, missing: true, stable: true, isolated: true, frozen: true, small: true });
});

test("projection cache invalidates every view input and preserves independent crossing branches", async ({ page }) => {
  await page.goto("/static/");
  const result = await page.evaluate(async () => {
    const path = "/static/src/domain/maneuverProjection.ts";
    const { createManeuverProjectionCache, pickManeuverProjection } = await import(path);
    const identity = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
    const camera = { projectionMatrix: { elements: [...identity] }, matrixWorld: { elements: [...identity] }, matrixWorldInverse: { elements: [...identity] } };
    const data = { times_s: [0, 1, 2, 3, 4], tracks_m: {
      ship: [[-.5, 0, 0], [0, 0, 0], [.5, 0, 0], [0, 0, 0], [-.5, 0, 0]],
      earth: Array.from({ length: 5 }, () => [0, 0, 0]),
    } };
    const frame = { focusOrigin: [0, 0, 0], scale: 1, focusName: "earth" }, cache = createManeuverProjectionCache();
    const initial = cache.get(data, frame, camera, "ship", "earth", 1, 100, 100);
    const same = cache.get(data, frame, camera, "ship", "earth", 1, 100, 100) === initial;
    const crossing = pickManeuverProjection(initial, 50, 50, 0, Infinity, .1).map((hit: { time: number }) => hit.time);
    const variants = [
      cache.get({ ...data }, frame, camera, "ship", "earth", 1, 100, 100),
      cache.get(data, { ...frame, focusOrigin: [.1, 0, 0] }, camera, "ship", "earth", 1, 100, 100),
      cache.get(data, { ...frame, scale: 2 }, camera, "ship", "earth", 1, 100, 100),
      cache.get(data, frame, camera, "ship", "", 1, 100, 100),
      cache.get(data, frame, camera, "ship", "earth", 2, 100, 100),
      cache.get(data, frame, camera, "ship", "earth", 1, 200, 100),
      cache.get(data, frame, camera, "ship", "earth", 1, 100, 200),
    ];
    camera.projectionMatrix.elements[0] = 2;
    const lens = cache.get(data, frame, camera, "ship", "earth", 1, 100, 100);
    camera.matrixWorld.elements[12] = .1; camera.matrixWorldInverse.elements[12] = -.1;
    const moved = cache.get(data, frame, camera, "ship", "earth", 1, 100, 100);
    return { same, crossing, invalidated: variants.every(value => value !== initial),
      lensChanged: lens.points[0].x !== initial.points[0].x, cameraChanged: moved.points[0].x !== lens.points[0].x,
      points: initial.points.map((point: { x: number; y: number }) => [point.x, point.y]),
      trimmedPath: initial.path(3), shortBurnPath: initial.path(1.25,1.5) };
  });
  expect(result.same).toBe(true);
  expect(result.crossing).toEqual([1, 3]);
  expect(result.invalidated && result.lensChanged && result.cameraChanged).toBe(true);
  expect(result.points).toEqual([[25, 50], [50, 50], [75, 50], [50, 50], [25, 50]]);
  expect(result.trimmedPath).toBe(" M 50.00 50.00 L 25.00 50.00");
  expect(result.shortBurnPath).toBe(" M 56.25 50.00 L 62.50 50.00");
});
