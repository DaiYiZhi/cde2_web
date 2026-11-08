// Stable WebSocket, production assets, real ManeuverEditorPort and native service.
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { readFile, writeFile, appendFile } from "node:fs/promises";
import { createHash } from "node:crypto";
import { createWriteStream } from 'node:fs';
import { once } from 'node:events';
import assert from "node:assert/strict";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const require = createRequire(resolve(root, "src/frontend/package.json"));
const { chromium } = require("@playwright/test");
const config = JSON.parse(await new Promise(resolve => {
  let input = ""; process.stdin.on("data", data => input += data); process.stdin.on("end", () => resolve(input));
}));
if (process.env.CONDA_PREFIX) {
  process.env.LD_LIBRARY_PATH = `${process.env.CONDA_PREFIX}/lib${process.env.LD_LIBRARY_PATH ? ":" + process.env.LD_LIBRARY_PATH : ""}`;
  process.env.FONTCONFIG_PATH ||= `${process.env.CONDA_PREFIX}/etc/fonts`;
}
const sha = value => createHash("sha256").update(value).digest("hex");

import { installProbe } from './orbital_browser_observer.mjs';

function installWorkerProbe() {
  const now = () => performance.timeOrigin + performance.now();
  const entries = globalThis.__deliveryWorker = [];
  const parse = JSON.parse, post = self.postMessage.bind(self);
  JSON.parse = function (...args) {
    const start = now(), value = parse.apply(this, args), end = now();
    if (value?.preview) entries.push({ request_id: value.request_id,
      sequence: value.trajectory?.sequence, kind: value.trajectory?.kind,
      parse_start: start, parse_end: end });
    return value;
  };
  self.postMessage = function (message, ...args) {
    const packet = message?.event;
    const row = packet?.preview ? entries.findLast(e => e.request_id === packet.request_id
      && e.sequence === packet.trajectory?.sequence && e.kind === packet.trajectory?.kind) : null;
    if (row) row.post_start = now();
    const value = post(message, ...args);
    if (row) row.post_end = now();
    return value;
  };
}

