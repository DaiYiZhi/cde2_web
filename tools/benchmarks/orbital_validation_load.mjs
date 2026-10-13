// Pinned Playwright, production assets, fixed arrival clock. Run via managed WSL.
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { appendFile, writeFile } from 'node:fs/promises';
import { presentationState, validateCoverage } from './orbital_validation_browser_contract.mjs';
const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const require = createRequire(resolve(root, 'src/frontend/package.json'));
const { chromium } = require('@playwright/test');
const config = JSON.parse(await new Promise(done => {
  let data = ''; process.stdin.on('data', chunk => data += chunk); process.stdin.on('end', () => done(data));
}));
const { spec, scratch } = config;
if (process.env.CONDA_PREFIX) {
  process.env.LD_LIBRARY_PATH = `${process.env.CONDA_PREFIX}/lib${process.env.LD_LIBRARY_PATH ? ':' + process.env.LD_LIBRARY_PATH : ''}`;
  process.env.FONTCONFIG_PATH ||= `${process.env.CONDA_PREFIX}/etc/fonts`;
}
let browser, helper, page, closed, helperError = '';
let evidenceWrites = Promise.resolve();
process.on('SIGTERM', () => {
  void browser?.close();
  helper?.stdin.end();
  const timer = setTimeout(() => process.exit(143), 7000);
  timer.unref();
});
const rawPath = resolve(scratch, 'browser-events.jsonl');
const started = performance.now();
const result = { id: spec.id, category: spec.kind === 'live_runtime' ? 'live' : 'browser',
  execution_status: 'failed', checks: { correctness: { status: 'failed', errors: [] }, accuracy: { status: 'not_evaluated' } },
  metrics: {}, actual: { jolt: false, installation: spec.installation },
  artifacts: [{kind:'requests',path:rawPath},{kind:'resources',path:resolve(scratch,'backend-progress.jsonl')}] };

