import { expect, test } from "../../src/frontend/test-support/playwright";

test("repeated fractional burn resizing preserves exact curve boundaries and shape", async ({ page }) => {
  await page.goto("/static/");
  const failures = await page.evaluate(async () => {
    const path = "/static/src/domain/maneuvers.ts";
    const { newSegment, resizeSegment } = await import(path);
    const segment = newSegment();
    segment.thrust_curve.splice(1, 0, { t_s: 15, thrust_n: 40 });
    segment.direction.mode = "curve";
    segment.direction.keys.splice(1, 0, { t_s: 45, vector: [0, 1, 0] });
    const failures: string[] = [];
    const durations = [100, 100 + Math.PI, 100 + 2 * Math.PI, 100 + 3 * Math.PI,
      ...Array.from({ length: 100 }, (_, i) => i % 2 ? .001 + i / 1000 : 1000 / (i + 1))];
    for (const duration of durations) {
      resizeSegment(segment, duration);
      for (const [name, keys, fraction] of [
        ["thrust", segment.thrust_curve, .25], ["direction", segment.direction.keys, .75],
      ] as const) {
        const times = keys.map((key: { t_s: number }) => key.t_s);
        if (times[0] !== 0 || times.at(-1) !== duration
          || times.some((t: number, i: number) => !Number.isFinite(t) || t < 0 || t > duration || i > 0 && t <= times[i - 1])) {
          failures.push(`${name}: ${JSON.stringify(times)} / ${duration}`);
        }
        if (Math.abs(times[1] / duration - fraction) > 1e-12) failures.push(`${name}: curve shape changed`);
      }
    }
    if (JSON.stringify(segment.thrust_curve.map((key: { thrust_n: number }) => key.thrust_n)) !== "[100,40,100]") failures.push("thrust changed");
    if (JSON.stringify(segment.direction.keys.map((key: { vector: number[] }) => key.vector)) !== "[[1,0,0],[0,1,0],[1,0,0]]") failures.push("direction changed");
    return failures;
  });
  expect(failures).toEqual([]);
});

test("resizing rejects collapsed interior keys without partially changing the burn", async ({ page }) => {
  await page.goto("/static/");
  const result = await page.evaluate(async () => {
    const path = "/static/src/domain/maneuvers.ts";
    const { newSegment, resizeSegment } = await import(path);
    const segment = newSegment();
    segment.direction.mode = "curve";
    segment.direction.keys.splice(1, 0, { t_s: Number.MIN_VALUE, vector: [0, 1, 0] });
    const before = JSON.stringify(segment);
    let rejected = false;
    try { resizeSegment(segment, .001); } catch { rejected = true; }
    return { rejected, unchanged: JSON.stringify(segment) === before };
  });
  expect(result).toEqual({ rejected: true, unchanged: true });
});
