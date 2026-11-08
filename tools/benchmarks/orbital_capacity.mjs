// Two-request production TCP diagnostic. No input cadence or numerical changes.
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { writeFile } from 'node:fs/promises';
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
const helper = spawn(config.python, [resolve(root, 'tools/benchmarks/orbital_capacity.py'), '--serve'], {
  cwd: root, env: {...process.env, PYTHONPATH: ''}, stdio: ['pipe', 'pipe', 'pipe'],
});
let stderr = '', browser, failure;
helper.stderr.on('data', data => stderr += data);
const closed = new Promise(resolve => helper.once('close', (code, signal) => resolve({code, signal})));
const lines = createInterface({input: helper.stdout});
const ready = new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(Error(`Readiness timeout: ${stderr}`)), 60000);
  helper.once('exit', code => {clearTimeout(timer); reject(Error(`Service exited ${code}: ${stderr}`));});
  lines.on('line', line => { if (line.startsWith('{"url":')) {clearTimeout(timer); resolve(JSON.parse(line).url);} });
});
helper.stdin.write(JSON.stringify(config)+'\n');
const result = {schema: 'cde2.capacity-diagnostic.browser.v1', samples: [], errors: []};
try {
  const url = await ready;
  browser = await chromium.launch({headless: true});
  const context = await browser.newContext({viewport: {width: 1600, height: 1100}, deviceScaleFactor: 1});
  await context.addInitScript(installProbe, {retention: 'bounded', diagnostic: false});
  const page = await context.newPage();
  page.on('pageerror', error => result.errors.push(String(error)));
  await page.goto(`${url}/static/`);
  await page.waitForFunction(() => {try {return __rail.state().online && __rail.stores().get('stream').catalog.length === 29;} catch {return false;}}, null, {timeout: 30000});
  const fixture = await (await context.request.get(`${url}/bench/fixture`)).json();
  await page.evaluate(async fixture => {
    const workspace = __rail.stores().get('workspace');
    workspace.focusBodyIdx = fixture.ship_index; workspace.referenceBodyIdx = fixture.earth_index;
    await __rail.port().execute({op: 'import', plan: fixture.plan});
    await __rail.port().execute({op: 'select', id: 'node-0'});
    const now = __rail.stores().get('stream').tableFrame.simTime;
    await __rail.port().execute({op: 'settings', patch: {reference: 'earth', samples: 256,
      horizon: 3600, mode: 'scheduled', effective: now+65}});
  }, fixture);
  await page.getByRole('button', {name: '机动编辑', exact: true}).click();
  await page.waitForFunction(() => __rail.state().referenceFresh && !__rail.state().busy && __rail.state().planningReady, null, {timeout: 45000});
  await page.evaluate(meters => {
    const stores = __rail.stores(), workspace = stores.get('workspace'), frame = stores.get('stream').viewerFrame;
    workspace.setCameraState({...workspace.cameraState, zoom: 1.15*frame.fitExtent/(7000000/meters)});
  }, fixture.meters_per_unit);
  await page.waitForFunction(() => {
    const box = document.querySelector('[data-testid="maneuver-reference-track"]')?.getBBox();
    return box?.width >= 100 && box.height >= 100;
  });
  result.start = await (await context.request.post(`${url}/bench/start`)).json();
  for (const samples of [256, 8192]) {
    const input = await page.evaluate(async samples => {
      const at = performance.now();
      if (samples !== 256) await __rail.port().execute({op: 'settings', patch: {samples}});
      await __rail.port().execute({op: 'preview'});
      return {at, revision: __rail.state().predictionFeedback.desiredRevision};
    }, samples);
    const row = {samples, input};
    try {
      await page.waitForFunction(({at, revision}) => Object.values(__rail.rows).some(r => r.sent >= at-1 && r.full_frame && r.request.edit_revision === revision), input, {timeout: 30000});
      row.endpoint = await page.evaluate(input => {
        const r = Object.values(__rail.rows).filter(r => r.sent >= input.at-1 && r.full_frame && r.request.edit_revision === input.revision).at(-1);
        const {path_sha_input, ...rest} = r; return {...rest, path_chars: path_sha_input?.length};
      }, input);
    } catch (error) {row.failure = String(error);}
    result.samples.push(row);
    await page.waitForTimeout(1500);
  }
  result.observer = await page.evaluate(() => __rail.export());
  result.end = await (await context.request.get(`${url}/bench/status`)).json();
} catch (error) {failure = error; result.failure = String(error);}
finally {
  if (browser) await browser.close();
  helper.stdin.end(); result.helper_exit = await closed;
  await writeFile(resolve(config.scratch, 'helper.stderr.log'), stderr);
  await writeFile(resolve(config.scratch, 'result.json'), JSON.stringify(result, null, 2));
}
if (failure || result.helper_exit.code !== 0) throw failure || Error(stderr);
