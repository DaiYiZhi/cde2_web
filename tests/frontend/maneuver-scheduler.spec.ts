import { expect, test, type Page } from "../../src/frontend/test-support/playwright";

type Packet = Record<string, any>;
const capabilities = { enabled: true, reason: "", scene_frame: "simulation_inertial", meters_per_unit: 1, target_ids: ["ship"] };

async function schedulerFixture(page: Page, latency = 0, formalEnd = 1800) {
  const commands: Packet[] = [], requests: Packet[] = [];
  let manual = false, inFlight = 0, maximumInFlight = 0;
  let emit: (packet: Packet) => void = () => {};
  const completed = new Set<string>();
  function deliver(request: Packet, override: Packet = {}) {
    const end = request.purpose === "interactive" ? 120 + Math.min(300, formalEnd) : formalEnd;
    const times = [60, end];
    const packet: Packet = { type: "maneuver_result", command: request.command, request_id: request.request_id,
      body_id: "ship", stream_instance_id: "scheduler-1", context_revision: 0, ok: true,
      purpose: request.purpose, edit_revision: request.edit_revision,
      // Deliberately include a token in interactive mocks: it must be ignored.
      preview_token: `token-${request.request_id}`, preview: { time_s: 0, times_s: times,
        tracks_m: { ship: times.map(t => [t, request.edit_revision, 0]), earth: times.map(() => [0, 0, 0]) },
        nodes: [], crafts: [], final_states: {}, coverage_start_s: 60, coverage_end_s: end, requested_end_s: end, complete: true }, ...override };
    if (!packet.progress && !packet.queued && !completed.has(request.request_id)) {
      completed.add(request.request_id); inFlight--;
    }
    emit(packet);
  }
  await page.routeWebSocket(/\/ws$/, socket => {
    emit = packet => socket.send(JSON.stringify(packet));
    socket.onMessage(raw => {
      const request = JSON.parse(String(raw)); commands.push(request);
      if (request.command === "maneuver.status") emit({ type: "maneuver_result", command: request.command, request_id: request.request_id,
        ok: true, state: { stream_instance_id: "scheduler-1", context_revision: 0, time_s: 0, maneuver_capabilities: capabilities, crafts: [] } });
      if (request.command === "maneuver.reference") emit({ type: "maneuver_result", command: request.command, request_id: request.request_id,
        body_id: "ship", stream_instance_id: "scheduler-1", context_revision: 0, ok: true,
        reference: { time_s: 0, times_s: [0, 1800], tracks_m: { ship: [[7e6, 0, 0], [0, 7e6, 0]], earth: [[0, 0, 0], [0, 0, 0]] },
          velocities_m_s: {}, reference_body_id: "earth", view_reference_body_id: "", before_segment_id: request.before_segment_id } });
      if (request.command === "maneuver.preview") {
        requests.push({ ...request, receivedAt: Date.now() }); inFlight++; maximumInFlight = Math.max(maximumInFlight, inFlight);
        emit({ type: "maneuver_result", command: request.command, request_id: request.request_id, body_id: "ship", ok: true, queued: true });
        if (!manual) setTimeout(() => deliver(request), latency);
      }
      if (request.command === "maneuver.cancel_preview") {
        const previous = requests.find(item => item.request_id === request.prediction_request_id);
        if (previous && !completed.has(previous.request_id)) deliver(previous, { ok: false, code: "preview_superseded", error: "Prediction canceled" });
        emit({ type: "maneuver_result", command: request.command, request_id: request.request_id, body_id: request.body_id, ok: true });
      }
    });
    setTimeout(() => {
      emit({ type: "init", units: { position: "m", velocity: "m/s" }, G: 6.6743e-11, position_scale: 1, radius_scale: 1,
        stream_instance_id: "scheduler-1", context_revision: 0, maneuver_capabilities: capabilities,
        bodies: [{ idx: 0, id: "earth", body_id: "earth", m: 5.97e24, r: 1e6 }, { idx: 1, id: "ship", body_id: "ship", m: 950, r: 10000 }] });
      emit({ type: "state", t: 0, bodies: [{ idx: 0, x: 0, y: 0, z: 0, vx: 0, vy: 0, vz: 0 }, { idx: 1, x: 7e6, y: 0, z: 0, vx: 0, vy: 21000, vz: 0 }] });
    }, 30);
  });
  await page.goto("/static/");
  await expect(page.locator("tr.body-row")).toHaveCount(2);
  await page.evaluate(async horizon => {
    const path = "/static/src/stores/maneuvers.ts", domainPath = "/static/src/domain/maneuvers.ts";
    const core = (await import(path)).useManeuversStore(), domain = await import(domainPath);
    const plan = domain.newPlan(); plan.body_id = "ship";
    plan.segments = [domain.newSegment("impulse", 60)];
    core.applyEdit({ op: "import", plan });
    core.applyEdit({ op: "settings", patch: { mode: "scheduled", effective: 60, reference: "earth", horizon, samples: 256 } });
    core.applyEdit({ op: "visual", enabled: true });
  }, formalEnd);
  await expect.poll(async () => (await state(page)).canPreview).toBe(true);
  await page.evaluate(async () => { const path = "/static/src/stores/maneuvers.ts"; (await import(path)).useManeuversStore().requestPreview(); });
  await expect.poll(async () => (await state(page)).canConfirm).toBe(true);
  return { commands, requests, deliver, emit, hold() { manual = true; }, resume() { manual = false; },
    maximumInFlight: () => maximumInFlight };
}

