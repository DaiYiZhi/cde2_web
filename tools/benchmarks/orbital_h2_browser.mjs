// Standalone managed diagnostic. Resolve the existing pinned Playwright package;
// never install dependencies or substitute a Vite development frontend.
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

function installMainProbe() {
  const epoch = () => performance.timeOrigin + performance.now();
  const bench = globalThis.__h2 = { active: null, commands: [], errors: [], workers: [] };
  bench.stores = () => document.querySelector("#app").__vue_app__.config.globalProperties.$pinia._s;
  bench.state = () => bench.stores().get("maneuver-interaction").port.readonlyState.snapshot();
  const nativeRAF = requestAnimationFrame.bind(window);
  const originalMeasure = performance.measure.bind(performance);
  bench.arm = () => {
    const row = { input: null, sent: null, request: null, received: [], main: [], frames: [],
      geometry: [], render_cpu_ms: 0, render_calls: 0, done: false };
    row.finished = new Promise(resolve => row.resolve = resolve);
    bench.active = row;
  };
  document.addEventListener("pointerdown", event => {
    const row = bench.active;
    if (row && !row.input && event.target.closest("button")?.textContent.trim() === "更新预览") row.input = epoch();
  }, true);
  class BenchSocket extends WebSocket {
    constructor(...args) {
      super(...args);
      this.addEventListener("message", event => {
        const at = epoch(), row = bench.active;
        if (!row?.request || typeof event.data !== "string" || !event.data.includes(row.request.request_id)) return;
        // Correlate headers without a second JSON parse of the trajectory.
        const kind = /"kind"\s*:\s*"(chunk|final)"/.exec(event.data)?.[1];
        const sequence = /"sequence"\s*:\s*(\d+)/.exec(event.data)?.[1];
        row.received.push({ at, length: event.data.length, kind, sequence: sequence == null ? null : Number(sequence) });
      });
    }
    send(raw) {
      const packet = JSON.parse(raw), row = bench.active;
      bench.commands.push(packet);
      if (row?.input && !row.sent && packet.command === "maneuver.preview") {
        row.request = packet; row.sent = epoch();
      }
      return super.send(raw);
    }
  }
  globalThis.WebSocket = BenchSocket;
  const NativeWorker = Worker;
  globalThis.Worker = class extends NativeWorker {
    constructor(...args) { super(...args); bench.workers.push(this); }
    set onmessage(callback) {
      super.onmessage = event => {
        const at = epoch(), packet = event.data?.event, row = bench.active;
        const matches = row?.request && packet?.request_id === row.request.request_id && packet.preview;
        const entry = matches ? { at, end: null, kind: packet.trajectory?.kind,
          sequence: packet.trajectory?.sequence, revision: packet.edit_revision, progress: !!packet.progress } : null;
        if (entry) row.main.push(entry);
        callback.call(this, event);
        if (entry) {
          entry.end = epoch();
          row.latest = entry;
          queueMicrotask(() => { entry.flush_end = epoch(); });
        }
      };
    }
  };
  globalThis.requestAnimationFrame = callback => nativeRAF(time => {
    const row = bench.active, start = epoch();
    callback(time);
    if (row?.input && !row.done) {
      const duration = epoch() - start;
      row.render_cpu_ms += duration;
      row.render_calls++;
      row.frames.push({ start, duration });
    }
  });
  performance.measure = (name, ...args) => {
    const result = originalMeasure(name, ...args);
    const row = bench.active;
    if (name !== "cde2.maneuver.prediction-input-to-render" || !row?.request || row.done || !row.latest) return result;
    const state = bench.state(), preview = state.displayPreview;
    // Never count a retained old path or a response for a different edit.
    if (!preview || preview.edit_revision !== row.request.edit_revision || row.latest.revision !== row.request.edit_revision) return result;
    const element = document.querySelector('[data-testid="maneuver-candidate-track"]');
    const path = element?.getAttribute("d") || "";
    if (!path.includes("L") || !element.isConnected) return result;
    const at = epoch();
    const full = row.latest.kind === "final" && preview.complete === true && state.canConfirm && !state.previewStale;
    row.geometry.push({ at, full, sequence: row.latest.sequence, coverage: preview.coverage_end_s,
      revision: preview.edit_revision, path_length: path.length });
    if (row.first_geometry == null) {
      row.first_geometry = at;
      row.first_path = path;
      nativeRAF(() => { row.first_frame ??= epoch(); });
    }
    if (full && row.full_geometry == null) {
      row.full_geometry = at;
      nativeRAF(() => {
        row.full_frame = epoch(); row.done = true; row.resolve();
      });
    }
    return result;
  };
}

