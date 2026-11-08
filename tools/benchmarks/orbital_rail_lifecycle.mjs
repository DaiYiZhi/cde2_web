// Stable WebSocket, production assets, real ManeuverEditorPort and native service.
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { readFile, writeFile, appendFile } from "node:fs/promises";
import { createHash } from "node:crypto";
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

function installProbe() {
  const now = () => performance.now(), raf = requestAnimationFrame.bind(window);
  const b = globalThis.__rail = { rows: {}, commands: [], edits: [], last: null, connections: 0 };
  b.stores = () => document.querySelector("#app").__vue_app__.config.globalProperties.$pinia._s;
  b.port = () => b.stores().get("maneuver-interaction").port;
  b.state = () => b.port().readonlyState.snapshot();
  b.delta = async value => {
    const at = now();
    await b.port().execute({ op: "delta", id: "node-0", value: [0, value, 0], reference: "earth" });
    b.edits.push({ at, value, revision: b.state().predictionFeedback.desiredRevision });
    return at;
  };
  class Socket extends WebSocket {
    constructor(...args) { super(...args); b.connections++; }
    send(raw) {
      const packet = JSON.parse(raw), at = now();
      b.commands.push({ at, packet });
      if (["maneuver.preview", "maneuver.reference"].includes(packet.command))
        b.rows[packet.request_id] = { request: packet, sent: at, main: [], geometry: [] };
      return super.send(raw);
    }
  }
  globalThis.WebSocket = Socket;
  const NativeWorker = Worker;
  globalThis.Worker = class extends NativeWorker {
    set onmessage(callback) {
      super.onmessage = event => {
        const at = now(), packet = event.data?.event, row = b.rows[packet?.request_id];
        const entry = row ? { at, kind: packet.trajectory?.kind, progress: !!packet.progress,
          ok: packet.ok, code: packet.code, queued: !!packet.queued } : null;
        callback.call(this, event);
        if (entry) {
          entry.end = now(); row.main.push(entry);
          if (!entry.queued && !entry.progress) row.terminal = entry.end;
          if (packet.preview) b.last = { row, packet };
        }
      };
    }
  };
  const measure = performance.measure.bind(performance);
  performance.measure = (name, ...args) => {
    const result = measure(name, ...args);
    if (name !== "cde2.maneuver.prediction-input-to-render" || !b.last) return result;
    const { row, packet } = b.last, state = b.state(), preview = state.displayPreview;
    if (row.full_frame || !preview || preview.edit_revision !== row.request.edit_revision
      || preview.edit_revision !== state.predictionFeedback.desiredRevision) return result;
    const element = document.querySelector('[data-testid="maneuver-candidate-track"]');
    const path = element?.getAttribute("d") || "";
    if (!path.includes("L")) return result;
    const box = element.getBBox();
    if (box.width < 16 || box.height < 16) return result;
    const at = now(), full = packet.trajectory?.kind === "final" && preview.complete && !state.previewStale;
    row.geometry.push({ at, full, revision: preview.edit_revision, width: box.width, height: box.height });
    if (row.first_geometry == null) {
      row.first_geometry = at;
      raf(() => { row.first_frame ??= now(); });
    }
    if (full && row.full_geometry == null) {
      row.full_geometry = at;
      row.path_sha_input = path;
      row.display = { revision: preview.edit_revision, displayed_revision: state.predictionFeedback.displayedRevision,
        points: preview.times_s.length, coverage: [preview.coverage_start_s, preview.coverage_end_s],
        can_confirm: state.canConfirm, stale: state.previewStale, complete: preview.complete };
      raf(() => { row.full_frame = now(); });
    }
    return result;
  };
}