const helper = spawn(config.python, [resolve(root, "tools/benchmarks/orbital_delivery.py"), "--serve"], {
  cwd: root, env: { ...process.env, PYTHONPATH: "" }, stdio: ["pipe", "pipe", "pipe"],
});
let stderr = "";
helper.stderr.on("data", data => { stderr += data; });
const closed = new Promise(resolve => helper.once("close", (code, signal) => resolve({ code, signal })));
const lines = createInterface({ input: helper.stdout });
const ready = new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(Error(`Service timeout: ${stderr}`)), 45000);
  helper.once("exit", code => { clearTimeout(timer); reject(Error(`Service exited ${code}: ${stderr}`)); });
  lines.on("line", line => {
    if (line.startsWith('{"url":')) { clearTimeout(timer); resolve(JSON.parse(line).url); }
  });
});
helper.stdin.write(JSON.stringify(config)+"\n");
let browser, page, failure;
const result = { rows: [], errors: [], resources: [] };
try {
  const url = await ready;
  browser = await chromium.launch({ headless: true });
  result.browser = { version: browser.version(), executable_sha256: sha(await readFile(chromium.executablePath())),
    headless: true, viewport: { width: 1600, height: 1100 } };
  const context = await browser.newContext({ viewport: result.browser.viewport, deviceScaleFactor: 1 });
  await context.addInitScript(installProbe, { diagnostic: config.delivery_diagnostic, retention: config.observer || 'bounded' });
  page = await context.newPage();
  const instruments = [];
  if (config.delivery_diagnostic) page.on('worker', worker => instruments.push(worker.evaluate(installWorkerProbe)));
  page.on("pageerror", error => result.errors.push(String(error)));
  await page.goto(`${url}/static/`);
  await page.waitForFunction(() => { try { return __rail.state().online && __rail.stores().get("stream").catalog.length === 29; } catch { return false; } });
  await Promise.all(instruments);
  result.time_origin = await page.evaluate(() => performance.timeOrigin);
  const fixture = await (await context.request.get(`${url}/bench/fixture`)).json();
  await page.evaluate(async fixture => {
    const workspace = __rail.stores().get("workspace");
    workspace.focusBodyIdx = fixture.ship_index;
    workspace.referenceBodyIdx = fixture.earth_index;
    await __rail.port().execute({ op: "import", plan: fixture.plan });
    await __rail.port().execute({ op: "select", id: "node-0" });
    await __rail.port().execute({ op: "settings", patch: { reference: "earth", samples: 256, horizon: 3600 } });
  }, fixture);
  await page.getByRole("button", { name: "机动编辑", exact: true }).click();
  await page.waitForFunction(() => __rail.state().referenceFresh && !__rail.state().busy && __rail.state().planningReady, null, { timeout: 45000 });
  await page.waitForTimeout(300);
  result.view = await page.evaluate(metersPerUnit => {
    const stores = __rail.stores(), workspace = stores.get("workspace"), frame = stores.get("stream").viewerFrame;
    const camera = { ...workspace.cameraState, zoom: 1.15*frame.fitExtent/(7000000/metersPerUnit) };
    workspace.setCameraState(camera);
    return { camera, fit_extent: frame.fitExtent };
  }, fixture.meters_per_unit);
  await page.waitForFunction(() => {
    const box = document.querySelector('[data-testid="maneuver-reference-track"]')?.getBBox();
    return box?.width >= 100 && box.height >= 100;
  });
  const profiler = config.cpu_profile ? await context.newCDPSession(page) : null;
  if (profiler) { await profiler.send('Profiler.enable'); await profiler.send('Profiler.start'); }
  const control = async action => (await context.request.post(`${url}/bench/control/${action}`)).json();
  const trace = { commands: [], edits: [], rows: [], connections: 0 };
  const observerBatches = [];
  async function drainObserver(force = false) {
    if (config.observer === 'legacy' && !force) return;
    const batch = await page.evaluate(() => ({ data: __rail.export(), counts: __rail.counts() }));
    const data = batch.data;
    // Persist the full raw history (including SVG strings) before releasing its
    // browser owners. The timing endpoints have already been recorded.
    await appendFile(resolve(config.scratch, 'observer.jsonl'), JSON.stringify(data)+'\n');
    trace.commands.push(...data.commands); trace.edits.push(...data.edits);
    if (config.delivery_diagnostic) (result.render_frames ||= []).push(...data.frames);
    trace.rows.push(...data.rows.map(({ path_sha_input, ...row }) => ({ ...row,
      ...(path_sha_input ? { path_sha256: sha(path_sha_input), path_chars: path_sha_input.length } : {}) })));
    const after = await page.evaluate(batch => __rail.ack(batch), {
      ids: data.rows.map(row => row.request.request_id), commands: data.commands.length,
      edits: data.edits.length, frames: data.frames.length });
    observerBatches.push({ before: batch.counts, after });
  }
  async function capture(kind, index, start, after, interactive = false, metadata = {}) {
    const purpose = kind === 'phase_rapid_gestures' ? null : interactive ? 'interactive' : 'confirm';
    await page.waitForFunction(({ after, purpose }) => Object.values(__rail.rows).some(row => row.sent >= after && row.full_frame
      && (!purpose || row.request.purpose === purpose)
      && row.request.edit_revision === __rail.state().predictionFeedback.desiredRevision), { after, purpose }, { timeout: 45000 });
    const raw = await page.evaluate(({ after, purpose }) => Object.values(__rail.rows).filter(row => row.sent >= after && row.full_frame
      && (!purpose || row.request.purpose === purpose)
      && row.request.edit_revision === __rail.state().predictionFeedback.desiredRevision).at(-1), { after, purpose });
    const response = await context.request.get(`${url}/bench/evidence/${encodeURIComponent(raw.request.request_id)}`);
    assert(response.ok(), await response.text());
    const server = await response.json();
    assert(server.complete && (interactive || !raw.display.stale));
    assert.equal(raw.display.points, server.points);
    // Native sampling includes event-side points. Requested density stays fixed.
    assert.equal(raw.request.samples, kind.startsWith('large_') ? 8192 : 256);
    if (raw.request.purpose === 'interactive') assert(server.points <= 64 && !raw.display.can_confirm);
    const row = { kind, index, ...metadata, metrics_ms: { first_frame: raw.first_frame-start, full_frame: raw.full_frame-start,
      first_geometry: raw.first_geometry-start, full_geometry: raw.full_geometry-start,
      dispatch: raw.sent-start, dispatch_first_frame: raw.first_frame-raw.sent,
      request_full_frame: raw.full_frame-raw.sent, server_complete: server.final_broadcast_ms },
      raw: { ...raw, path_sha_input: undefined, path_sha256: sha(raw.path_sha_input) }, server };
    result.rows.push(row);
    await appendFile(resolve(config.scratch, "samples.jsonl"), JSON.stringify(row)+"\n");
    // A new plan may automatically query a reference after the preview final.
    // Its busy lock is not a missing preview geometry; wait outside timing.
    if (!interactive) await page.waitForFunction(() => __rail.state().canConfirm && !__rail.state().busy, null, { timeout: 45000 });
    await drainObserver();
    return row;
  }
  const button = page.getByRole("button", { name: "更新预览", exact: true });
  let start = await page.evaluate(async () => { const at = performance.now(); await __rail.port().execute({ op: "preview" }); return at; });
  await capture("first_confirm", 0, start, start);
  let value = 6;
  if (config.mode === 'phases') {
    for (let index = 0; index < config.repeats; index++) {
      for (const phase of ['quiet', 'fixed40', 'after_full', 'continuous30', 'rapid_gestures']) {
        const input = await page.evaluate(async ({ phase, value }) => {
          const b = __rail, wait = ms => new Promise(resolve => setTimeout(resolve, ms));
          await wait(150);
          let anchor = null;
          if (phase === 'fixed40' || phase === 'after_full') {
            const before = performance.now();
            await b.port().execute({ op: 'preview' });
            anchor = Object.values(b.rows).findLast(row => row.sent >= before && row.request.command === 'maneuver.preview');
            if (!anchor) throw Error('Missing phase anchor');
            if (phase === 'fixed40') await wait(Math.max(0, anchor.sent+40-performance.now()));
            else while (!anchor.full_frame) await wait(1);
          }
          await b.port().execute({ op: 'begin' });
          let at = await b.delta(value);
          if (phase === 'continuous30' || phase === 'rapid_gestures') {
            for (let i = 1; i < 12; i++) {
              await wait(1000/30);
              if (phase === 'rapid_gestures') {
                await b.port().execute({ op: 'end' });
                await b.port().execute({ op: 'begin' });
              }
              at = await b.delta(value+i/100);
            }
          }
          return { at, anchor_id: anchor?.request.request_id, anchor_sent: anchor?.sent,
            anchor_full_frame: anchor?.full_frame };
        }, { phase, value: value++ });
        const sample = await capture('phase_'+phase, index, input.at, input.at-200, true, { phase_input: input });
        const stopped = await page.evaluate(async () => { const at = performance.now(); await __rail.port().execute({ op: 'end' });
          return { at, reused: __rail.state().canConfirm && !__rail.state().busy }; });
        if (stopped.reused) {
          const outcome = { phase, index, at: stopped.at, kind: 'settle_reused',
            request_id: sample.raw.request.request_id, revision: sample.raw.request.edit_revision };
          (result.phase_outcomes ||= []).push(outcome);
          await appendFile(resolve(config.scratch, 'phase-outcomes.jsonl'), JSON.stringify(outcome)+'\n');
        } else await capture('settle_'+phase, index, stopped.at, stopped.at-200);
      }
    }
  } else {
  for (let index = 0; index < config.repeats; index++) {
    start = await page.evaluate(value => __rail.delta(value), value++);
    await capture("hot_reintegrate", index, start, start);
    // H1 stops retention under churn. Repeating the same physical identity
    // reopens admission; this explicitly untimed request primes a true hit.
    start = await page.evaluate(async () => { const at = performance.now(); await __rail.port().execute({ op: "preview" }); return at; });
    await capture("hit_prime", index, start, start);
    start = await page.evaluate(async () => { const at = performance.now(); await __rail.port().execute({ op: "preview" }); return at; });
    await capture("trajectory_hit", index, start, start);
    start = await page.evaluate(async value => {
      await __rail.port().execute({ op: 'begin' });
      return __rail.delta(value);
    }, value++);
    await capture('interactive', index, start, start, true);
    // One real gesture, production 100 ms throttle, 250 ms settle, no confirm storm.
    start = await page.evaluate(async value => {
      for (let i = 0; i < 8; i++) {
        await __rail.delta(value+i/10);
        await new Promise(resolve => setTimeout(resolve, 20));
      }
      const stopped = performance.now();
      await __rail.port().execute({ op: "end" });
      return stopped;
    }, value++);
    await capture("gesture_settle", index, start, start);
    // An ordinary confirm followed by resumed input one 60 Hz frame later.
    start = await page.evaluate(async value => {
      await __rail.delta(value);
      await __rail.port().execute({ op: "preview" });
      await new Promise(resolve => setTimeout(resolve, 16));
      return __rail.delta(value+.1);
    }, value++);
    await capture("cancel_confirm", index, start, start);
  }
  result.resources.push({ phase: "repeated_edits", value: await control("resources") });
  const memorySession = await context.newCDPSession(page);
  await memorySession.send('Performance.enable');
  result.browser_resources = [{ phase: 'normal_complete',
    dom: await memorySession.send('Memory.getDOMCounters'),
    metrics: await memorySession.send('Performance.getMetrics') }];
  for (let index = 0; index < config.large_repeats; index++) {
    start = await page.evaluate(async value => {
      await __rail.port().execute({ op: "begin" });
      await __rail.port().execute({ op: "settings", patch: { samples: 8192, horizon: 12000 } });
      const at = await __rail.delta(value);
      await __rail.port().execute({ op: "end" });
      return at;
    }, value++);
    await capture("large_reintegrate", index, start, start);
    start = await page.evaluate(async () => { const at = performance.now(); await __rail.port().execute({ op: "preview" }); return at; });
    await capture("large_prime", index, start, start);
    start = await page.evaluate(async () => { const at = performance.now(); await __rail.port().execute({ op: "preview" }); return at; });
    await capture("large_hit", index, start, start);
  }
  }
  const memorySession = await context.newCDPSession(page);
  await memorySession.send('Performance.enable');
  result.browser_resources ||= [];
  await page.evaluate(async () => {
    await __rail.port().execute({ op: "settings", patch: { samples: 256, horizon: 3600 } });
  });
  await page.waitForFunction(() => __rail.state().canConfirm && !__rail.state().busy, null, { timeout: 45000 });
  await page.screenshot({ path: resolve(config.scratch, "display.png") });
  await page.waitForTimeout(500);
  result.browser_resources.push({ phase: 'large_idle_drain',
    dom: await memorySession.send('Memory.getDOMCounters'),
    metrics: await memorySession.send('Performance.getMetrics') });
  result.resources.push({ phase: "idle_drain", value: await control("resources") });
  const browserMemory = async phase => ({ phase,
    dom: await memorySession.send('Memory.getDOMCounters'),
    metrics: await memorySession.send('Performance.getMetrics'),
    observer: await page.evaluate(() => __rail.counts()) });
  async function heapSnapshot(label) {
    const output = createWriteStream(resolve(config.scratch, label+'.heapsnapshot'), { flags: 'wx' });
    const chunk = ({ chunk }) => output.write(chunk);
    memorySession.on('HeapProfiler.addHeapSnapshotChunk', chunk);
    try {
      await memorySession.send('HeapProfiler.takeHeapSnapshot', { reportProgress: false });
    } finally {
      memorySession.off('HeapProfiler.addHeapSnapshotChunk', chunk);
      output.end(); await once(output, 'finish');
    }
  }
  if (config.mode === 'resources') {
    result.memory_diagnostic = [await browserMemory('idle_ungc')];
    // Heap snapshots collect garbage. They are independent attribution data;
    // neither these values nor forced GC may replace the uncollected guard.
    await memorySession.send('HeapProfiler.enable');
    if (config.snapshot_before_release) {
      await heapSnapshot('retained-before-release');
      result.memory_diagnostic.push(await browserMemory('snapshot_gc_before_release'));
    }
    await drainObserver(true);
    result.memory_diagnostic.push(await browserMemory('export_release'));
    await memorySession.send('HeapProfiler.collectGarbage');
    result.memory_diagnostic.push(await browserMemory('explicit_gc_after_release'));
    await heapSnapshot('retained-after-release');
  }
  await drainObserver(true);
  trace.connections = await page.evaluate(() => __rail.connections);
  result.observer = { retention: config.observer || 'bounded', batches: observerBatches,
    final: await page.evaluate(() => __rail.counts()) };
  result.trace = trace;
  if (config.delivery_diagnostic) {
    result.worker_trace = await page.workers()[0].evaluate(() => __deliveryWorker);
    result.render_frames_remaining = await page.evaluate(() => __rail.frames);
  }
  if (profiler) {
    const { profile } = await profiler.send('Profiler.stop');
    await writeFile(resolve(config.scratch, 'main.cpuprofile'), JSON.stringify(profile));
  }
  assert.equal(trace.connections, 1);
  assert(!trace.commands.some(({ packet }) => ["maneuver.commit", "maneuver.update"].includes(packet.command)));
  assert.deepEqual(result.errors, []);
} catch (error) {
  failure = error;
  result.failure = String(error.stack || error);
  if (page) {
    await page.screenshot({ path: resolve(config.scratch, "failure.png") }).catch(() => {});
    result.debug = await page.evaluate(() => ({ state: { feedback: __rail.state().predictionFeedback,
      error: __rail.state().error, canConfirm: __rail.state().canConfirm, busy: __rail.state().busy },
      rows: Object.values(__rail.rows).map(({ path_sha_input, ...r }) => r), commands: __rail.commands })).catch(String);
  }
} finally {
  if (browser) await browser.close();
  helper.stdin.end();
  const timer = setTimeout(() => helper.kill("SIGTERM"), 10000);
  result.cleanup = await closed;
  clearTimeout(timer); lines.close();
  result.service_stderr = stderr;
  await writeFile(resolve(config.scratch, "result.json"), JSON.stringify(result, null, 2), { flag: "wx" });
}
if (failure) throw failure;
assert.equal(result.cleanup.code, 0, stderr);
console.log(JSON.stringify({ rows: result.rows.length, passed: true }));
