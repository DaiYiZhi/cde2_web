// Fixed mixed sentinel using the existing bounded production-browser observer.
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { appendFile, readFile, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { installProbe } from './orbital_browser_observer.mjs';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const require = createRequire(resolve(root, 'src/frontend/package.json'));
const { chromium } = require('@playwright/test');
const config = JSON.parse(await new Promise(resolve => {
  let input = ''; process.stdin.on('data', data => input += data); process.stdin.on('end', () => resolve(input));
}));
if (process.env.CONDA_PREFIX) {
  process.env.LD_LIBRARY_PATH = `${process.env.CONDA_PREFIX}/lib${process.env.LD_LIBRARY_PATH ? ':'+process.env.LD_LIBRARY_PATH : ''}`;
  process.env.FONTCONFIG_PATH ||= `${process.env.CONDA_PREFIX}/etc/fonts`;
}
const sha = value => createHash('sha256').update(value).digest('hex');
const save = (name, value) => writeFile(resolve(config.scratch, name), JSON.stringify(value, null, 2));
const append = (name, value) => appendFile(resolve(config.scratch, name), JSON.stringify(value)+'\n');
const helper = spawn(config.python, [config.helper || resolve(root, 'tools/benchmarks/orbital_running_sentinel.py'), '--serve'], {
  cwd: root, env: { ...process.env, PYTHONPATH: '' }, stdio: ['pipe', 'pipe', 'pipe'],
});
let stderr = '';
helper.stderr.on('data', data => { stderr += data; });
const closed = new Promise(resolve => helper.once('close', (code, signal) => resolve({ code, signal })));
const lines = createInterface({ input: helper.stdout });
const ready = new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(Error(`Service timeout: ${stderr}`)), 60000);
  helper.once('exit', code => { clearTimeout(timer); reject(Error(`Service exited ${code}: ${stderr}`)); });
  lines.on('line', line => {
    if (line.startsWith('{"url":')) { clearTimeout(timer); resolve(JSON.parse(line).url); }
  });
});
helper.stdin.write(JSON.stringify(config)+'\n');
const result = { schema: 'cde2.running-sentinel.browser.v1', samples: [], errors: [], phases: [], resources: [] };
let browser, page, failure;
try {
  const url = await ready;
  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1100 }, deviceScaleFactor: 1 });
  result.browser = { version: browser.version(), executable_sha256: sha(await readFile(chromium.executablePath())),
    headless: true, viewport: { width: 1600, height: 1100 } };
  await context.addInitScript(installProbe, { retention: 'bounded', diagnostic: false });
  await context.addInitScript(() => {
    globalThis.__sentinel = { telemetry: [] };
    const NativeWorker = Worker;
    globalThis.Worker = class extends NativeWorker {
      set onmessage(callback) {
        super.onmessage = event => {
          callback.call(this, event);
          if (event.data?.type === 'viewer_frame') {
            const frame = event.data.frame;
            __sentinel.telemetry.push({ at: performance.now(), sim_time: frame.simTime,
              authoritative_time: frame.authoritativeTime, version: frame.version });
          }
        };
      }
    };
  });
  page = await context.newPage();
  page.on('pageerror', error => result.errors.push(String(error)));
  await page.goto(`${url}/static/`);
  await page.waitForFunction(() => { try {
    return __rail.state().online && __rail.stores().get('stream').catalog.length === 29;
  } catch { return false; } }, null, { timeout: 30000 });
  const fixture = await (await context.request.get(`${url}/bench/fixture`)).json();
  await page.evaluate(async ({ fixture, preflight }) => {
    const workspace = __rail.stores().get('workspace');
    workspace.focusBodyIdx = fixture.ship_index;
    workspace.referenceBodyIdx = fixture.earth_index;
    await __rail.port().execute({ op: 'import', plan: fixture.plan });
    await __rail.port().execute({ op: 'select', id: 'node-0' });
    const now = __rail.stores().get('stream').tableFrame.simTime;
    await __rail.port().execute({ op: 'settings', patch: { reference: 'earth', samples: 256,
      horizon: 3600, mode: 'scheduled', effective: now+(preflight ? 65 : 240) } });
  }, { fixture, preflight: config.preflight });
  await page.getByRole('button', { name: '机动编辑', exact: true }).click();
  await page.waitForFunction(() => __rail.state().referenceFresh && !__rail.state().busy && __rail.state().planningReady,
    null, { timeout: 45000 });
  await page.evaluate(meters => {
    const stores = __rail.stores(), workspace = stores.get('workspace'), frame = stores.get('stream').viewerFrame;
    workspace.setCameraState({ ...workspace.cameraState, zoom: 1.15*frame.fitExtent/(7000000/meters) });
  }, fixture.meters_per_unit);
  await page.waitForFunction(() => {
    const box = document.querySelector('[data-testid="maneuver-reference-track"]')?.getBBox();
    return box?.width >= 100 && box.height >= 100;
  });
  const cdp = await context.newCDPSession(page);
  await cdp.send('Performance.enable');
  async function resource(phase) {
    const metrics = await cdp.send('Performance.getMetrics');
    const nodes = await cdp.send('Memory.getDOMCounters');
    const row = { phase, at: await page.evaluate(() => performance.now()),
      heap_bytes: metrics.metrics.find(m => m.name === 'JSHeapUsedSize')?.value, ...nodes };
    result.resources.push(row); await append('browser-resources.jsonl', row);
  }
  async function drain() {
    const batch = await page.evaluate(() => ({ observer: __rail.export(), telemetry: __sentinel.telemetry.slice() }));
    await append('observer.jsonl', batch.observer);
    await append('telemetry.jsonl', batch.telemetry);
    result.observer_retained = await page.evaluate(batch => {
      __sentinel.telemetry.splice(0, batch.telemetry);
      return __rail.ack(batch);
    }, { ids: batch.observer.rows.map(r => r.request.request_id), commands: batch.observer.commands.length,
      edits: batch.observer.edits.length, frames: batch.observer.frames.length, telemetry: batch.telemetry.length });
  }
  async function capture(kind, input, timeout = 15000) {
    const sample = { kind, input };
    try {
      await page.waitForFunction(after => Object.values(__rail.rows).some(row => row.sent >= after-1 && row.full_frame
        && row.request.edit_revision === __rail.state().predictionFeedback.desiredRevision
        && row.request.purpose === 'confirm'), input.at, { timeout });
      const endpoint = await page.evaluate(after => {
        const row = Object.values(__rail.rows).filter(row => row.sent >= after-1 && row.full_frame
          && row.request.edit_revision === __rail.state().predictionFeedback.desiredRevision
          && row.request.purpose === 'confirm').at(-1);
        const { path_sha_input, ...raw } = row;
        const first = Object.values(__rail.rows).filter(r => r.request.command === 'maneuver.preview'
          && r.request.edit_revision === row.request.edit_revision && r.first_frame >= after)
          .sort((a, b) => a.first_frame-b.first_frame)[0];
        return { row: { ...raw, path_chars: path_sha_input?.length, final_is_latest:
          row.display.revision === __rail.state().predictionFeedback.desiredRevision },
          latest: first ? { request_id: first.request.request_id, revision: first.request.edit_revision,
            purpose: first.request.purpose, first_frame: first.first_frame } : null };
      }, input.at);
      sample.row = endpoint.row;
      sample.latest = endpoint.latest;
      sample.latest_ms = endpoint.latest ? endpoint.latest.first_frame-input.at : null;
      sample.settle_ms = sample.row.full_frame-(input.stopped_at ?? input.at);
    } catch (error) {
      sample.failure = String(error);
      sample.state = await page.evaluate(() => {
        const s = __rail.state(); return { feedback: s.predictionFeedback, error: s.error, busy: s.busy, canConfirm: s.canConfirm };
      });
    }
    result.samples.push(sample); await append('samples.jsonl', sample);
    await drain();
    const health = await (await context.request.get(`${url}/bench/status`)).json();
    if (health.streamer_exit != null) throw Error(`Authority exited during ${kind}: ${health.streamer_exit}`);
    return sample;
  }
  const initial = await page.evaluate(async () => { const at = performance.now(); await __rail.port().execute({ op: 'preview' }); return { at }; });
  const initialSample = await capture('setup', initial, 45000);
  if (!initialSample.row) throw Error('Setup could not produce a complete latest prediction');
  await resource('before_running');
  const startResponse = await context.request.post(`${url}/bench/start`);
  if (!startResponse.ok()) throw Error(await startResponse.text());
  result.start = await startResponse.json();
  result.browser_start_at = await page.evaluate(() => performance.now());
  result.time_origin = await page.evaluate(() => performance.timeOrigin);
  result.clock_samples = [];
  for (let i = 0; i < 5; i++) {
    const before = await page.evaluate(() => performance.now());
    const server = await (await context.request.get(`${url}/bench/status`)).json();
    const after = await page.evaluate(() => performance.now());
    result.clock_samples.push({ before, after, server_monotonic: server.now });
  }
  const startWall = performance.now();
  const waitUntil = async seconds => {
    while (performance.now()-startWall < seconds*1000) {
      await page.waitForTimeout(Math.min(1000, seconds*1000-(performance.now()-startWall)));
      await drain();
    }
  };
  let value = 5;
  async function gesture(duration, kind) {
    const phase = { kind, planned_ms: duration, wall_s: (performance.now()-startWall)/1000 };
    const input = await page.evaluate(async ({ duration, value }) => {
      const began = performance.now();
      await __rail.port().execute({ op: 'begin' });
      let last = began, inputs = 0;
      for (let at = 0; at < duration; at += 1000/30) {
        await new Promise(resolve => setTimeout(resolve, Math.max(0, began+at-performance.now())));
        last = await __rail.delta(value+inputs++/100);
      }
      await new Promise(resolve => setTimeout(resolve, Math.max(0, began+duration-performance.now())));
      const stopped = performance.now();
      await __rail.port().execute({ op: 'end' });
      return { at: last, began, stopped_at: stopped, inputs, desired_revision: __rail.state().predictionFeedback.desiredRevision };
    }, { duration, value: value++ });
    result.phases.push({ ...phase, input });
    await append('phases.jsonl', { ...phase, input });
    return capture(kind, input);
  }
  const times = config.preflight ? { short: 1, long: 4, pressure: 8, large: 12, final: 50, confirm: 60, status: 75 }
    : { short: 10, long: 30, small: 55, pressure: 85, large: 115, final: 155, extra: 190, confirm: 220, status: 280 };
  await waitUntil(times.short); await gesture(250, 'ordinary_250');
  await waitUntil(times.long); await gesture(1000, 'ordinary_1000');
  if (!config.preflight) {
    await waitUntil(times.small);
    for (let i = 0; i < 3; i++) { await gesture(250, 'short_250_'+i); await page.waitForTimeout(1000); }
  }
  await waitUntil(times.pressure);
  const pressure = await page.evaluate(async value => {
    let at;
    for (let i = 0; i < 8; i++) {
      await __rail.port().execute({ op: 'begin' });
      at = await __rail.delta(value+i/100);
      await __rail.port().execute({ op: 'end' });
      await new Promise(resolve => setTimeout(resolve, 33));
    }
    return { at, stopped_at: performance.now() };
  }, value++);
  await capture('pressure_33ms', pressure);
  await waitUntil(times.large);
  const large = await page.evaluate(async () => {
    const at = performance.now();
    await __rail.port().execute({ op: 'settings', patch: { samples: 8192 } });
    await __rail.port().execute({ op: 'preview' });
    return { at };
  });
  await capture('large_8192', large, 30000);
  await resource('after_large');
  await waitUntil(times.final);
  await page.evaluate(() => __rail.port().execute({ op: 'settings', patch: { samples: 256 } }));
  await gesture(1000, 'final_1000');
  if (times.extra) { await waitUntil(times.extra); await gesture(250, 'final_250'); }
  await waitUntil(times.confirm);
  result.confirm = await page.evaluate(async () => {
    const state = __rail.state(), at = performance.now();
    if (!state.canConfirm) return { at, sent: false, error: state.error, feedback: state.predictionFeedback };
    await __rail.port().execute({ op: 'confirm' });
    return { at, sent: true };
  });
  await save('confirmation.json', result.confirm);
  await waitUntil(times.status);
  result.execution = await (await context.request.get(`${url}/bench/status`)).json();
  await waitUntil(config.duration_s);
  result.end = await (await context.request.get(`${url}/bench/status`)).json();
  result.browser_end_at = await page.evaluate(() => performance.now());
  result.actual_wall_s = (performance.now()-startWall)/1000;
  await resource('final_raw');
  await drain();
  await page.screenshot({ path: resolve(config.scratch, 'final.png') });
  result.connections = await page.evaluate(() => __rail.connections);
  if (config.preflight && (!result.confirm.sent || result.samples.some(s => s.failure && s.kind !== 'large_8192')
      || !result.execution.state?.crafts?.some(c => c.body_id === 'ship' && c.status === 'completed' && c.fuel_mass_kg < 100))) {
    throw Error('Preflight coverage incomplete; inspect samples and execution state');
  }
} catch (error) {
  failure = error; result.failure = String(error);
  if (page) await page.screenshot({ path: resolve(config.scratch, 'failure.png') }).catch(() => {});
} finally {
  if (browser) await browser.close();
  helper.stdin.end();
  result.helper_exit = await closed;
  await writeFile(resolve(config.scratch, 'helper.stderr.log'), stderr);
  await save('result.json', result);
}
if (failure || result.helper_exit.code !== 0) throw failure || Error(`Helper cleanup failed: ${stderr}`);