const helper = spawn(config.python, [resolve(root, "tools/benchmarks/orbital_rail_lifecycle.py"), "--serve"], {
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
  await context.addInitScript(installProbe);
  page = await context.newPage();
  page.on("pageerror", error => result.errors.push(String(error)));
  await page.goto(`${url}/static/`);
  await page.waitForFunction(() => { try { return __rail.state().online && __rail.stores().get("stream").catalog.length === 29; } catch { return false; } });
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
  const control = async action => (await context.request.post(`${url}/bench/control/${action}`)).json();
  async function capture(kind, index, start, after) {
    await page.waitForFunction(after => Object.values(__rail.rows).some(row => row.sent >= after && row.full_frame
      && row.request.edit_revision === __rail.state().predictionFeedback.desiredRevision), after, { timeout: 45000 });
    const raw = await page.evaluate(after => Object.values(__rail.rows).filter(row => row.sent >= after && row.full_frame
      && row.request.edit_revision === __rail.state().predictionFeedback.desiredRevision).at(-1), after);
    const response = await context.request.get(`${url}/bench/evidence/${encodeURIComponent(raw.request.request_id)}`);
    assert(response.ok(), await response.text());
    const server = await response.json();
    assert(server.complete && !raw.display.stale);
    assert.equal(raw.display.points, server.points);
    const row = { kind, index, metrics_ms: { first_frame: raw.first_frame-start, full_frame: raw.full_frame-start,
      first_geometry: raw.first_geometry-start, full_geometry: raw.full_geometry-start,
      request_full_frame: raw.full_frame-raw.sent, server_complete: server.final_broadcast_ms },
      raw: { ...raw, path_sha_input: undefined, path_sha256: sha(raw.path_sha_input) }, server };
    result.rows.push(row);
    await appendFile(resolve(config.scratch, "samples.jsonl"), JSON.stringify(row)+"\n");
    // A new plan may automatically query a reference after the preview final.
    // Its busy lock is not a missing preview geometry; wait outside timing.
    await page.waitForFunction(() => __rail.state().canConfirm && !__rail.state().busy, null, { timeout: 45000 });
    return row;
  }
  const button = page.getByRole("button", { name: "更新预览", exact: true });
  let start = await page.evaluate(async () => { const at = performance.now(); await __rail.port().execute({ op: "preview" }); return at; });
  await capture("first_confirm", 0, start, start);
  let value = 6;
  for (let index = 0; index < config.repeats; index++) {
    start = await page.evaluate(value => __rail.delta(value), value++);
    await capture("hot_reintegrate", index, start, start);
    // H1 stops retention under churn. Repeating the same physical identity
    // reopens admission; this explicitly untimed request primes a true hit.
    start = await page.evaluate(async () => { const at = performance.now(); await __rail.port().execute({ op: "preview" }); return at; });
    await capture("hit_prime", index, start, start);
    start = await page.evaluate(async () => { const at = performance.now(); await __rail.port().execute({ op: "preview" }); return at; });
    await capture("trajectory_hit", index, start, start);
    // One real gesture, production 100 ms throttle, 250 ms settle, no confirm storm.
    start = await page.evaluate(async value => {
      await __rail.port().execute({ op: "begin" });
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
  await page.evaluate(async () => {
    await __rail.port().execute({ op: "settings", patch: { samples: 256, horizon: 3600 } });
  });
  await page.waitForFunction(() => __rail.state().canConfirm && !__rail.state().busy, null, { timeout: 45000 });
  // A cold reference is cancelled by a real plan edit. Count the first partial
  // load and the subsequent recovery separately in the diagnostic scan trace.
  await control("crash");
  start = await page.evaluate(async value => {
    const at = performance.now();
    await __rail.port().execute({ op: "new", empty: true });
    return at;
  }, value);
  await page.waitForFunction(after => Object.values(__rail.rows).some(r => r.sent >= after && r.request.command === "maneuver.reference"), start);
  await page.waitForTimeout(100);
  start = await page.evaluate(async ({ plan, value }) => {
    const at = performance.now();
    plan.segments[0].delta_v_m_s = value;
    await __rail.port().execute({ op: "import", plan });
    await __rail.port().execute({ op: "select", id: "node-0" });
    return at;
  }, { plan: fixture.plan, value: value++ });
  await capture("cancel_reference", 0, start, start);
  // Rebuild after a real owned-worker death. No production processes are touched.
  for (let index = 0; index < config.recovery_repeats; index++) {
    await control("crash");
    start = await page.evaluate(value => __rail.delta(value), value++);
    await capture("crash_recovery", index, start, start);
  }
  // Force the actual deadline path while a fresh worker is loading.
  await control("crash");
  await page.evaluate(async value => { await __rail.delta(value); await __rail.port().execute({ op: "preview" }); }, value++);
  await control("timeout");
  await page.waitForFunction(() => !__rail.state().busy, null, { timeout: 45000 });
  start = await page.evaluate(value => __rail.delta(value), value++);
  await capture("timeout_recovery", 0, start, start);
  await page.screenshot({ path: resolve(config.scratch, "display.png") });
  await page.waitForTimeout(500);
  result.resources.push({ phase: "idle_drain", value: await control("resources") });
  const trace = await page.evaluate(() => ({ commands: __rail.commands, edits: __rail.edits,
    connections: __rail.connections, rows: Object.values(__rail.rows).map(({ path_sha_input, ...row }) => row) }));
  result.trace = trace;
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