async function state(page: Page): Promise<Packet> {
  return page.evaluate(async () => { const path = "/static/src/stores/maneuvers.ts"; return (await import(path)).useManeuversStore().interactionSnapshot(); });
}

for (const latency of [50, 150, 500]) test(`maneuver throttle keeps updating throughout five seconds at ${latency} ms latency`, async ({ page }, testInfo) => {
  const mock = await schedulerFixture(page, latency);
  const first = mock.requests.length;
  const result = await page.evaluate(async () => {
    const path = "/static/src/stores/maneuvers.ts", core = (await import(path)).useManeuversStore();
    const id = core.selectedSegmentId, seen: Array<{ revision: number; desired: number; at: number; latency: number }> = [];
    // Measure dispatch in the browser clock. Node's route callback can receive
    // queued frames together after a scheduling delay and compress their gaps.
    const dispatched: Array<{ requestId: string; at: number }> = [];
    const send = WebSocket.prototype.send;
    WebSocket.prototype.send = function (data) {
      if (typeof data === "string") {
        const packet = JSON.parse(data);
        if (packet.command === "maneuver.preview") dispatched.push({ requestId: packet.request_id, at: performance.now() });
      }
      return send.call(this, data);
    };
    core.editor.beginGesture();
    const start = performance.now(); let value = 1, last = -1, confirmedDuringGesture = false;
    await new Promise<void>(resolve => {
      const timer = setInterval(() => {
        core.editor.setNodeDeltaV(id, { radial: value++, prograde: 0, normal: 0 }, "earth");
        const snapshot = core.interactionRenderSnapshot(), feedback = snapshot.predictionFeedback;
        confirmedDuringGesture ||= snapshot.canConfirm;
        if (feedback.displayedRevision !== last) {
          last = feedback.displayedRevision;
          seen.push({ revision: last, desired: feedback.desiredRevision, at: performance.now() - start, latency: feedback.inputToResultMs });
        }
        if (performance.now() - start >= 5000) { clearInterval(timer); resolve(); }
      }, 20);
    });
    core.editor.endGesture();
    WebSocket.prototype.send = send;
    return { seen, dispatched, confirmedDuringGesture, finishedAt: Date.now(), desired: core.interactionRenderSnapshot().predictionFeedback.desiredRevision };
  });
  await expect.poll(async () => (await state(page)).canConfirm).toBe(true);
  const sent = mock.requests.slice(first), interactive = sent.filter(c => c.purpose === "interactive");
  expect(interactive.length).toBeGreaterThanOrEqual(latency === 500 ? 8 : 20);
  expect(sent.filter(c => c.purpose === "confirm")).toHaveLength(1);
  expect(mock.maximumInFlight()).toBe(1);
  expect(result.confirmedDuringGesture).toBe(false);
  expect(result.seen.filter(s => s.at < 4500 && s.at > 500).length).toBeGreaterThanOrEqual(latency === 500 ? 6 : 15);
  expect(result.seen.some(s => s.revision < s.desired && s.at > 500)).toBe(true);
  const dispatchTimes = new Map(result.dispatched.map(item => [item.requestId, item.at]));
  expect(interactive.every(request => dispatchTimes.has(request.request_id))).toBe(true);
  for (let i = 1; i < interactive.length; i++) expect(dispatchTimes.get(interactive[i]!.request_id)! - dispatchTimes.get(interactive[i - 1]!.request_id)!).toBeGreaterThanOrEqual(85);
  for (let i = 1; i < result.seen.length; i++) expect(result.seen[i]!.revision).toBeGreaterThan(result.seen[i - 1]!.revision);
  const final = sent.at(-1)!;
  expect(final.purpose).toBe("confirm"); expect(final.samples).toBe(256); expect(final.horizon_s).toBe(1800);
  expect(final.edit_revision).toBe(result.desired);
  expect(final.receivedAt - result.finishedAt).toBeLessThan(latency + 150);
  expect((await state(page)).predictionFeedback.displayedRevision).toBe(result.desired);
  await testInfo.attach("prediction-latency", { body: JSON.stringify({ latency, sent: sent.length, maximumInFlight: mock.maximumInFlight(), dispatched: result.dispatched, updates: result.seen }), contentType: "application/json" });
});