function probe() {
  const now = () => performance.now();
  const originalRAF = requestAnimationFrame.bind(window), originalMeasure = performance.measure.bind(performance);
  const state = globalThis.__orbitalLoad = { edits: 0, sends: 0, latest: null, firstValid: null, fullDisplay: null,
    regressions: [], errors: [], renderedRevision: -1, latestReceived: null, completion: null };
  state.stores = () => document.querySelector('#app').__vue_app__.config.globalProperties.$pinia._s;
  state.snapshot = () => state.stores().get('maneuver-interaction').port.readonlyState.snapshot();
  state.emit = event => void globalThis.orbitalEvidence({ ...event, clock: 'browser_performance_ms' });
  const NativeWorker = Worker;
  globalThis.Worker = class extends NativeWorker {
    set onmessage(callback) {
      super.onmessage = event => {
        const packet = event.data?.event;
        if (packet?.command === 'maneuver.preview' && packet.preview) {
          state.latestReceived = { revision: packet.edit_revision, request: packet.request_id, kind: packet.trajectory?.kind, at: now() };
          state.emit({ event:'response', ...state.latestReceived, progress:!!packet.progress });
        }
        callback.call(this, event);
      };
    }
  };
  const NativeSocket = WebSocket;
  globalThis.WebSocket = class extends NativeSocket {
    send(data) {
      const packet = JSON.parse(data);
      if (packet.command === 'maneuver.preview') {
        state.sends++;
        if (packet.purpose === 'confirm') state.lastConfirm = {
          request_id:packet.request_id,body_id:packet.body_id,purpose:packet.purpose,edit_revision:packet.edit_revision,
          samples:packet.samples,horizon_s:packet.horizon_s,effective_time_s:packet.effective_time_s,
          reference_body_id:packet.reference_body_id,
        };
        state.emit({event:'send',at:now(),request_id:packet.request_id,edit_revision:packet.edit_revision,purpose:packet.purpose});
      }
      return super.send(data);
    }
  };
  performance.measure = (name, ...args) => {
    const value = originalMeasure(name, ...args);
    if (name !== 'cde2.maneuver.prediction-input-to-render' || !state.latest) return value;
    const snapshot = state.snapshot(), preview = snapshot.displayPreview;
    if (!preview) return value;
    const path = document.querySelector('[data-testid="maneuver-candidate-track"]');
    const observation = globalThis.__orbitalPresentation(snapshot, state.latest, path?.getAttribute('d')?.includes('L'), state.renderedRevision);
    const { revision } = observation;
    if (observation.regressed) state.regressions.push({previous:state.renderedRevision,revision,at:now()});
    state.renderedRevision = Math.max(state.renderedRevision, revision);
    if (!observation.current) return value;
    const full = observation.full;
    const geometry = now();
    originalRAF(() => {
      const current = state.snapshot();
      const afterFrame = globalThis.__orbitalPresentation(current, state.latest, path.isConnected);
      if (!afterFrame.current || current.displayPreview.edit_revision !== revision) return;
      const visible = path.getBBox();
      if (visible.width < 1 && visible.height < 1) return;
      const at = now();
      state.firstValid ??= at;
      if (full && afterFrame.full) state.fullDisplay ??= at;
      state.emit({event:'geometry_next_raf',at,geometry_at:geometry,edit_revision:revision,full:full && afterFrame.full,
        planned_latency_ms:at-state.latest.planned,actual_latency_ms:at-state.latest.actual,
        bounds:{width:visible.width,height:visible.height}});
    });
    return value;
  };
  state.run = ({rate, duration, lag}) => new Promise(resolve => {
    const start = now(), count = Math.ceil(rate * duration); let index = 0, lastApplication = Promise.resolve();
    const port = state.stores().get('maneuver-interaction').port;
    const tick = () => {
      const time = now();
      // Do not wait for a preview, ACK, frame or promise before the next edit.
      while (index < count && start + index * 1000 / rate <= time) {
        const sequence = index++, planned = start + sequence * 1000 / rate, actual = now();
        try {
          state.edits++;
          state.emit({event:'edit',index:sequence,planned_time_ms:planned,actual_time_ms:actual,
                      dispatch_lag_ms:actual-planned});
          lastApplication = port.execute({op:'segment',id:'node-0',patch:{delta_v_m_s:1+(sequence%101)*.01}})
            .then(() => {
              state.latest = {planned, actual, revision:state.snapshot().predictionFeedback?.desiredRevision};
              state.firstValid = state.fullDisplay = null;
              state.emit({event:'edit_applied',index:sequence,at:now(),edit_revision:state.latest.revision});
            }).catch(error => state.errors.push(String(error)));
        } catch (error) {state.errors.push(String(error));}
      }
      if (lag && index && index % Math.max(1, Math.round(rate)) === 0) {
        const until = now() + lag; while (now() < until) { /* deliberate slow main-thread consumer */ }
      }
      if (index < count) setTimeout(tick, Math.max(0, start + index * 1000 / rate - now()));
      else setTimeout(() => {void lastApplication.then(() => resolve({edits:count,start,end:now()}));},
                      Math.max(0,start+duration*1000-now()));
    };
    tick();
  });
}

