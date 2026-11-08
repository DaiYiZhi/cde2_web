/**
 * Bounded, offline A/B diagnostic for the stream Worker's future transform.
 * Run with managed Linux Node; the root Release gate remains authoritative.
 *
 * node tools/benchmarks/orbital_future_transform.mjs \
 *   --baseline-source '/external/A/streamStore.worker.ts' \
 *   --candidate-source '/external/B/streamStore.worker.ts' \
 *   --output-dir '/external/reports/future-transform-run-1'
 */
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { dirname, resolve, relative, isAbsolute } from 'node:path';
import { mkdir, readFile, writeFile, appendFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { cpus, release } from 'node:os';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const require = createRequire(resolve(root, 'src/frontend/package.json'));
const sha = value => createHash('sha256').update(value).digest('hex');
const options = {};
for (let i = 2; i < process.argv.length; i++) {
  const arg = process.argv[i];
  if (arg === '--help') {
    console.log('Managed Linux Node: orbital_future_transform.mjs --baseline-source PATH --candidate-source PATH --output-dir PATH');
    process.exit(0);
  }
  if (!['--baseline-source', '--candidate-source', '--output-dir'].includes(arg) || !process.argv[i + 1]) {
    throw Error(`Unknown or incomplete argument: ${arg}`);
  }
  if (options[arg]) throw Error(`Duplicate argument: ${arg}`);
  options[arg] = resolve(process.argv[++i]);
}
for (const key of ['--baseline-source', '--candidate-source', '--output-dir']) {
  if (!options[key]) throw Error(`Required argument: ${key}`);
}
if (process.platform !== 'linux') throw Error('Use managed Linux Node through the documented WSL runner.');

const output = options['--output-dir'];
const relativeOutput = relative(root, output);
if (!relativeOutput || (relativeOutput !== '..' && !relativeOutput.startsWith('../') && !isAbsolute(relativeOutput))) {
  throw Error('Evidence must be outside the source workspace.');
}
await mkdir(output, { recursive: true });
const sources = {
  A: await readFile(options['--baseline-source'], 'utf8'),
  B: await readFile(options['--candidate-source'], 'utf8'),
};
const cases = [];
for (const bodies of [32, 36]) for (const encoding of ['binary', 'json']) {
  cases.push({ id: `geocentric-${bodies}-${encoding}`, bodies, encoding, reference: 0,
    focus: 0, shared: true, autoFit: false, gate: bodies === 32 ? 'primary' : 'supporting' });
}
for (const encoding of ['binary', 'json']) {
  cases.push({ id: `inertial-32-${encoding}`, bodies: 32, encoding, reference: null,
    focus: 0, shared: true, autoFit: false, gate: 'inertial' });
}
for (const variant of ['nonshared', 'auto-fit', 'focus-offset']) {
  cases.push({ id: `${variant}-32-binary`, bodies: 32, encoding: 'binary', reference: 0,
    focus: variant === 'focus-offset' ? 31 : 0, shared: variant !== 'nonshared',
    autoFit: variant === 'auto-fit', gate: variant === 'nonshared' ? 'nonshared' : 'supporting' });
}
const registration = {
  schema: 'cde2.future-transform.registration.v1', registered_at: new Date().toISOString(),
  warmup_pairs: 8, measured_pairs: 40, samples_per_body: 4096, horizon_s: 30 * 86400,
  order: 'Each pair is serial; even pairs A then B, odd pairs B then A; no automatic retry.',
  metric: 'Worker synchronous request_viewer duration including postMessage; not OS thread CPU time.',
  primary_gate: 'For both 32-body shared-grid geocentric encodings, candidate median AND p95 <= 0.70 * baseline.',
  protection_gate: 'For both inertial encodings, candidate median AND p95 <= max(1.10 * baseline, baseline + 1 ms).',
  nonshared_gate: 'For the independent-grid binary case, candidate median AND p95 <= max(1.10 * baseline, baseline + 1 ms).',
  correctness_gate: 'Every emitted viewer frame matches in all fields and every typed-array byte; all frame buffer bytes counted.',
  boundary: 'Offline diagnostic; no integration, transport, GPU, physical accuracy or production acceptance claim.',
  cases, inputs: Object.fromEntries(['A', 'B'].map(label => [label, {
    source: options[label === 'A' ? '--baseline-source' : '--candidate-source'], sha256: sha(sources[label]),
  }])),
};
// Exclusive creation also prevents accidentally rerunning an interrupted registration.
await writeFile(resolve(output, 'registration.json'), JSON.stringify(registration, null, 2), { flag: 'wx' });
await writeFile(resolve(output, 'samples.jsonl'), '', { flag: 'wx' });
const reportPath = resolve(output, 'report.json');
try {
  await readFile(reportPath);
  throw Error('report.json already exists; refusing to overwrite evidence.');
} catch (error) {
  if (error.code !== 'ENOENT') throw error;
}

// Capture scheduling instead of creating recurring Worker activity. The product
// handler still runs normally, including forced viewer posts and buffer transfer.
const prelude = `
const __benchNativePost = self.postMessage.bind(self);
let __benchTimerId = 0, __benchRequestId = null;
const __benchTimers = new Set();
self.setTimeout = () => { const id = ++__benchTimerId; __benchTimers.add(id); return id; };
self.clearTimeout = id => { __benchTimers.delete(id); };
self.setInterval = () => { throw Error('Unexpected interval in bounded Worker diagnostic'); };
self.postMessage = (message, transfers) => {
  __benchNativePost({ type: '__bench_output', requestId: __benchRequestId, message }, transfers);
};
`;
const footer = `
const __benchHandler = self.onmessage;
self.onmessage = event => {
  const { requestId, payload } = event.data;
  __benchRequestId = requestId;
  const start = performance.now();
  let error = null;
  try { __benchHandler.call(self, { data: payload }); }
  catch (caught) { error = String(caught?.stack || caught); }
  const duration = performance.now() - start;
  __benchNativePost({ type: '__bench_done', requestId, duration,
    pendingTimers: __benchTimers.size, error });
  __benchRequestId = null;
};
__benchNativePost({ type: '__bench_ready' });
`;

let browser;
const rows = [];
const result = { schema: 'cde2.future-transform.report.v1', registration,
  environment: { node: process.version, platform: process.platform, arch: process.arch,
    os_release: release(), cpu: cpus()[0]?.model, logical_cpus: cpus().length }, cases: [], errors: [] };
try {
  const ts = require('typescript');
  const { chromium } = require('@playwright/test');
  result.environment.typescript = ts.version;
  const transpile = (source, fileName) => ts.transpileModule(source, {
    fileName, compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
  }).outputText;
  const bundles = {};
  for (const label of ['A', 'B']) {
    bundles[label] = transpile(prelude + sources[label] + footer, `${label}-streamStore.worker.ts`);
    await writeFile(resolve(output, `${label}-worker.js`), bundles[label], { flag: 'wx' });
  }
  result.worker_module_sha256 = Object.fromEntries(['A', 'B'].map(label => [label, sha(bundles[label])]));
  // Both snapshots use the same unchanged domain helpers. Keep their exact
  // source and transpiled bytes in the evidence instead of adding a bundler.
  const dependencies = {};
  result.dependency_sha256 = {};
  for (const name of ['viewCoordinates', 'trajectoryChunks']) {
    const source = await readFile(resolve(root, `src/frontend/src/domain/${name}.ts`), 'utf8');
    dependencies[`/domain/${name}`] = transpile(source, `${name}.ts`);
    result.dependency_sha256[name] = { source: sha(source), module: sha(dependencies[`/domain/${name}`]) };
    await writeFile(resolve(output, `${name}.ts`), source, { flag: 'wx' });
    await writeFile(resolve(output, `${name}.js`), dependencies[`/domain/${name}`], { flag: 'wx' });
  }
  if (process.env.CONDA_PREFIX) {
    process.env.LD_LIBRARY_PATH = `${process.env.CONDA_PREFIX}/lib${process.env.LD_LIBRARY_PATH ? ':' + process.env.LD_LIBRARY_PATH : ''}`;
    process.env.FONTCONFIG_PATH ||= `${process.env.CONDA_PREFIX}/etc/fonts`;
  }
  browser = await chromium.launch({ headless: true });
  result.environment.browser = { version: browser.version(), headless: true,
    executable_sha256: sha(await readFile(chromium.executablePath())) };
  const context = await browser.newContext();
  await context.route('**/*', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/') return route.fulfill({ contentType: 'text/html', body: '<!doctype html><title>Offline Worker diagnostic</title>' });
    const label = path === '/A.js' ? 'A' : path === '/B.js' ? 'B' : null;
    if (label) return route.fulfill({ contentType: 'text/javascript', body: bundles[label] });
    if (Object.hasOwn(dependencies, path)) return route.fulfill({ contentType: 'text/javascript', body: dependencies[path] });
    return route.abort();
  });
  const page = await context.newPage();
  page.on('pageerror', error => result.errors.push(String(error)));
  await page.exposeFunction('__recordBenchPair', async row => {
    rows.push(row);
    await appendFile(resolve(output, 'samples.jsonl'), JSON.stringify(row) + '\n');
  });
  await page.goto('https://orbital-bench.invalid/');
  result.environment.browser.user_agent = await page.evaluate(() => navigator.userAgent);
  for (const spec of cases) {
    console.log(`Running ${spec.id}: fixed 8 warmup + 40 measured AB/BA pairs`);
    await page.evaluate(async ({ spec, registration }) => {
      const encoder = new TextEncoder();
      const digest = async bytes => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)),
        byte => byte.toString(16).padStart(2, '0')).join('');
      async function hashFrame(frame) {
        let bytes = 0, buffers = 0;
        const seen = new Set();
        async function encode(value) {
          if (ArrayBuffer.isView(value) || value instanceof ArrayBuffer) {
            const buffer = value instanceof ArrayBuffer ? value : value.buffer;
            const view = value instanceof ArrayBuffer ? new Uint8Array(value)
              : new Uint8Array(value.buffer, value.byteOffset, value.byteLength);
            if (!seen.has(buffer)) { seen.add(buffer); bytes += buffer.byteLength; buffers++; }
            return ['binary', value.constructor.name, view.byteLength, await digest(view)];
          }
          if (Array.isArray(value)) return ['array', await Promise.all(value.map(encode))];
          if (value && typeof value === 'object') {
            return ['object', await Promise.all(Object.keys(value).sort().map(async key => [key, await encode(value[key])]))];
          }
          if (typeof value === 'number') return ['number', Object.is(value, -0) ? '-0' : String(value)];
          return [typeof value, value == null ? String(value) : value];
        }
        return { sha256: await digest(encoder.encode(JSON.stringify(await encode(frame)))), bytes, buffers };
      }
      async function client(label) {
        const worker = new Worker(`/${label}.js`, { type: 'module' });
        let nextId = 0;
        const pending = new Map();
        let readyResolve, readyReject;
        const ready = new Promise((resolve, reject) => { readyResolve = resolve; readyReject = reject; });
        const readyTimer = setTimeout(() => readyReject(Error(`${label}: Worker startup timeout`)), 30000);
        worker.onerror = event => {
          const error = Error(`${label}: ${event.message}`);
          readyReject(error);
          for (const item of pending.values()) item.reject(error);
        };
        worker.onmessage = ({ data }) => {
          if (data.type === '__bench_ready') { clearTimeout(readyTimer); readyResolve(); return; }
          const item = pending.get(data.requestId);
          if (!item) return;
          if (data.type === '__bench_output') {
            if (data.message.type === 'viewer_frame') item.frames.push(data.message.frame);
            if (data.message.type === 'parse_error') item.errors.push(data.message.error);
          } else if (data.type === '__bench_done') {
            clearTimeout(item.timer); pending.delete(data.requestId);
            if (data.error || item.errors.length) item.reject(Error(data.error || item.errors.join('; ')));
            else item.resolve({ ...data, frames: item.frames });
          }
        };
        try { await ready; } catch (error) { clearTimeout(readyTimer); worker.terminate(); throw error; }
        return {
          async send(payload, transfers = []) {
            const requestId = ++nextId;
            const output = await new Promise((resolve, reject) => {
              const timer = setTimeout(() => {
                pending.delete(requestId); reject(Error(`${label}: request ${requestId} timeout`));
              }, 30000);
              pending.set(requestId, { resolve, reject, timer, frames: [], errors: [] });
              worker.postMessage({ requestId, payload }, transfers);
            });
            // Hashing occurs only after the measured Worker handler has returned.
            const frames = await Promise.all(output.frames.map(hashFrame));
            return { duration_ms: output.duration, pending_timers: output.pendingTimers, frames };
          },
          close() {
            clearTimeout(readyTimer);
            for (const item of pending.values()) clearTimeout(item.timer);
            pending.clear(); worker.terminate();
          },
        };
      }
      const horizon = registration.horizon_s, count = registration.samples_per_body;
      function position(body, t) {
        const radius = 1.5e8 + body * 1.7e6;
        const phase = 2 * Math.PI * t / (horizon * (0.8 + body * 0.031)) + body * 0.19;
        return [radius * Math.cos(phase), radius * Math.sin(phase), radius * 0.13 * Math.sin(phase * 0.7 + body)];
      }
      const bodies = Array.from({ length: spec.bodies }, (_, idx) => ({ idx,
        id: idx === 0 ? 'earth' : `body_${idx}`, m: idx === 0 ? 1 : 0, r: 10, group: idx === 0 ? 'planet' : 'probe' }));
      const trails = bodies.map(body => ({ idx: body.idx, id: body.id,
        points: Array.from({ length: count }, (_, i) => {
          const t = i * horizon / (count - 1) + (spec.shared || body.idx === 0 ? 0 : body.idx * 0.37);
          return [t, ...position(body.idx, t)];
        }) }));
      const packet = { type: 'future_trails', t0: 0, horizon, dt: horizon / (count - 1), trails };
      let binary;
      if (spec.encoding === 'binary') {
        const header = encoder.encode(JSON.stringify({ ...packet, trails: trails.map((trail, i) => ({
          idx: trail.idx, id: trail.id, offset: i * count, count,
        })) }));
        const offset = Math.ceil((16 + header.length) / 8) * 8;
        binary = new ArrayBuffer(offset + spec.bodies * count * 4 * 8);
        const bytes = new Uint8Array(binary);
        bytes.set(encoder.encode('CDE2FT1\0')); bytes.set(header, 16);
        const prefix = new DataView(binary); prefix.setUint32(8, header.length, true); prefix.setUint32(12, offset, true);
        const points = new Float64Array(binary, offset);
        for (let body = 0; body < trails.length; body++) {
          for (let point = 0; point < count; point++) points.set(trails[body].points[point], (body * count + point) * 4);
        }
      }
      const json = spec.encoding === 'json' ? JSON.stringify(packet) : null;
      const clients = {};
      async function pair(stage, round, payloadFor) {
        const order = round % 2 === 0 ? ['A', 'B'] : ['B', 'A'];
        const values = {};
        for (const label of order) {
          const { payload, transfers = [] } = payloadFor(label);
          values[label] = await clients[label].send(payload, transfers);
        }
        const equal = JSON.stringify(values.A.frames) === JSON.stringify(values.B.frames);
        const row = { case: spec.id, stage, round, order: order.join(''), equal, A: values.A, B: values.B };
        await window.__recordBenchPair(row);
        if (!equal) throw Error(`${spec.id}/${stage}/${round}: viewer frame byte or field mismatch`);
        if (['warmup', 'measure'].includes(stage) &&
            [values.A, values.B].some(value => value.frames.length !== 1 || value.frames[0].bytes === 0)) {
          throw Error(`${spec.id}/${stage}/${round}: expected one nonempty viewer frame per request`);
        }
        if (Math.max(values.A.pending_timers, values.B.pending_timers) > 2) throw Error('Unexpected captured timer accumulation');
      }
      try {
        clients.A = await client('A'); clients.B = await client('B');
        await pair('configure', 0, () => ({ payload: { type: 'configure', config: {
          defaultTrajectory: { futureHorizon: horizon, futureSamples: count },
          referenceBodyIdx: spec.reference, focusBodyIdx: spec.focus,
          viewExtentOverride: spec.autoFit ? null : 2e8,
        } } }));
        await pair('init', 0, () => ({ payload: { type: 'ingest', text: JSON.stringify({ type: 'init', bodies }) } }));
        // init may normalize focus/reference against the new catalog; configure after it too.
        await pair('catalog-configure', 0, () => ({ payload: { type: 'configure', config: {
          referenceBodyIdx: spec.reference, focusBodyIdx: spec.focus,
        } } }));
        await pair('future', 0, () => {
          if (json != null) return { payload: { type: 'ingest', text: json } };
          const buffer = binary.slice(0);
          return { payload: { type: 'ingest_binary', buffer }, transfers: [buffer] };
        });
        for (let round = 0; round < registration.warmup_pairs + registration.measured_pairs; round++) {
          const t = 10 + round * 0.125;
          const state = JSON.stringify({ type: 'state', t, authoritative_time_s: t,
            bodies: bodies.map(body => { const [x, y, z] = position(body.idx, t); return { ...body, x, y, z }; }) });
          await pair('state', round, () => ({ payload: { type: 'ingest', text: state } }));
          await pair(round < registration.warmup_pairs ? 'warmup' : 'measure', round,
            () => ({ payload: { type: 'request_viewer' } }));
        }
      } finally {
        clients.A?.close(); clients.B?.close();
      }
    }, { spec, registration });
  }
} catch (error) {
  result.failure = String(error.stack || error);
} finally {
  if (browser) await browser.close();
  const percentile = (values, fraction) => {
    const ordered = [...values].sort((a, b) => a - b);
    return ordered[Math.max(0, Math.ceil(ordered.length * fraction) - 1)] ?? null;
  };
  for (const spec of cases) {
    const all = rows.filter(row => row.case === spec.id);
    const measured = all.filter(row => row.stage === 'measure');
    const statistics = Object.fromEntries(['A', 'B'].map(label => {
      const values = measured.map(row => row[label].duration_ms);
      return [label, { samples: values.length, median_ms: percentile(values, 0.5), p95_ms: percentile(values, 0.95),
        all_frames: all.reduce((sum, row) => sum + row[label].frames.length, 0),
        all_frame_buffer_bytes: all.reduce((sum, row) => sum + row[label].frames.reduce((n, frame) => n + frame.bytes, 0), 0) }];
    }));
    const complete = measured.length === registration.measured_pairs;
    const limits = Object.fromEntries(['median_ms', 'p95_ms'].map(metric => [metric,
      spec.gate === 'primary' ? statistics.A[metric] * 0.7 : ['inertial', 'nonshared'].includes(spec.gate)
        ? Math.max(statistics.A[metric] * 1.1, statistics.A[metric] + 1) : null]));
    const performancePass = spec.gate === 'supporting' ? null
      : complete && Object.entries(limits).every(([metric, limit]) => statistics.B[metric] <= limit);
    result.cases.push({ ...spec, complete, equality_pass: all.length > 0 && all.every(row => row.equal),
      statistics, limits, performance_pass: performancePass });
  }
  result.pass = !result.failure && !result.errors.length && result.cases.every(row =>
    row.complete && row.equality_pass && row.performance_pass !== false);
  result.completed_at = new Date().toISOString();
  await writeFile(reportPath, JSON.stringify(result, null, 2), { flag: 'wx' });
}
console.log(JSON.stringify({ pass: result.pass, report: reportPath, failure: result.failure || null }, null, 2));
if (!result.pass) process.exitCode = 1;
