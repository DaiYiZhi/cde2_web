import { expect, test } from "../../src/frontend/test-support/playwright";

test("H1 camera A/B/A reuses the sealed physical track and its original projection", async ({ page }, testInfo) => {
  await page.goto("/static/");
  const result = await page.evaluate(async () => {
    const modulePath = "/static/src/domain/maneuverProjection.ts";
    const { createManeuverProjectionCache } = await import(modulePath);
    const identity = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
    const camera = { projectionMatrix: { elements: [...identity] }, matrixWorld: { elements: [...identity] }, matrixWorldInverse: { elements: [...identity] } };
    const track = Object.freeze({ times_s: Object.freeze([0, 1, 2]), tracks_m: Object.freeze({ ship: Object.freeze([[-.5, 0, 0], [0, 0, 0], [.5, 0, 0]]) }) });
    const before = JSON.stringify(track);
    const frame = { focusOrigin: [0, 0, 0], scale: 1, focusName: "earth" };
    const cache = createManeuverProjectionCache();
    const start = performance.now();
    const a = cache.get(track, frame, camera, "ship", "", 1, 100, 100);
    camera.matrixWorld.elements[12] = .2;
    camera.matrixWorldInverse.elements[12] = -.2;
    const b = cache.get(track, frame, camera, "ship", "", 1, 100, 100);
    camera.matrixWorld.elements[12] = 0;
    camera.matrixWorldInverse.elements[12] = 0;
    const again = cache.get(track, frame, camera, "ship", "", 1, 100, 100);
    return { unchanged: before === JSON.stringify(track), reused: a === again,
      changed: a.points[0].x !== b.points[0].x, projection_replay_ms: performance.now()-start };
  });
  expect(result.unchanged && result.reused && result.changed).toBe(true);
  await testInfo.attach("H1 local camera projection fixture", { body: JSON.stringify(result), contentType: "application/json" });
});