try {
  helper = spawn(config.python, [resolve(root,'tools/benchmarks/orbital_validation_load.py'),'--serve'], {
    cwd:root,env:{...process.env,PYTHONPATH:'',CDE2_DATA_ROOT:resolve(scratch,'data')},stdio:['pipe','pipe','pipe'] });
  helper.stderr.on('data', chunk => helperError += chunk);
  closed = new Promise(resolve => helper.once('close',(code,signal)=>resolve({code,signal})));
  const lines = createInterface({input:helper.stdout});
  const url = await new Promise((resolve,reject) => {
    const timer=setTimeout(()=>reject(Error(`Backend startup timed out: ${helperError}`)),45000);
    helper.once('error',error=>{clearTimeout(timer);reject(error);});
    helper.once('exit',code=>{clearTimeout(timer);reject(Error(`Backend exited ${code}: ${helperError}`));});
    lines.on('line',line=>{if(line.startsWith('{"url":')){clearTimeout(timer);resolve(JSON.parse(line).url);}});
    helper.stdin.write(JSON.stringify(config)+'\n');
  });
  browser = await chromium.launch({headless:true});
  const context = await browser.newContext({viewport:{width:1600,height:1100},deviceScaleFactor:1});
  await context.exposeBinding('orbitalEvidence',(_,event)=> {
    evidenceWrites=evidenceWrites.then(()=>appendFile(rawPath,JSON.stringify(event)+'\n'));
    return evidenceWrites;
  });
  await context.addInitScript({content:`globalThis.__orbitalPresentation = ${presentationState.toString()};\nglobalThis.__orbitalCoverage = ${validateCoverage.toString()};\n(${probe.toString()})();`});
  page=await context.newPage();
  page.setDefaultTimeout(45000);
  page.on('pageerror',error=>result.checks.correctness.errors.push(String(error)));
  await page.goto(`${url}/static/`);
  await page.waitForFunction(()=>{try{return __orbitalLoad.snapshot().online && __orbitalLoad.stores().get('stream').catalog.length>=2;}catch{return false;}});
  const fixture=await(await context.request.get(`${url}/bench/fixture`)).json();
  await page.evaluate(async ({fixture,spec})=> {
    const stores=__orbitalLoad.stores(),port=stores.get('maneuver-interaction').port;
    const catalog=stores.get('stream').catalog;
    const find=id=>catalog.findIndex(body=>body.id===id||body.body_id===id||body.bodyId===id);
    const ship=find(fixture.body_id),earth=find('earth');
    if(ship<0||earth<0)throw Error('Expected craft/reference missing from production catalog');
    stores.get('workspace').focusBodyIdx=ship;
    stores.get('workspace').referenceBodyIdx=earth;
    await port.execute({op:'import',plan:fixture.plan});
    await port.execute({op:'select',id:'node-0'});
    await port.execute({op:'settings',patch:{reference:'earth',samples:spec.samples??256,horizon:spec.horizon_s??12000}});
  },{fixture,spec});
  await page.getByRole('button',{name:'机动编辑',exact:true}).click();
  await page.waitForFunction(()=>__orbitalLoad.snapshot().planningReady && __orbitalLoad.snapshot().referenceFresh && !__orbitalLoad.snapshot().busy);
  await page.evaluate(()=> {
    const stores=__orbitalLoad.stores(),workspace=stores.get('workspace'),frame=stores.get('stream').viewerFrame;
    if(workspace.cameraState&&frame?.scale)workspace.setCameraState({...workspace.cameraState,zoom:1.15*frame.fitExtent/7000000});
  });
  if(spec.reconnect!==false){
    await context.request.post(`${url}/bench/reconnect`);
    await page.waitForTimeout(100);
    await page.waitForFunction(()=>__orbitalLoad.snapshot().online);
    await page.waitForFunction(()=>__orbitalLoad.snapshot().planningReady && __orbitalLoad.snapshot().referenceFresh && !__orbitalLoad.snapshot().busy);
    result.actual.websocket_reconnect=true;
  }
  const window=await page.evaluate(args=>__orbitalLoad.run(args),{rate:spec.rate_hz??10,duration:spec.duration_s??10,lag:spec.consumer_block_ms??0});
  // Transactions schedule previews through the production editor. After input
  // stops, request confirmation only if its own scheduler has not completed it.
  await page.waitForFunction(()=>!__orbitalLoad.snapshot().busy,null,{timeout:1000*(spec.drain_timeout_s??45)});
  await page.evaluate(()=>{
    if (!__orbitalLoad.snapshot().canConfirm) return __orbitalLoad.stores().get('maneuver-interaction').port.execute({op:'preview'});
  });
  await page.waitForFunction(()=>__orbitalLoad.fullDisplay!==null,null,{timeout:1000*(spec.drain_timeout_s??45)});
  const measured=await page.evaluate(spec=> {
    const p=__orbitalLoad;return {latest:p.latest,first_valid_at_ms:p.firstValid,full_display_at_ms:p.fullDisplay,
      edits:p.edits,sends:p.sends,regressions:p.regressions,errors:p.errors,
      coverage:__orbitalCoverage(p.snapshot(),p.lastConfirm,{samples:spec.samples??256,horizon_s:spec.horizon_s??12000},
        p.stores().get('stream').catalog.map(body=>body.bodyId||body.id)),
      state:{editRevision:p.snapshot().predictionFeedback?.desiredRevision,previewStale:p.snapshot().previewStale,canConfirm:p.snapshot().canConfirm}};
  },spec);
  const backend=await(await context.request.get(`${url}/bench/metrics`)).json();
  result.metrics={elapsed_s:(performance.now()-started)/1000,measurement_layer:'production_frontend_geometry_next_raf',
    presentation_endpoint:'next requestAnimationFrame after current valid geometry; not GPU scanout',
    load_samples:[{offered_rate_hz:spec.rate_hz??10,latest_result_latency_ms:measured.full_display_at_ms-measured.latest.planned,
      latest_first_valid_latency_ms:measured.first_valid_at_ms-measured.latest.planned,offered:measured.edits}],
    browser:{version:browser.version(),headless:true,viewport:{width:1600,height:1100}},backend,measured};
  result.actual={...result.actual,...measured.coverage.actual,offered_edits:measured.edits,preview_commands:backend.commands['maneuver.preview']??0,
    wall_duration_s:(window.end-window.start)/1000,telemetry_packets:backend.state_packets,
    measurement_scope:spec.kind==='live_runtime'?'streamer_TCP_Dashboard_browser':'snapshot_service_Dashboard_browser',
    spacecraft:spec.kind==='live_runtime'?backend.spacecraft:(spec.crafts??2),sources:spec.kind==='live_runtime'?backend.sources:(spec.rail_sources??7)};
  result.checks.correctness.errors.push(...measured.errors,...measured.coverage.errors,...measured.regressions.map(v=>`Rendered revision regressed: ${JSON.stringify(v)}`));
  if(!Number.isInteger(measured.latest.revision))result.checks.correctness.errors.push('Edit revision could not be correlated');
  if(spec.kind==='live_runtime'&&backend.state_packets<2)result.checks.correctness.errors.push('Continuous production telemetry was not observed');
  if(result.checks.correctness.errors.length===0){result.execution_status='completed';result.checks.correctness.status='passed';}
} catch(error){
  result.checks.correctness.errors.push(String(error));
  result.metrics.elapsed_s=(performance.now()-started)/1000;
} finally {
  await browser?.close();
  if(helper){
    helper.stdin.end();
    const cleanup=await Promise.race([closed,new Promise(resolve=>{const timer=setTimeout(()=>resolve(null),8000);timer.unref();})]);
    if(cleanup===null){helper.kill('SIGTERM');result.checks.correctness.errors.push('Backend did not exit gracefully');result.execution_status='failed';result.checks.correctness.status='failed';}
    else if(cleanup.code!==0){result.checks.correctness.errors.push(`Backend cleanup failed: ${JSON.stringify(cleanup)}`);result.execution_status='failed';result.checks.correctness.status='failed';}
    result.actual.cleanup=cleanup;
  }
  await evidenceWrites;
  if(helperError)await writeFile(resolve(scratch,'backend.stderr.log'),helperError);
  await writeFile(resolve(scratch,'browser-result.json'),JSON.stringify(result,null,2));
}
process.exitCode=result.execution_status==='completed'?0:1;
