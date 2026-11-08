import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';
import {dirname,resolve} from 'node:path';
import {spawn} from 'node:child_process';
import {createInterface} from 'node:readline';
import {appendFile,readFile,writeFile} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import {installProbe} from './orbital_browser_observer.mjs';
import {installMultiProbe,workerProbe} from './orbital_long_horizon_probe.mjs';

const root=resolve(dirname(fileURLToPath(import.meta.url)),'../..');
const require=createRequire(resolve(root,'src/frontend/package.json'));
const {chromium}=require('@playwright/test');
const config=JSON.parse(await new Promise(resolve=>{
  let data='';process.stdin.on('data',part=>data+=part);process.stdin.on('end',()=>resolve(data));
}));
const sha=data=>createHash('sha256').update(data).digest('hex');
const append=(file,value)=>appendFile(resolve(config.scratch,file),JSON.stringify(value)+'\n');
if(process.env.CONDA_PREFIX){
  process.env.LD_LIBRARY_PATH=`${process.env.CONDA_PREFIX}/lib${process.env.LD_LIBRARY_PATH?':'+process.env.LD_LIBRARY_PATH:''}`;
  process.env.FONTCONFIG_PATH ||= `${process.env.CONDA_PREFIX}/etc/fonts`;
}
const helper=spawn(config.python,[config.helper,'--serve'],{cwd:root,env:{...process.env,PYTHONPATH:''},stdio:['pipe','pipe','pipe']});
let stderr='',browser,page,failure;
helper.stderr.on('data',part=>stderr+=part);
const closed=new Promise(resolve=>helper.once('close',(code,signal)=>resolve({code,signal})));
const ready=new Promise((resolve,reject)=>{
  const timer=setTimeout(()=>reject(Error('readiness timeout: '+stderr)),60000);
  helper.once('exit',code=>{clearTimeout(timer);reject(Error(`helper exited ${code}: ${stderr}`));});
  createInterface({input:helper.stdout}).on('line',line=>{
    if(line.startsWith('{"url":')){clearTimeout(timer);resolve(JSON.parse(line).url);}
  });
});
helper.stdin.write(JSON.stringify(config)+'\n');
const result={schema:'cde2.long-horizon-multi.browser.v1',case:config.case,errors:[],resources:[],clock:[],phases:[]};
try{
  const url=await ready;
  browser=await chromium.launch({headless:true});
  result.browser={version:browser.version(),executable_sha256:sha(await readFile(chromium.executablePath())),
    headless:true,viewport:{width:1600,height:1100},dpr:1};
  const context=await browser.newContext({viewport:result.browser.viewport,deviceScaleFactor:1});
  await context.route(/streamStore\.worker-[^/]+\.js$/,async route=>{
    const response=await route.fetch();
    const source=await response.text();
    result.worker_bundle={url:route.request().url(),sha256:sha(source),probe_sha256:sha(workerProbe.toString())};
    await route.fulfill({response,body:`(${workerProbe.toString()})();\n${source}`});
  });
  await context.addInitScript(()=>{localStorage.setItem('cde2.futureHorizon','0');});
  await context.addInitScript(installProbe,{retention:'bounded',diagnostic:false});
  await context.addInitScript(installMultiProbe);
  page=await context.newPage();
  page.on('pageerror',error=>result.errors.push(String(error)));
  await page.goto(`${url}/static/`);
  await page.waitForFunction(count=>{
    try{return __rail.state().online&&__rail.stores().get('stream').catalog.length===count;}catch{return false;}
  },28+config.case.ships,{timeout:30000});
  const fixture=await(await context.request.get(`${url}/bench/fixture`)).json();
  await page.evaluate(async({fixture,config})=>{
    const workspace=__rail.stores().get('workspace');
    workspace.setFocus(fixture.earth_index);workspace.setReference(fixture.earth_index);workspace.setProjection('xy');
    await __rail.port().execute({op:'import',plan:fixture.plan});
    await __rail.port().execute({op:'select',id:'node-0'});
    const now=__rail.stores().get('stream').tableFrame.simTime;
    await __rail.port().execute({op:'settings',patch:{reference:'earth',samples:config.case.preview_samples,
      horizon:config.case.horizon,mode:'scheduled',effective:now+600}});
  },{fixture,config});
  await page.waitForFunction(()=>!!__rail.stores().get('workspace').cameraState);
  await page.evaluate(meters=>{
    const w=__rail.stores().get('workspace'),f=__rail.stores().get('stream').viewerFrame;
    w.setCameraState({...w.cameraState,zoom:.8*f.fitExtent/(7000000/meters)});
  },fixture.meters_per_unit);
  const cdp=await context.newCDPSession(page);
  await cdp.send('Performance.enable');
  const resource=async phase=>{
    const values=await cdp.send('Performance.getMetrics'), dom=await cdp.send('Memory.getDOMCounters');
    const row={phase,at:await page.evaluate(()=>performance.now()),
      heap_bytes:values.metrics.find(x=>x.name==='JSHeapUsedSize')?.value,...dom};
    result.resources.push(row);await append('browser-resources.jsonl',row);
    if(row.heap_bytes>512*1024**2||row.nodes>50000)throw Error('registered raw browser resource cap exceeded');
  };
  const drain=async()=>{
    const batch=await page.evaluate(()=>({multi:__multi.drain(),observer:__rail.export()}));
    await append('browser.jsonl',batch.multi);await append('observer.jsonl',batch.observer);
    await page.evaluate(batch=>{
      __multi.ack(batch.multi);__rail.ack(batch.observer);
    },{multi:{rows:batch.multi.rows.length,commands:batch.multi.commands.length},observer:{
      ids:batch.observer.rows.map(r=>r.request.request_id),commands:batch.observer.commands.length,
      edits:batch.observer.edits.length,frames:batch.observer.frames.length}});
    if(batch.multi.dropped)throw Error('bounded browser observer overflow');
  };
  for(let i=0;i<5;i++){
    const before=await page.evaluate(()=>performance.now());
    const server=await(await context.request.get(`${url}/bench/status`)).json();
    const after=await page.evaluate(()=>performance.now());
    result.clock.push({before,after,server_monotonic:server.now});
  }
  result.time_origin=await page.evaluate(()=>performance.timeOrigin);
  await resource('setup');await drain();
  result.start=await(await context.request.post(`${url}/bench/start`)).json();
  result.input=await page.evaluate(async({fixture,c})=>{
    __multi.phase='concurrent';
    const at=performance.now(),w=__rail.stores().get('workspace'),s=__rail.stores().get('stream');
    const settings={...w.trajectoryDefault,futureHorizon:c.mixed?86400:c.horizon,futureSamples:c.mixed?720:c.samples};
    w.setTrajectoryDefault(settings);
    Object.assign(w.trajectoryDraft,settings);
    const selected=c.all_tracks?s.catalog.map(b=>b.idx):[...fixture.ships.map(s=>s.idx),fixture.earth_index];
    for(const idx of selected)w.toggleTrajectory(idx,true);
    if(c.mixed)w.setTrajectoryOverrides(fixture.ships.slice(-2).map(s=>s.idx),
      {...settings,futureHorizon:c.horizon,futureSamples:c.samples});
    w.sendFutureSettings();
    await __rail.port().execute({op:'preview'});
    await __rail.port().execute({op:'visual',enabled:true});
    return {at,revision:__rail.state().predictionFeedback.desiredRevision,selected,
      expected_horizon:c.horizon,preview_samples:c.preview_samples};
  },{fixture,c:config.case});
  const start=performance.now();let screenshot=false,zoom=false,reference=false,restored=false;
  while(performance.now()-start<config.duration_s*1000){
    await page.waitForTimeout(1000);
    const elapsed=(performance.now()-start)/1000;
    await drain();await resource('wall-'+Math.floor(elapsed));
    const health=await(await context.request.get(`${url}/bench/status`)).json();
    if(health.streamer_exit!=null||health.resource_failure)throw Error(JSON.stringify(health));
    if(elapsed>=15&&!screenshot){
      result.before_views=await page.evaluate(()=>__multi.snapshot());
      await page.screenshot({path:resolve(config.scratch,'concurrent.png')});screenshot=true;
    }
    if(elapsed>=20&&!zoom){
      const row=await page.evaluate(()=>{
        __multi.phase='zoom-out';const w=__rail.stores().get('workspace');
        const at=performance.now();w.setCameraState({...w.cameraState,zoom:w.cameraState.zoom/10});return{at,kind:'zoom-out'};
      });result.phases.push(row);zoom=true;
    }
    if(elapsed>=25&&!reference){
      const row=await page.evaluate(()=>{
        __multi.phase='inertial';const w=__rail.stores().get('workspace'),at=performance.now();
        w.setReference(null);return{at,kind:'inertial'};
      });result.phases.push(row);reference=true;
    }
    if(elapsed>=30&&!restored){
      const row=await page.evaluate(earth=>{
        __multi.phase='earth-restored';const w=__rail.stores().get('workspace'),at=performance.now();
        w.setReference(earth);w.setCameraState({...w.cameraState,zoom:w.cameraState.zoom*10});
        return{at,kind:'earth-restored'};
      },fixture.earth_index);result.phases.push(row);restored=true;
    }
  }
  result.end=await(await context.request.get(`${url}/bench/status`)).json();
  result.snapshot=await page.evaluate(()=>__multi.snapshot());
  result.pending=await page.evaluate(()=>Object.values(__rail.rows).map(({path_sha_input,...row})=>({...row,path_chars:path_sha_input?.length})));
  await drain();await page.screenshot({path:resolve(config.scratch,'final.png')});
  if(config.case.id==='tool-smoke'&&(!result.end.future||!result.snapshot.preview?.complete))
    throw Error('tool check requires both background delivery and complete editor preview');
}catch(error){
  failure=error;result.failure=String(error);
  if(page)try{result.failure_snapshot=await page.evaluate(()=>__multi.snapshot());
    await page.screenshot({path:resolve(config.scratch,'failure.png')});
    await append('failure-browser.json',await page.evaluate(()=>__multi.drain()));
  }catch{}
}finally{
  if(browser)await browser.close();
  helper.stdin.end();result.helper_exit=await closed;
  await writeFile(resolve(config.scratch,'helper.stderr.log'),stderr);
  await writeFile(resolve(config.scratch,'result.json'),JSON.stringify(result,null,2));
}
if(failure||result.helper_exit.code!==0)throw failure||Error(stderr);