function installWorkerProbe() {
  const now = () => performance.timeOrigin + performance.now();
  const entries = globalThis.__h2worker = [];
  const parse = JSON.parse, post = self.postMessage.bind(self);
  JSON.parse = function (...args) {
    const start = now(), result = parse.apply(this, args), end = now();
    if (result?.command === "maneuver.preview" && result.preview) entries.push({
      request_id: result.request_id, sequence: result.trajectory?.sequence, kind: result.trajectory?.kind,
      parse_start: start, parse_end: end, parse_cpu_ms: end - start, bytes_utf16: args[0].length * 2,
    });
    return result;
  };
  self.postMessage = function (message, ...args) {
    const packet = message?.event;
    const entry = packet?.preview ? entries.findLast(e => e.request_id === packet.request_id && e.sequence === packet.trajectory?.sequence) : null;
    if (entry) entry.post_start = now();
    const result = post(message, ...args);
    if (entry) entry.post_end = now();
    return result;
  };
}

const helper = spawn(config.python, [resolve(root, "tools/benchmarks/orbital_h2_browser.py"), "--serve"], {
  cwd: root, env: { ...process.env, PYTHONPATH: "", CDE2_DATA_ROOT: resolve(config.scratch, "data") },
  stdio: ["pipe", "pipe", "pipe"],
});
let stderr = "";
helper.stderr.on("data", data => { stderr += data; });
const helperClosed = new Promise(resolve => helper.once("close", (code, signal) => resolve({ code, signal })));
const lines = createInterface({ input: helper.stdout });
const ready = new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(Error(`Service startup timed out: ${stderr}`)), 30000);
  helper.once("error", error => { clearTimeout(timer); reject(error); });
  helper.once("exit", code => { clearTimeout(timer); reject(Error(`Service exited ${code}: ${stderr}`)); });
  lines.on("line", line => {
    if (line.startsWith('{"url":')) { clearTimeout(timer); resolve(JSON.parse(line).url); }
  });
});
helper.stdin.write(JSON.stringify(config) + "\n");
let browser, page;
const result = { rows: [], errors: [], cleanup: null };
let failure;
try {
  const url = await ready;
  browser = await chromium.launch({ headless: true });
  result.browser = { version: browser.version(), executable: chromium.executablePath(),
    executable_sha256: sha(await readFile(chromium.executablePath())), headless: true, viewport: { width: 1600, height: 1100 }, device_scale_factor: 1 };
  const context = await browser.newContext({ viewport: result.browser.viewport, deviceScaleFactor: 1 });
  await context.addInitScript(installMainProbe);
  page = await context.newPage();
  page.on("pageerror", error => result.errors.push(String(error)));
  const instrumentation = [];
  page.on("worker", worker => instrumentation.push(worker.evaluate(installWorkerProbe)));
  await page.goto(`${url}/static/`);
  await page.waitForFunction(() => {
    try { return __h2.stores().get("stream").catalog.length >= 2 && __h2.state().online; } catch { return false; }
  });
  await Promise.all(instrumentation);
  assert.equal(page.workers().length, 1);
  const fixture = await (await context.request.get(`${url}/bench/fixture`)).json();
  await page.evaluate(async fixture => {
    const stores = __h2.stores(), port = stores.get("maneuver-interaction").port;
    stores.get("workspace").focusBodyIdx = fixture.ship_index;
    stores.get("workspace").referenceBodyIdx = 0;
    await port.execute({ op: "import", plan: fixture.plan });
    await port.execute({ op: "select", id: "node-2" });
    await port.execute({ op: "settings", patch: { reference: "earth", samples: 8192, horizon: 12000 } });
  }, fixture);
  await page.getByRole("button", { name: "机动编辑", exact: true }).click();
  await page.waitForFunction(() => __h2.state().referenceFresh && !__h2.state().busy && __h2.state().planningReady, null, { timeout: 45000 });
  // Let the initial camera/layout settle; this is outside all measurements.
  await page.waitForTimeout(500);
  result.view = await page.evaluate(() => {
    const stores = __h2.stores(), workspace = stores.get("workspace"), frame = stores.get("stream").viewerFrame;
    if (!workspace.cameraState || !frame?.scale) throw Error("Camera/frame is not ready");
    // Undo fit-to-all shrinking from the distant Rail sources. Keep all bodies
    // and their real coordinates; only choose the same 7000 km orbital view.
    const camera = { ...workspace.cameraState, zoom: 1.15 * frame.fitExtent / 7000000 };
    workspace.setCameraState(camera);
    return { fit_extent: frame.fitExtent, frame_scale: frame.scale, camera, orbital_extent_m: 7000000 };
  });
  await page.waitForFunction(() => {
    const box = document.querySelector('[data-testid="maneuver-reference-track"]')?.getBBox();
    return box?.width >= 100 && box.height >= 100;
  });
  await page.waitForTimeout(300);
  result.browser.environment = await page.evaluate(() => {
    const canvas = document.querySelector('[data-testid="three-viewer"] canvas'), gl = canvas?.getContext("webgl2");
    const debug = gl?.getExtension("WEBGL_debug_renderer_info");
    return { userAgent: navigator.userAgent, hardwareConcurrency: navigator.hardwareConcurrency,
      devicePixelRatio, renderer: debug ? gl.getParameter(debug.UNMASKED_RENDERER_WEBGL) : null,
      vendor: debug ? gl.getParameter(debug.UNMASKED_VENDOR_WEBGL) : null };
  });
  result.setup_commands = await page.evaluate(() => __h2.commands);
  assert.equal(result.setup_commands.filter(p => p.command === "maneuver.preview").length, 0, "Setup warmed the preview cache");
  const button = page.getByRole("button", { name: "更新预览", exact: true });
  for (let index = 0; index <= config.repeats; index++) {
    await page.evaluate(() => __h2.arm());
    await button.click();
    await page.evaluate(() => Promise.race([__h2.active.finished,
      new Promise((_, reject) => setTimeout(() => reject(Error("No complete valid rendered preview")), 45000))]));
    const raw = await page.evaluate(() => {
      const { finished, resolve, first_path, ...row } = __h2.active;
      const state = __h2.state();
      const element = document.querySelector('[data-testid="maneuver-candidate-track"]');
      const path = element.getAttribute("d");
      // Validate screen geometry after timing. Reading layout inside the draw
      // probe would force a synchronous layout and distort frame latency.
      const first = element.cloneNode(false);
      first.removeAttribute("data-testid"); first.setAttribute("d", first_path); first.style.visibility = "hidden";
      element.ownerSVGElement.append(first);
      const bounds = node => { const b = node.getBBox(); return { x: b.x, y: b.y, width: b.width, height: b.height }; };
      const first_bounds = bounds(first), full_bounds = bounds(element);
      first.remove();
      const viewport = element.ownerSVGElement.getBoundingClientRect();
      const preview = state.preview;
      return { ...row, first_bounds, full_bounds, viewport: { width: viewport.width, height: viewport.height },
        display: { path, node_ids: state.nodes.map(n => n.segment_id),
        node_revisions: state.nodes.map(n => n.revision), plan_revision: state.plan.revision,
        edit_revision: preview.edit_revision, displayed_revision: state.predictionFeedback.displayedRevision,
        context_revision: state.contextRevision, selected_node: state.selectedSegmentId,
        complete: preview.complete, coverage: [preview.coverage_start_s, preview.coverage_end_s],
        sample_count: preview.times_s.length, event_times: preview.trajectory_events.map(e => e.time_s),
        event_sides_complete: preview.trajectory_events.every(e => e.left.ship && e.right.ship),
        can_confirm: state.canConfirm, preview_stale: state.previewStale,
        fuel_mass_kg: preview.crafts.find(c => c.body_id === "ship").fuel_mass_kg,
        coverage_label: document.querySelector('[data-testid="maneuver-prediction-coverage"]').textContent } };
    });
    const worker = await page.workers()[0].evaluate(id => {
      const result = __h2worker.filter(r => r.request_id === id);
      __h2worker.length = 0; return result;
    }, raw.request.request_id);
    const server = await (await context.request.get(`${url}/bench/evidence/${encodeURIComponent(raw.request.request_id)}`)).json();
    assert.equal(raw.display.sample_count, 8192);
    assert.equal(server.points, 8192);
    assert.deepEqual(raw.display.node_ids, ["node-0", "node-1", "node-2"]);
    assert.deepEqual(raw.display.event_times, [600, 5000, 10000]);
    assert.deepEqual(raw.display.coverage, [0, 12000]);
    assert(raw.display.event_sides_complete && raw.display.can_confirm && !raw.display.preview_stale);
    assert.equal(raw.display.edit_revision, raw.request.edit_revision);
    assert.equal(raw.display.displayed_revision, raw.request.edit_revision);
    for (const box of [raw.first_bounds, raw.full_bounds]) {
      assert(box.width >= 16 && box.height >= 16, "Trajectory is too small to be visibly useful");
      assert(box.x < raw.viewport.width && box.y < raw.viewport.height && box.x + box.width > 0 && box.y + box.height > 0,
        "Trajectory is outside the viewport");
    }
    assert(raw.full_bounds.width >= 100 && raw.full_bounds.height >= 100, "Full orbit must be readable");
    assert.equal(server.sampling_kind, "ias15-accepted-trajectory-v1");
    assert.equal(worker.length, server.chunk_count + 1);
    assert.equal(raw.main.length, worker.length);
    const frames = raw.received.filter(r => r.kind);
    assert.equal(frames.length, worker.length);
    const sum = fn => worker.reduce((total, item) => total + fn(item), 0);
    const ingress = sum(item => item.parse_start - frames.find(f => f.sequence === item.sequence).at);
    const transfer = sum(item => raw.main.find(m => m.sequence === item.sequence).at - item.post_end);
    const metrics_ms = {
      first_geometry_ms: raw.first_geometry - raw.input, full_geometry_ms: raw.full_geometry - raw.input,
      first_frame_ms: raw.first_frame - raw.input, full_frame_ms: raw.full_frame - raw.input,
      input_to_send_ms: raw.sent - raw.input,
      send_to_first_ws_ms: frames[0].at - raw.sent, send_to_final_ws_ms: frames.at(-1).at - raw.sent,
      worker_ingress_wait_sum_ms: ingress, worker_decode_cpu_ms: sum(w => w.parse_cpu_ms),
      worker_dispatch_cpu_ms: sum(w => w.post_start - w.parse_end),
      worker_post_clone_cpu_ms: sum(w => w.post_end - w.post_start),
      worker_to_main_wait_sum_ms: transfer,
      assembly_store_cpu_ms: raw.main.reduce((a, m) => a + m.end - m.at, 0),
      vue_flush_wall_sum_ms: raw.main.reduce((a, m) => a + m.flush_end - m.end, 0),
      render_callbacks_cpu_ms: raw.render_cpu_ms,
      final_main_to_geometry_ms: raw.full_geometry - raw.main.at(-1).end,
      full_geometry_to_frame_ms: raw.full_frame - raw.full_geometry,
      server_handle_cpu_ms: server.handle_cpu_ms, server_poll_cpu_ms: server.poll_cpu_ms,
      server_broadcast_cpu_ms: server.broadcast_cpu_ms, server_complete_ms: server.final_broadcast_ms,
    };
    for (const [key, value] of Object.entries(metrics_ms)) assert(Number.isFinite(value) && value >= -.1, `${key}: ${value}`);
    const { request_id, stream_instance_id, ...request_normalized } = raw.request;
    const { path, ...display } = raw.display;
    display.path_sha256 = sha(path);
    display.path_characters = path.length;
    display.path_moves = (path.match(/M/g) || []).length;
    assert.equal(display.path_moves, 4, "Three impulses must split the drawn path");
    const row = { index, first_after_reference_setup: index === 0, metrics_ms, request_normalized,
      display, server, raw: { ...raw, display: undefined, worker } };
    result.rows.push(row);
    await appendFile(resolve(config.scratch, "samples.jsonl"), JSON.stringify(row) + "\n");
    if (index === 0 || index === config.repeats) await page.screenshot({ path: resolve(config.scratch, `display-${index}.png`) });
    assert.deepEqual(result.errors, []);
  }
  // Outside timing: an actual numeric edit must invalidate confirmation and
  // produce the same next revision, without executing any maneuver.
  await page.evaluate(() => { __h2.active = null; });
  const before = await page.evaluate(() => ({ edit: __h2.state().predictionFeedback.displayedRevision,
    ids: __h2.state().plan.segments.map(s => s.id) }));
  await page.evaluate(() => {
    __h2.editInvalidated = false;
    __h2.unsubscribeEdit = __h2.stores().get("maneuver-interaction").port.readonlyState.subscribe(state => {
      if (state.plan.segments.at(-1).delta_v_m_s === 6 && !state.canConfirm) __h2.editInvalidated = true;
    });
  });
  const input = page.getByLabel("T Δv m/s", { exact: true });
  await input.fill("6");
  await input.press("Enter");
  await page.waitForFunction(before => __h2.state().canConfirm && __h2.state().predictionFeedback.displayedRevision > before, before.edit, { timeout: 45000 });
  result.edit_guard = await page.evaluate(() => ({ ids: __h2.state().plan.segments.map(s => s.id),
    confirmation_invalidated: __h2.editInvalidated,
    revision: __h2.state().predictionFeedback.displayedRevision, plan_revision: __h2.state().plan.revision,
    delta_v: __h2.state().plan.segments.at(-1).delta_v_m_s, fuel: __h2.state().preview.crafts[0].fuel_mass_kg,
    commands: __h2.commands.filter(p => ["maneuver.commit", "maneuver.update"].includes(p.command)) }));
  assert.deepEqual(result.edit_guard.ids, before.ids);
  assert.equal(result.edit_guard.delta_v, 6);
  assert.equal(result.edit_guard.confirmation_invalidated, true);
  assert.deepEqual(result.edit_guard.commands, []);
} catch (error) {
  failure = error;
  result.failure = String(error.stack || error);
  if (page) {
    await page.screenshot({ path: resolve(config.scratch, "failure.png") }).catch(() => {});
    result.debug = await page.evaluate(() => ({ commands: __h2.commands, state: __h2.state(),
      active: __h2.active ? { ...__h2.active, finished: null, resolve: null } : null })).catch(error => String(error));
  }
} finally {
  if (browser) await browser.close();
  helper.stdin.end();
  const timer = setTimeout(() => helper.kill("SIGTERM"), 10000);
  result.cleanup = await helperClosed;
  clearTimeout(timer); lines.close();
  result.service_stderr = stderr;
  await writeFile(resolve(config.scratch, "result.json"), JSON.stringify(result, null, 2), { flag: "wx" });
}
if (failure) throw failure;
assert.equal(result.cleanup.code, 0, stderr);
console.log(JSON.stringify({ rows: result.rows.length, browser: result.browser.version, passed: true }));
