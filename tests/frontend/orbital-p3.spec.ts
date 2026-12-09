import { expect, test } from "../../src/frontend/test-support/playwright";
import { mkdir, writeFile } from "node:fs/promises";
import { resolve } from "node:path";

test("live event sides survive history compaction and split rendered geometry", async ({ page }) => {
  await page.goto("/static/");
  const result = await page.evaluate(async () => {
    const worker = new Worker("/static/src/workers/streamStore.worker.ts", { type: "module" });
    return await new Promise<{ parts: number; sides: string[]; authority: number }>((resolve, reject) => {
      const timer = setTimeout(() => { worker.terminate(); reject(Error("worker timeout")); }, 5000);
      let sides: string[] = [];
      worker.onmessage = ({ data }) => {
        if (data.type === "parse_error") { clearTimeout(timer); worker.terminate(); reject(Error(data.error)); }
        if (data.type === "export_state") {
          sides = data.snapshot.trails["0"].points.filter((point: any) => point.event_side).map((point: any) => point.event_side);
          worker.postMessage({ type: "request_viewer" });
        }
        if (data.type === "viewer_frame" && sides.length) {
          clearTimeout(timer); worker.terminate();
          resolve({ parts: data.frame.historySegments.length, sides, authority: data.frame.authoritativeTime });
        }
      };
      const send = (packet: unknown) => worker.postMessage({ type: "ingest", text: JSON.stringify(packet) });
      send({ type: "init", bodies: [{ idx: 0, id: "ship" }] });
      for (const t of [0, 1, 2]) send({ type: "state", t, authoritative_time_s: 3,
        bodies: [{ idx: 0, id: "ship", x: t, y: 0, z: 0 }],
        ...(t === 1 ? { trajectory_events: [{ time_s: 1, kind: "exact-event", continuous: false,
          left: { ship: [[1, 0, 0], [1, 0, 0]] }, right: { ship: [[1, 0, 0], [2, 0, 0]] } }] } : {}) });
      // Both real streamers publish the destination before acknowledging the seek.
      send({ type: "state", t: 80, trajectory_break: true, bodies: [{ idx: 0, id: "ship", x: 80, y: 0, z: 0 }] });
      send({ type: "runtime_seek", ok: true, previous_time: 2, target_time: 80 });
      send({ type: "state", t: 81, bodies: [{ idx: 0, id: "ship", x: 81, y: 0, z: 0 }] });
      worker.postMessage({ type: "compact_history" });
      worker.postMessage({ type: "export_state" });
    });
  });
  expect(result).toEqual({ parts: 3, sides: ["left", "right"], authority: 81 });
});