test("maneuver cumulative progress retains its slot and cancel rejects all canceled results", async ({ page }) => {
  const mock = await schedulerFixture(page); mock.hold();
  const original = (await state(page)).plan;
  await page.evaluate(async () => {
    const path = "/static/src/stores/maneuvers.ts", core = (await import(path)).useManeuversStore();
    core.editor.beginGesture(); core.editor.setNodeDeltaV(core.selectedSegmentId, { radial: 10, prograde: 0, normal: 0 }, "earth");
  });
  await expect.poll(() => mock.requests.at(-1)!.purpose).toBe("interactive");
  const active = mock.requests.at(-1)!, count = mock.requests.length;
  mock.deliver(active, { progress: true });
  await expect.poll(async () => (await state(page)).predictionFeedback.phase).toBe("progress");
  expect((await state(page)).canConfirm).toBe(false);
  await page.evaluate(async () => {
    const path = "/static/src/stores/maneuvers.ts", core = (await import(path)).useManeuversStore();
    core.editor.setNodeDeltaV(core.selectedSegmentId, { radial: 20, prograde: 0, normal: 0 }, "earth");
  });
  await page.waitForTimeout(150);
  expect(mock.requests).toHaveLength(count);
  mock.deliver(active);
  await expect.poll(() => mock.requests.length).toBe(count + 1);
  const canceled = mock.requests.at(-1)!;
  await page.evaluate(async () => { const path = "/static/src/stores/maneuvers.ts"; (await import(path)).useManeuversStore().editor.cancelGesture(); });
  mock.deliver(canceled, { progress: true }); mock.deliver(canceled);
  await expect.poll(() => mock.requests.length).toBe(count + 2);
  const restored = mock.requests.at(-1)!;
  expect((await state(page)).plan).toEqual(original);
  expect((await state(page)).canConfirm).toBe(false);
  mock.deliver(restored);
  await expect.poll(async () => (await state(page)).canConfirm).toBe(true);
  const accepted = (await state(page)).predictionFeedback.displayedRevision;
  mock.deliver(active); mock.deliver(canceled);
  await page.waitForTimeout(50);
  expect((await state(page)).predictionFeedback.displayedRevision).toBe(accepted);
  expect(mock.maximumInFlight()).toBe(1);
});

test("formal idle preview cannot confirm until end and context/time changes invalidate it", async ({ page }) => {
  const mock = await schedulerFixture(page);
  await page.evaluate(async () => {
    const path = "/static/src/stores/maneuvers.ts", core = (await import(path)).useManeuversStore();
    core.editor.beginGesture(); core.editor.setNodeDeltaV(core.selectedSegmentId, { radial: 1, prograde: 0, normal: 0 }, "earth");
  });
  await expect.poll(async () => (await state(page)).predictionFeedback.purpose).toBe("confirm");
  await expect.poll(async () => (await state(page)).predictionFeedback.phase).toBe("ready");
  expect((await state(page)).canConfirm).toBe(false);
  const count = mock.requests.length;
  await page.evaluate(async () => { const path = "/static/src/stores/maneuvers.ts"; (await import(path)).useManeuversStore().editor.endGesture(); });
  await expect.poll(async () => (await state(page)).canConfirm).toBe(true);
  expect(mock.requests).toHaveLength(count);
  mock.emit({ type: "maneuver_state", stream_instance_id: "scheduler-1", context_revision: 1, time_s: 0, maneuver_capabilities: capabilities });
  await expect.poll(async () => (await state(page)).canConfirm).toBe(false);
  mock.emit({ type: "maneuver_state", stream_instance_id: "scheduler-1", context_revision: 0, time_s: 0 });
  expect((await state(page)).contextRevision).toBe(1);
  mock.emit({ type: "state", t: 61, bodies: [] });
  await expect.poll(async () => (await state(page)).runtimeTime).toBe(61);
  expect((await state(page)).canConfirm).toBe(false);
});