test("sealed chunks reuse projections, split exact events and retain public copy isolation", async ({ page }, testInfo) => {
  await page.goto("/static/");
  const result = await page.evaluate(async () => {
    const assemblyPath = "/static/src/domain/predictionDelivery.ts";
    const projectionPath = "/static/src/domain/maneuverProjection.ts";
    const { PredictionAssembly, predictionProtocol } = await import(assemblyPath);
    const { createManeuverProjectionCache, pickManeuverProjection } = await import(projectionPath);
    const identity = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
    const camera = { projectionMatrix: { elements: [...identity] }, matrixWorld: { elements: [...identity] }, matrixWorldInverse: { elements: [...identity] } };
    const frame = { focusOrigin: [0, 0, 0], scale: 1, focusName: "earth" };
    const cache = createManeuverProjectionCache();
    const event = { time_s: 2047.5, kind: "exact-event", continuous: false,
      left: { ship: [[-.4, 0, 0], [1, 0, 0]] }, right: { ship: [[.4, 0, 0], [2, 0, 0]] } };
    const measurements: Array<Record<string, number>> = [];
    let stable = true, frozen = true, readonly = true, reuse = true, breakCount = 0, invalid = false;
    for (let round = 0; round < 21; round++) {
      const reader = new PredictionAssembly("job");
      let previous: any, previousProjection: any, current: any;
      const costs = { decode_ms: 0, assembly_ms: 0, projection_ms: 0, geometry_ms: 0, public_copy_ms: 0 };
      for (let sequence = 0; sequence < 8; sequence++) {
        const times = Array.from({ length: 1024 }, (_, i) => sequence*1024+i);
        const packet = { type: "maneuver_result", command: "maneuver.preview", ok: true, progress: true,
          trajectory: { schema: predictionProtocol, job_id: "job", generation: "g", sequence, kind: "chunk",
            start_index: sequence*1024, body_ids: ["ship"], required_ids: ["ship"], coverage: [times[0], times.at(-1)] },
          preview: { times_s: times, tracks_m: { ship: times.map(t => [t/8192-0.5, 0, 0]) },
            velocities_m_s: { ship: times.map(() => [1, 0, 0]) }, trajectory_events: sequence >= 2 ? [event] : [],
            trajectory_id: "physical", sampling_kind: "ias15-accepted-trajectory-v1", complete: false } };
        const encoded = JSON.stringify(packet);
        let start = performance.now(); const decoded = JSON.parse(encoded); costs.decode_ms += performance.now()-start;
        start = performance.now(); current = reader.accept(decoded).preview; costs.assembly_ms += performance.now()-start;
        if (previous) stable &&= current.trajectory_chunks[0] === previous.trajectory_chunks[0];
        frozen &&= Object.isFrozen(current.trajectory_chunks.at(-1).tracks_m.ship[0]);
        // Rendering must not trigger the full-prefix compatibility getters.
        readonly &&= typeof Object.getOwnPropertyDescriptor(current, "tracks_m")?.get === "function";
        start = performance.now(); const projected = cache.get(current, frame, camera, "ship", "", 1, 100, 100); costs.projection_ms += performance.now()-start;
        if (previousProjection) reuse &&= previousProjection.points[0] === projected.points[0];
        start = performance.now(); const path = projected.path(0); costs.geometry_ms += performance.now()-start;
        if (sequence === 7) {
          breakCount = (path.match(/ M /g) || []).length;
          invalid ||= pickManeuverProjection(projected, 50, 50, 2047.49, 2047.51).length > 0;
        }
        previous = current; previousProjection = projected;
      }
      const start = performance.now(); const publicCopy = structuredClone(current); costs.public_copy_ms += performance.now()-start;
      publicCopy.tracks_m.ship[0][0] = 999;
      readonly &&= current.tracks_m.ship[0][0] !== 999;
      if (round) measurements.push(costs);
    }
    const badReader = new PredictionAssembly("bad");
    const bad = badReader.accept({ type: "maneuver_result", command: "maneuver.preview", ok: true,
      trajectory: { schema: predictionProtocol, job_id: "bad", generation: "g", sequence: 0, kind: "chunk",
        start_index: 0, body_ids: ["ship"], required_ids: [], coverage: [0, 1] },
      preview: { times_s: [0, 1], tracks_m: { ship: [[0, 0, 0], [1, 0, 0]] }, velocities_m_s: {}, trajectory_events: [{ ...event, right: {} }] } });
    return { stable, frozen, readonly, reuse, breakCount, invalid, badRejected: bad.ok === false, measurements };
  });
  expect(result.stable && result.frozen && result.readonly && result.reuse && result.badRejected).toBe(true);
  expect(result.breakCount).toBe(2);
  expect(result.invalid).toBe(false);
  const report = JSON.stringify({ schema: "cde2.orbital-p3-browser.v1", browser: testInfo.project.name,
    output_points: 8192, warm_runs: 20, ...result }, null, 2);
  await testInfo.attach("P3 browser timings", { body: report, contentType: "application/json" });
  const reports = resolve(process.cwd(), "../../temp/reports");
  await mkdir(reports, { recursive: true });
  await writeFile(`${reports}/orbital-p3-browser-${Date.now()}.json`, report);
});