test("a complete formal preview confirms when its horizon ends before the interactive local window", async ({ page }) => {
  const mock = await schedulerFixture(page, 0, 200);
  mock.hold();
  await page.evaluate(async () => {
    const path = "/static/src/stores/maneuvers.ts", core = (await import(path)).useManeuversStore();
    core.editor.beginGesture(); core.editor.setNodeDeltaV(core.selectedSegmentId, { radial: 2, prograde: 0, normal: 0 }, "earth");
  });
  await expect.poll(() => mock.requests.at(-1)?.purpose).toBe("interactive");
  mock.deliver(mock.requests.at(-1)!);
  await expect.poll(async () => (await state(page)).displayPreview?.coverage_end_s).toBe(320);
  const revision = (await state(page)).predictionFeedback.displayedRevision;
  await expect.poll(() => mock.requests.at(-1)?.purpose).toBe("confirm");
  mock.resume();
  mock.deliver(mock.requests.at(-1)!);
  await expect.poll(async () => (await state(page)).displayPreview?.purpose).toBe("confirm");
  expect((await state(page)).displayPreview.coverage_end_s).toBe(200);
  expect((await state(page)).predictionFeedback.displayedRevision).toBe(revision);
  expect((await state(page)).canConfirm).toBe(false);
  await page.evaluate(async () => { const path = "/static/src/stores/maneuvers.ts"; (await import(path)).useManeuversStore().editor.endGesture(); });
  await expect.poll(async () => (await state(page)).canConfirm).toBe(true);
  expect((await state(page)).previousDisplayPreview).toBeNull();
  expect(mock.maximumInFlight()).toBe(1);
});

test("resuming input cancels a pending idle formal preview and immediately resumes interactive updates", async ({ page }) => {
  const mock = await schedulerFixture(page); mock.hold();
  await page.evaluate(async () => {
    const path = "/static/src/stores/maneuvers.ts", core = (await import(path)).useManeuversStore();
    core.editor.beginGesture(); core.editor.setNodeDeltaV(core.selectedSegmentId, { radial: 3, prograde: 0, normal: 0 }, "earth");
  });
  await expect.poll(() => mock.requests.at(-1)!.purpose).toBe("interactive");
  mock.deliver(mock.requests.at(-1)!);
  await expect.poll(() => mock.requests.at(-1)!.purpose).toBe("confirm");
  const blocked = mock.requests.at(-1)!;
  const count = mock.requests.length;
  await page.evaluate(async () => {
    const path = "/static/src/stores/maneuvers.ts", core = (await import(path)).useManeuversStore();
    core.editor.setNodeDeltaV(core.selectedSegmentId, { radial: 4, prograde: 0, normal: 0 }, "earth");
  });
  await expect.poll(() => mock.requests.length).toBe(count + 1);
  const resumed = mock.requests.at(-1)!;
  expect(resumed.purpose).toBe("interactive");
  expect(resumed.edit_revision).toBeGreaterThan(blocked.edit_revision);
  expect(mock.commands.filter(command => command.command === "maneuver.cancel_preview" && command.prediction_request_id === blocked.request_id)).toHaveLength(1);
  mock.deliver(resumed);
  await expect.poll(async () => (await state(page)).predictionFeedback.displayedRevision).toBe(resumed.edit_revision);
  expect((await state(page)).canConfirm).toBe(false);
  mock.deliver(blocked); // A completion already in transit cannot restore the canceled formal token.
  expect((await state(page)).canConfirm).toBe(false);
  expect(mock.maximumInFlight()).toBe(1);
});
