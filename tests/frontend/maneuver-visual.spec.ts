import { expect,test,type Page } from "../../src/frontend/test-support/playwright";

type Packet = Record<string,any>;
const point=(t:number)=>[7e6*Math.cos(t*.003),7e6*Math.sin(t*.003),0];
const velocity=(t:number)=>[-21000*Math.sin(t*.003),21000*Math.cos(t*.003),0];
const capabilities={enabled:true,reference_query:true,reason:"",scene_frame:"simulation_inertial",meters_per_unit:1,target_ids:["ship"]};
const init={type:"init",units:{position:"m",velocity:"m/s"},G:6.6743e-11,position_scale:1,radius_scale:1,stream_instance_id:"visual-1",context_revision:0,maneuver_capabilities:capabilities,
  bodies:[{idx:0,id:"earth",body_id:"earth",m:5.97e24,r:1e6,tags:{group:"planet"}},{idx:1,id:"ship",body_id:"ship",m:950,r:10000,tags:{group:"ship",parent:"earth"}}]};
const frame={type:"state",t:0,bodies:[{idx:0,x:0,y:0,z:0,vx:0,vy:0,vz:0},{idx:1,x:7e6,y:0,z:0,vx:0,vy:21000,vz:0}]};
async function fixture(page:Page,context:ReturnType<Page["context"]>,options:{moving?:boolean;inclined?:boolean;interactiveLocal?:boolean}={}) {
  const rotate=(v:number[])=>options.inclined?[v[0]!,v[1]!*Math.cos(.7)-v[2]!*Math.sin(.7),v[1]!*Math.sin(.7)+v[2]!*Math.cos(.7)]:v;
  const referencePoint=(t:number)=>options.moving?[1e12+1200*t,-2e12-600*t,3e12+300*t]:[0,0,0];
  const referenceVelocity=options.moving?[1200,-600,300]:[0,0,0];
  const shipPoint=(t:number)=>rotate(point(t)).map((x,i)=>x+referencePoint(t)[i]!);
  const shipVelocity=(t:number)=>rotate(velocity(t)).map((x,i)=>x+referenceVelocity[i]!);
  const commands:Packet[]=[],queued:Array<{id:string;body:string;send:(failure?:string)=>void;cancel:()=>void}>=[],sinks:Array<(value:string)=>void>=[];
  let hold=false,holdFormal=false,epoch=0,now=0;
  await context.routeWebSocket(/\/ws$/,socket=>{
    sinks.push(value=>socket.send(value));
    socket.onMessage(raw=>{
      const c=JSON.parse(String(raw));commands.push(c);
      const state={stream_instance_id:"visual-1",context_revision:epoch,time_s:now,maneuver_capabilities:capabilities,crafts:[{body_id:"ship",dry_mass_kg:850,fuel_mass_kg:100,status:"idle",plan:null,start_time_s:null,segment_id:null,thrust_n:0,pending_revision:null,error:""}]};
      const reply=(fields:Packet)=>socket.send(JSON.stringify({type:"maneuver_result",command:c.command,request_id:c.request_id,body_id:c.body_id,stream_instance_id:"visual-1",context_revision:epoch,ok:true,...fields}));
      if(c.command==="runtime_timing") socket.send(JSON.stringify({type:"runtime_timing",ok:true,paused:c.paused,time_scale:1,output_fps:30,dt_out:1/30}));
      if(c.command==="maneuver.status") reply({state});
      if(c.command==="maneuver.cancel_preview") {
        const index=queued.findIndex(request=>request.id===c.prediction_request_id&&request.body===c.body_id);
        if(index>=0) queued.splice(index,1)[0]!.cancel();
        reply({cancelled:index>=0});
      }
      if(c.command==="maneuver.reference"||c.command==="maneuver.preview") {
        // Match the runtime's exact curve boundaries, so a visually plausible
        // duration cannot hide an invalid plan behind a permissive preview mock.
        const invalid=c.plan?.segments.some((s:Packet)=>s.kind==='burn'&&[
          s.thrust_curve,...(s.direction.mode==='curve'?[s.direction.keys]:[]),
        ].some((keys:Packet[])=>keys[0]?.t_s!==0||keys.at(-1)?.t_s!==s.duration_s
          ||keys.some((key,index)=>!Number.isFinite(key.t_s)||key.t_s<0||key.t_s>s.duration_s||index>0&&key.t_s<=keys[index-1]!.t_s)));
        if(invalid){reply({ok:false,code:'invalid_plan',error:'Curve key times must increase within the segment duration'});return;}
        const local=options.interactiveLocal&&c.command==='maneuver.preview'&&c.purpose==='interactive';
        const selected=local?c.plan.segments.find((s:Packet)=>s.id===c.selected_node_id):null;
        const localStart=selected?c.effective_time_s+selected.start_s:0;
        const times=Array.from({length:129},(_,i)=>local?localStart+i*300/128:i*10),positions={ship:times.map(shipPoint),earth:times.map(referencePoint)},velocities={ship:times.map(shipVelocity),earth:times.map(()=>referenceVelocity)};
        if(c.command==="maneuver.reference") reply({reference:{time_s:0,times_s:times,tracks_m:positions,velocities_m_s:velocities,reference_body_id:c.reference_body_id,view_reference_body_id:c.view_reference_body_id,before_segment_id:c.before_segment_id}});
        else {
          const response={preview_token:"token-"+c.request_id,preview:{time_s:0,times_s:times,tracks_m:positions,velocities_m_s:velocities,nodes:c.plan.segments.filter((s:Packet)=>!local||c.effective_time_s+s.start_s<=times.at(-1)!).map((s:Packet)=>{
            const t=c.effective_time_s+s.start_s,a=t*.003,basis=[[Math.cos(a),Math.sin(a),0],[-Math.sin(a),Math.cos(a),0],[0,0,1]].map(rotate);
            const inertial=s.direction.mode==='frame' ? [0,1,2].map(i=>basis.reduce((sum,axis,j)=>sum+axis[i]!*s.direction.vector[j],0)) : s.direction.vector;
            return {node_id:s.id,segment_id:s.id,plan_id:c.plan.id,revision:c.plan.revision,body_id:"ship",time_s:t,kind:s.kind,position_m:shipPoint(t),velocity_m_s:shipVelocity(t),basis_rtn:s.direction.reference_body_id?basis:null,direction_inertial:inertial,reference_body_id:s.direction.reference_body_id,reference_states:{earth:{position_m:referencePoint(t),velocity_m_s:referenceVelocity}},delta_v_m_s:s.delta_v_m_s,duration_s:s.duration_s,editable:{time:true,delta_v:s.kind==="impulse",direction:true}};
          }),final_states:{},crafts:[{body_id:"ship",fuel_mass_kg:99}]}};
          if(hold||holdFormal&&c.purpose!=='interactive') queued.push({id:c.request_id,body:c.body_id,
            send:failure=>reply(failure?{ok:false,error:failure}:response),
            cancel:()=>reply({ok:false,code:'preview_superseded',error:'Prediction cancelled after an edit'})});else reply(response);
        }
      }
      if(c.command==="maneuver.commit") {epoch++;reply({state:{...state,context_revision:epoch}});}
    });
    setTimeout(()=>{socket.send(JSON.stringify(init));socket.send(JSON.stringify({...frame,bodies:[referencePoint(0),shipPoint(0)].map((p,idx)=>({...frame.bodies[idx],x:p[0],y:p[1],z:p[2]}))}));},30);
  });
  await page.setViewportSize({width:1600,height:1100});await page.goto("/static/");
  await expect(page.locator("tr.body-row")).toHaveCount(2);
  if(options.moving) {
    await page.evaluate(async()=>{const path='/static/src/stores/workspace.ts',workspace=(await import(path)).useWorkspaceStore();workspace.setReference(0);workspace.setFocus(0);});
    await page.getByTitle('Fit all bodies',{exact:true}).click();
  }
  await page.getByRole("button",{name:"机动编辑",exact:true}).click();
  await expect.poll(async()=>(await snapshot(page)).plan.segments.length).toBe(0);
  const card=page.getByTestId("maneuver-node-card");
  await card.getByLabel("节点目标飞船",{exact:true}).selectOption("ship");
  await card.getByLabel("节点参考天体",{exact:true}).selectOption("earth");
  await card.getByRole("button",{name:"新建节点计划",exact:true}).click();
  await expect.poll(async()=>(await snapshot(page)).referenceFresh).toBe(true);
  await expect(page.getByTestId("maneuver-reference-track")).toHaveAttribute("d",/M/);
  return {commands,hold(value:boolean){hold=value;},holdFormal(value:boolean){holdFormal=value;},queued:()=>queued.length,release(failure?:string){queued.splice(0).forEach(request=>request.send(failure));},
    advance(t:number){now=t;sinks.forEach(send=>send(JSON.stringify({...frame,t})));}};
}
/** Waits until the scene stops re-rendering (camera damping settled), at any frame rate. */
async function sceneSettled(page:Page):Promise<void> {
  const renders=async()=>Number(await page.getByTestId("three-viewer").getAttribute("data-render-count"));
  let previous=-1;
  await expect.poll(async()=>{const now=await renders();const still=now===previous;previous=now;return still;},{intervals:[250],timeout:20_000}).toBe(true);
}
async function snapshot(page:Page):Promise<Packet> {
  return page.evaluate(async()=>{const path="/static/src/stores/maneuverInteraction.ts";return (await import(path)).useManeuverInteractionStore().port.snapshot();});
}
async function clickTrack(page:Page,fraction=.6):Promise<void> {
  const position=await page.getByTestId("maneuver-reference-track").evaluate((e,f)=>{const p=e as SVGPathElement,point=p.getPointAtLength(p.getTotalLength()*f),rect=p.ownerSVGElement!.getBoundingClientRect();return{x:rect.x+point.x,y:rect.y+point.y};},fraction);
  await page.mouse.move(position.x,position.y);await expect(page.getByTestId("maneuver-hover")).toContainText("节点");await page.mouse.click(position.x,position.y);
  await expect(page.locator(".maneuver-handle")).toHaveCount(6);
}
async function dragAxis(page:Page,axis:string,sign=1,pixels=24,cancel=false):Promise<void> {
  const id=(await snapshot(page)).selectedSegmentId;
  const node=await page.locator('.maneuver-node[data-node-id="'+id+'"] circle').boundingBox(),handle=await page.locator('.maneuver-handle[data-axis="'+axis+'"][data-sign="'+sign+'"] rect').boundingBox();
  const x=handle!.x+handle!.width/2,y=handle!.y+handle!.height/2,dx=x-(node!.x+node!.width/2),dy=y-(node!.y+node!.height/2),length=Math.hypot(dx,dy);
  await page.mouse.move(x,y);await page.mouse.down();await expect.poll(async()=>!!(await snapshot(page)).gestureOwner).toBe(true);
  await page.mouse.move(x+dx/length*pixels,y+dy/length*pixels,{steps:4});
  if(cancel)await page.keyboard.press("Escape");await page.mouse.up();
  await expect.poll(async()=>(await snapshot(page)).gestureOwner).toBe("");
}

test("visual orbit picking, six signed axes, stale display, cancel and final node deletion",async({page,context},testInfo)=>{
  const mock=await fixture(page,context);await clickTrack(page);
  const initial=await snapshot(page),id=initial.plan.segments[0].id;
  expect(initial.plan.segments).toHaveLength(1);expect(initial.plan.segments[0].delta_v_m_s).toBe(0);
  for(const axis of ["R","T","N"])for(const sign of [1,-1]) {
    await dragAxis(page,axis,sign,20);const after=await snapshot(page);
    expect(after.plan.segments[0].id).toBe(id);expect(after.plan.segments[0].delta_v_m_s).toBeCloseTo(sign===1?20:0,3);
  }
  const radial=page.getByTestId("maneuver-node-card").getByLabel("R Δv m/s",{exact:true});
  await radial.fill("123");await radial.press("Escape");
  await expect.poll(async()=>(await snapshot(page)).plan.segments[0].delta_v_m_s).toBeCloseTo(0,3);
  await radial.fill('50');
  await page.evaluate(async()=>{const path='/static/src/stores/workspace.ts';(await import(path)).useWorkspaceStore().setProjection('xz');});
  await expect.poll(async()=>(await snapshot(page)).plan.segments[0].delta_v_m_s).toBeCloseTo(0,3);
  await page.getByRole('button',{name:'XY',exact:true}).click();
  mock.hold(true);await dragAxis(page,"N",1,35);
  await expect(page.locator(".maneuver-node")).toHaveCount(1);
  await expect(page.getByTestId("maneuver-node-card").getByRole("button",{name:"确认执行",exact:true})).toBeDisabled();
  await expect(page.getByTestId("maneuver-candidate-track")).toHaveAttribute("opacity","0.38");
  const before=await snapshot(page);await dragAxis(page,"T",1,12,true);expect((await snapshot(page)).plan).toEqual(before.plan);
  mock.hold(false);mock.release();
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  await page.screenshot({path:testInfo.outputPath("maneuver-rtn-editor.png")});
  await page.getByTestId("maneuver-node-card").getByRole("button",{name:"删除节点",exact:true}).click();
  await expect.poll(async()=>(await snapshot(page)).plan.segments.length).toBe(0);
  expect(mock.commands.filter(c=>c.command==="maneuver.commit")).toHaveLength(0);
});

test("time drag preserves identity and display units do not change physical delta v",async({page,context})=>{
  await fixture(page,context);await clickTrack(page,.5);
  const before=await snapshot(page),node=await page.locator(".maneuver-node circle").boundingBox();
  const end=await page.getByTestId("maneuver-reference-track").evaluate(e=>{const p=e as SVGPathElement,point=p.getPointAtLength(p.getTotalLength()*.6),r=p.ownerSVGElement!.getBoundingClientRect();return{x:r.x+point.x,y:r.y+point.y};});
  await page.mouse.move(node!.x+node!.width/2,node!.y+node!.height/2);await page.mouse.down();await expect.poll(async()=>!!(await snapshot(page)).gestureOwner).toBe(true);
  await page.mouse.move(end.x,end.y,{steps:10});await page.mouse.up();
  await expect.poll(async()=>(await snapshot(page)).gestureOwner).toBe("");
  const after=await snapshot(page);expect(after.plan.segments[0].id).toBe(before.plan.segments[0].id);expect(after.plan.segments[0].start_s).toBeGreaterThan(before.plan.segments[0].start_s);
  await dragAxis(page,"N",1,15);const dv=(await snapshot(page)).plan.segments[0].delta_v_m_s;
  await page.getByTestId("distance-unit").selectOption("m");await page.getByTestId("time-unit").selectOption("h");
  expect((await snapshot(page)).plan.segments[0].delta_v_m_s).toBe(dv);
});

test("visual burn edits direction, thrust, ignition and cutoff with cancellable gestures",async({page,context},testInfo)=>{
  const mock=await fixture(page,context),card=page.getByTestId('maneuver-node-card');
  await card.getByLabel('放置节点类型',{exact:true}).selectOption('burn');
  await clickTrack(page,.45);
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  const before=await snapshot(page),id=before.selectedSegmentId;
  expect(before.plan.segments[0]).toMatchObject({kind:'burn',duration_s:60,direction:{mode:'frame',frame:'RTN',vector:[0,1,0]}});
  await expect(page.getByTestId('maneuver-burn-track')).toHaveAttribute('d',/M.*L/);
  await expect(page.getByTestId('maneuver-burn-end')).toBeVisible();
  await dragAxis(page,'R',1,20);
  const directed=(await snapshot(page)).plan.segments[0];
  expect(directed.direction.vector[0]).toBeCloseTo(.2/Math.hypot(.2,1),6);
  expect(directed.thrust_curve).toEqual(before.plan.segments[0].thrust_curve);
  const saved=await snapshot(page);await dragAxis(page,'N',1,25,true);
  expect((await snapshot(page)).plan).toEqual(saved.plan);
  const radialDirection=card.getByLabel('R 燃烧方向',{exact:true});
  await radialDirection.fill('.5');await radialDirection.press('Enter');
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  const expectedNorm=Math.hypot(.5,...saved.plan.segments[0].direction.vector.slice(1));
  expect((await snapshot(page)).plan.segments[0].direction.vector[0]).toBeCloseTo(.5/expectedNorm,6);
  const settled=await snapshot(page);
  await radialDirection.fill('.9');await radialDirection.press('Escape');
  await expect.poll(async()=>(await snapshot(page)).plan).toEqual(settled.plan);
  await expect(radialDirection).toHaveValue(String(settled.plan.segments[0].direction.vector[0]));
  const peak=card.getByLabel('燃烧峰值推力 N',{exact:true});await peak.fill('40');await peak.press('Enter');
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  expect((await snapshot(page)).plan.segments[0].thrust_curve.map((k:Packet)=>k.thrust_n)).toEqual([40,40]);
  const endpoint=await page.getByTestId('maneuver-burn-end').locator('rect').boundingBox();
  const target=await page.getByTestId('maneuver-candidate-track').evaluate(e=>{const path=e as SVGPathElement,p=path.getPointAtLength(path.getTotalLength()*.60),r=path.ownerSVGElement!.getBoundingClientRect();return{x:r.x+p.x,y:r.y+p.y};});
  await page.mouse.move(endpoint!.x+endpoint!.width/2,endpoint!.y+endpoint!.height/2);await page.mouse.down();
  await expect.poll(async()=>!!(await snapshot(page)).gestureOwner).toBe(true);
  await page.mouse.move(target.x,target.y,{steps:8});await page.mouse.up();
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  const resized=(await snapshot(page)).plan.segments[0];
  expect(resized.id).toBe(id);expect(resized.start_s).toBe(before.plan.segments[0].start_s);expect(resized.duration_s).toBeGreaterThan(100);
  expect(resized.thrust_curve.at(-1).t_s).toBe(resized.duration_s);
  const center=await page.locator('.maneuver-node circle').boundingBox();
  const earlier=await page.getByTestId('maneuver-reference-track').evaluate(e=>{const path=e as SVGPathElement,p=path.getPointAtLength(path.getTotalLength()*.4),r=path.ownerSVGElement!.getBoundingClientRect();return{x:r.x+p.x,y:r.y+p.y};});
  await page.mouse.move(center!.x+center!.width/2,center!.y+center!.height/2);await page.mouse.down();
  await page.mouse.move(earlier.x,earlier.y,{steps:8});await page.mouse.up();
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  const moved=(await snapshot(page)).plan.segments[0];
  expect(moved.start_s).toBeLessThan(resized.start_s);expect(moved.duration_s).toBe(resized.duration_s);
  expect(mock.commands.filter(c=>c.command==='maneuver.commit')).toHaveLength(0);
  await page.screenshot({path:testInfo.outputPath('visual-burn-editor.png')});
});

test("mixed node list preserves the plan and rejects overlapping burn intervals atomically",async({page,context},testInfo)=>{
  const mock=await fixture(page,context),card=page.getByTestId('maneuver-node-card');
  await card.getByLabel('放置节点类型',{exact:true}).selectOption('burn');
  await card.getByRole('button',{name:'追加燃烧段',exact:true}).click();
  await card.getByLabel('放置节点类型',{exact:true}).selectOption('impulse');
  await card.getByRole('button',{name:'追加脉冲节点',exact:true}).click();
  await card.getByLabel('放置节点类型',{exact:true}).selectOption('burn');
  await card.getByRole('button',{name:'追加燃烧段',exact:true}).click();
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  await expect(page.locator('.maneuver-node')).toHaveCount(3);
  await expect(card.getByRole('list',{name:'机动节点列表'}).locator('li')).toHaveCount(3);
  const before=await snapshot(page),ids=before.plan.segments.map((s:Packet)=>s.id);
  expect(before.plan.segments.map((s:Packet)=>s.kind)).toEqual(['burn','impulse','burn']);
  await card.getByRole('button',{name:'选择节点 1',exact:true}).click();
  await expect.poll(async()=>(await snapshot(page)).referenceFresh).toBe(true);
  const duration=card.getByLabel('燃烧持续时间 s',{exact:true});await duration.fill('200');await duration.press('Enter');
  await expect(card.getByRole('alert')).toContainText('相邻节点');
  expect((await snapshot(page)).plan).toEqual(before.plan);
  const time=card.getByLabel('节点时刻 s',{exact:true});await time.fill('150');await time.press('Enter');
  expect((await snapshot(page)).plan).toEqual(before.plan);
  await duration.fill('90');await duration.press('Enter');
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  expect((await snapshot(page)).plan.segments[0].duration_s).toBe(90);
  expect((await snapshot(page)).plan.segments.slice(1)).toEqual(before.plan.segments.slice(1));
  await card.getByRole('button',{name:'选择节点 3',exact:true}).click();
  await expect.poll(async()=>(await snapshot(page)).referenceFresh).toBe(true);
  expect(mock.commands.filter(c=>c.command==='maneuver.reference'&&c.before_segment_id===ids[2]).at(-1)!.plan.segments.slice(0,2).map((s:Packet)=>s.id)).toEqual(ids.slice(0,2));
  await card.getByRole('button',{name:'选择节点 2',exact:true}).click();
  await card.getByRole('button',{name:'删除节点',exact:true}).click();
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  expect((await snapshot(page)).plan.segments.map((s:Packet)=>s.id)).toEqual([ids[0],ids[2]]);
  expect((await snapshot(page)).selectedSegmentId).toBe(ids[2]);
  await expect(page.getByTestId('maneuver-burn-track')).toHaveCount(2);
  await page.screenshot({path:testInfo.outputPath('mixed-maneuver-plan.png')});
});

test("burn duration and placement mode are shared with popout and Escape restores curves",async({page,context})=>{
  await fixture(page,context);const card=page.getByTestId('maneuver-node-card');
  await card.getByLabel('放置节点类型',{exact:true}).selectOption('burn');await clickTrack(page,.5);
  const popupPromise=page.waitForEvent('popup');await page.getByRole('button',{name:'Popout',exact:true}).click();const popup=await popupPromise;
  const popupCard=popup.getByTestId('maneuver-node-card');
  await expect(popupCard.getByLabel('放置节点类型',{exact:true})).toHaveValue('burn');
  const before=await snapshot(page),duration=popupCard.getByLabel('燃烧持续时间 s',{exact:true});
  await duration.fill('120');
  await expect(card.getByLabel('燃烧持续时间 s',{exact:true})).toBeDisabled();
  await duration.press('Escape');
  await expect.poll(async()=>(await snapshot(page)).plan).toEqual(before.plan);
  await duration.fill('90');await duration.press('Enter');
  await expect.poll(async()=>(await snapshot(page)).plan.segments[0].duration_s).toBe(90);
  await popupCard.getByRole('button',{name:'追加燃烧段',exact:true}).click();
  await expect.poll(async()=>(await snapshot(page)).plan.segments.length).toBe(2);
  expect((await snapshot(page)).plan.segments[0].id).toBe(before.plan.segments[0].id);
  await popup.close();
});

test("popout edits one owner plan, excludes concurrent writes and cannot confirm after owner closes",async({page,context})=>{
  const mock=await fixture(page,context);await clickTrack(page);
  const popupPromise=page.waitForEvent("popup");await page.getByRole("button",{name:"Popout",exact:true}).click();const popup=await popupPromise;
  await expect(popup.getByTestId("maneuver-node-card")).toBeVisible();await expect(popup.locator(".maneuver-handle")).toHaveCount(6);
  await dragAxis(popup,"N",1,18);
  await expect.poll(async()=>(await snapshot(page)).plan.segments[0].delta_v_m_s).toBeCloseTo(18,3);
  await popup.evaluate(async()=>{const path="/static/src/stores/maneuverInteraction.ts";await (await import(path)).useManeuverInteractionStore().port.beginGesture();});
  await expect(page.getByTestId("maneuver-node-card").getByLabel("N Δv m/s",{exact:true})).toBeDisabled();
  await popup.evaluate(async()=>{const path="/static/src/stores/maneuverInteraction.ts";await (await import(path)).useManeuverInteractionStore().port.cancelGesture();});
  await expect.poll(async()=>(await snapshot(popup)).canConfirm).toBe(true);
  await page.close();await expect.poll(async()=>(await snapshot(popup)).online).toBe(false);
  await expect(popup.getByTestId("maneuver-node-card").getByRole("button",{name:"确认执行",exact:true})).toBeDisabled();
  expect(mock.commands.filter(c=>c.command==="maneuver.commit")).toHaveLength(0);
});

test("multiple canvas nodes keep IDs, prefix references and temporal order",async({page,context})=>{
  const mock=await fixture(page,context);await clickTrack(page,.5);
  const first=(await snapshot(page)).selectedSegmentId;
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  await clickTrack(page,.78);
  await expect.poll(async()=>(await snapshot(page)).plan.segments.length).toBe(2);
  const two=await snapshot(page),second=two.selectedSegmentId;
  expect(second).not.toBe(first);
  await expect.poll(()=>mock.commands.filter(c=>c.command==='maneuver.reference'&&c.before_segment_id===second).length).toBeGreaterThan(0);
  const card=page.getByTestId('maneuver-node-card');
  const time=card.getByLabel('节点时刻 s',{exact:true});
  await time.fill(String(two.plan.segments[0].start_s-1));await time.press('Enter');
  expect((await snapshot(page)).plan.segments.map((s:Packet)=>s.id)).toEqual([first,second]);
  expect((await snapshot(page)).plan.segments[1].start_s).toBe(two.plan.segments[1].start_s);
  await card.getByLabel('轨道当前节点',{exact:true}).selectOption(first);
  await expect.poll(async()=>(await snapshot(page)).referenceFresh).toBe(true);
  await dragAxis(page,'N',1,12);
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  expect(mock.commands.filter(c=>c.command==='maneuver.preview').at(-1)!.plan.segments.map((s:Packet)=>s.id)).toEqual([first,second]);
  await card.getByRole('button',{name:'删除节点',exact:true}).click();
  expect((await snapshot(page)).plan.segments.map((s:Packet)=>s.id)).toEqual([second]);
});

test("three projections keep end-on handles separated with Shift precision and zoom invariant gain",async({page,context})=>{
  await fixture(page,context);await clickTrack(page);
  let expected=0;
  for(const projection of ['XY','XZ','YZ']) {
    await page.getByRole('button',{name:projection,exact:true}).click();
    await expect(page.getByTestId('three-viewer')).toHaveAttribute('data-projection',projection.toLowerCase());
    await expect(page.locator('.maneuver-handle')).toHaveCount(6);
    const boxes=await page.locator('.maneuver-handle rect').evaluateAll(elements=>elements.map(e=>{const r=e.getBoundingClientRect();return{x:r.x+r.width/2,y:r.y+r.height/2};}));
    for(let i=0;i<boxes.length;i++)for(let j=0;j<i;j++)expect(Math.hypot(boxes[i]!.x-boxes[j]!.x,boxes[i]!.y-boxes[j]!.y)).toBeGreaterThan(25);
    await page.keyboard.down('Shift');await dragAxis(page,'N',1,20);await page.keyboard.up('Shift');expected+=2;
    expect((await snapshot(page)).plan.segments[0].delta_v_m_s).toBeCloseTo(expected,3);
  }
  await page.getByRole('button',{name:'XY',exact:true}).click();
  // The canvas spans the window behind the panels; zoom inside the unobstructed scene area.
  const view=await page.getByTestId('scene-viewport').boundingBox();
  const hudZoom=async()=>Number((await page.locator('.orbit-hud').innerText()).match(/zoom\s+([\d.]+)x/)?.[1]||0);
  const zoomBefore=await hudZoom();
  await page.mouse.move(view!.x+view!.width*.3,view!.y+view!.height*.5);await page.mouse.wheel(0,-100);
  await expect.poll(hudZoom).toBeGreaterThan(zoomBefore);
  await expect.poll(async()=>page.getByTestId('three-viewer').getAttribute('data-controls-enabled')).toBe('true');
  // Wait for OrbitControls damping to settle before picking a moving billboard.
  await sceneSettled(page);
  await dragAxis(page,'N',1,20);
  expect((await snapshot(page)).plan.segments[0].delta_v_m_s).toBeCloseTo(expected+20,3);
});

test("superseded prediction failure cannot erase nodes or replace latest preview",async({page,context})=>{
  const mock=await fixture(page,context);await clickTrack(page);await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  mock.hold(true);
  await page.evaluate(async()=>{const path='/static/src/stores/maneuverInteraction.ts';await (await import(path)).useManeuverInteractionStore().port.execute({op:'preview'});});
  await expect.poll(mock.queued).toBe(1);
  await dragAxis(page,'N',1,10);await expect.poll(mock.queued).toBe(1);
  await dragAxis(page,'R',1,30);
  await expect.poll(mock.queued).toBe(1); // Canceled formal work releases its slot before replacement.
  expect(mock.commands.some(command=>command.command==='maneuver.cancel_preview')).toBe(true);
  mock.hold(false);mock.release();
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  expect((await snapshot(page)).error).toBe('');
  expect((await snapshot(page)).plan.segments[0].delta_v_m_s).toBeCloseTo(Math.hypot(10,30),3);
  await expect(page.locator('.maneuver-node')).toHaveCount(1);
});

test("scheduled boundary expiry preserves draft and revoked confirmation",async({page,context})=>{
  const mock=await fixture(page,context);await clickTrack(page);
  const card=page.getByTestId('maneuver-node-card');
  await card.getByLabel('节点规划方式',{exact:true}).selectOption('scheduled');
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  const before=await snapshot(page);mock.advance(before.effectiveTimeS+1);
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(false);
  expect((await snapshot(page)).plan).toEqual(before.plan);
  await expect(card).toContainText('生效边界已过期');
  const effective=card.getByLabel('节点计划生效时刻',{exact:true});
  await effective.fill(String(before.effectiveTimeS+60));await effective.press('Enter');
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  expect(mock.commands.filter(c=>c.command==='maneuver.commit')).toHaveLength(0);
});

test("inertial impulse explicitly converts at its exact node state without changing inertial delta v",async({page,context})=>{
  await fixture(page,context);await clickTrack(page);
  await page.evaluate(async()=>{const path='/static/src/stores/maneuverInteraction.ts',store=(await import(path)).useManeuverInteractionStore(),s=store.port.snapshot().plan.segments[0];
    await store.port.execute({op:'segment',id:s.id,patch:{delta_v_m_s:25,direction:{...s.direction,mode:'vector',frame:'inertial',reference_body_id:'',vector:[.6,.8,0]}}});});
  await expect(page.locator('.maneuver-handle')).toHaveCount(0);
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  const before=await snapshot(page);
  await page.getByTestId('maneuver-node-card').getByRole('button',{name:'转换为 RTN 编辑',exact:true}).click();
  await expect(page.locator('.maneuver-handle')).toHaveCount(6);
  const after=await snapshot(page),segment=after.plan.segments[0],a=before.nodes[0].time_s*.003;
  const [r,t,n]=segment.direction.vector.map((x:number)=>x*segment.delta_v_m_s);
  expect(r*Math.cos(a)-t*Math.sin(a)).toBeCloseTo(15,6);
  expect(r*Math.sin(a)+t*Math.cos(a)).toBeCloseTo(20,6);expect(n).toBeCloseTo(0,6);
});

test("popout confirms through its owner once and receives runtime acceptance",async({page,context})=>{
  const mock=await fixture(page,context);await clickTrack(page);await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  const popupPromise=page.waitForEvent('popup');await page.getByRole('button',{name:'Popout',exact:true}).click();const popup=await popupPromise;
  await expect(popup.getByTestId('maneuver-node-card')).toBeVisible();
  await expect.poll(async()=>(await snapshot(popup)).canConfirm).toBe(true);
  await popup.getByTestId('maneuver-node-card').getByRole('button',{name:'确认执行',exact:true}).click();
  await popup.evaluate(async()=>{const path='/static/src/stores/maneuverInteraction.ts';await (await import(path)).useManeuverInteractionStore().port.execute({op:'confirm'});});
  await expect.poll(()=>mock.commands.filter(c=>c.command==='maneuver.commit').length).toBe(1);
  await expect.poll(async()=>(await snapshot(page)).notice).toBe('计划已由运行时确认');
  expect((await snapshot(popup)).canConfirm).toBe(false);
});

test("inclined orbit with a moving view reference preserves SI geometry and eccentric RTN tangency",async({page,context})=>{
  const mock=await fixture(page,context,{moving:true,inclined:true});await clickTrack(page);
  await dragAxis(page,'T',1,16);await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  const state=await snapshot(page);
  expect(state.viewReferenceBodyId).toBe('earth');
  expect(state.plan.segments[0].delta_v_m_s).toBeCloseTo(16,3);
  const sent=mock.commands.filter(c=>c.command==='maneuver.preview').at(-1)!;
  expect(sent.view_reference_body_id).toBe('earth');
  const aligned=await page.evaluate(async()=>{
    const streamPath='/static/src/stores/stream.ts',interactionPath='/static/src/stores/maneuverInteraction.ts',axesPath='/static/src/domain/viewCoordinates.ts';
    const frame=(await import(streamPath)).useStreamStore().viewerFrame,s=(await import(interactionPath)).useManeuverInteractionStore().port.snapshot();
    const p=s.reference.tracks_m.ship[0],r=s.reference.tracks_m.earth[0];
    const world=(await import(axesPath)).toSceneAxes(p.map((x:number,i:number)=>((x-r[i])*s.metersToRaw-frame.focusOrigin[i])*frame.scale));
    const index=frame.bodyIdx.indexOf(1)*3;
    return{world,body:[...frame.bodyPositions.slice(index,index+3)]};
  });
  aligned.world.forEach((value:number,i:number)=>expect(value).toBeCloseTo(aligned.body[i],5));
  const geometry=await page.evaluate(async()=>{const path='/static/src/domain/maneuverGeometry.ts',g=await import(path);
    const r=[2,0,0],v=[3,4,5],basis=g.rtn(r,v);
    return{radial:g.dot(basis[1],r),velocityDot:g.dot(basis[1],v)/Math.hypot(...v),normal:g.dot(basis[2],v),handed:g.dot(g.cross(basis[0],basis[1]),basis[2])};});
  expect(geometry.radial).toBeCloseTo(0,12);expect(geometry.normal).toBeCloseTo(0,12);expect(geometry.handed).toBeCloseTo(1,12);
  expect(geometry.velocityDot).toBeLessThan(.95); // Eccentric radial velocity is not part of T.
});

test("edge-on overlapping orbit offers explicit time branches before creating a node",async({page,context})=>{
  await fixture(page,context);await page.getByRole('button',{name:'XZ',exact:true}).click();
  await expect.poll(async()=>page.getByTestId('maneuver-reference-track').evaluate(e=>(e as SVGPathElement).getBBox().height)).toBeLessThan(.1);
  const view=await page.getByTestId('scene-viewport').boundingBox();
  // Pan the overlap clear of the floating card using the normal camera control.
  await page.mouse.move(view!.x+220,view!.y+view!.height-80);await page.mouse.down({button:'right'});
  await page.mouse.move(view!.x+70,view!.y+view!.height-80,{steps:6});await page.mouse.up({button:'right'});
  await page.waitForTimeout(400);
  const position=await page.getByTestId('maneuver-reference-track').evaluate(e=>{const p=e as SVGPathElement,point=p.getPointAtLength(p.getTotalLength()*.88),r=p.ownerSVGElement!.getBoundingClientRect();return{x:r.x+point.x,y:r.y+point.y};});
  await page.mouse.move(position.x,position.y);await expect(page.getByTestId('maneuver-hover')).toContainText('轨道重叠');
  await page.mouse.click(position.x,position.y);
  const choices=page.locator('.maneuver-time-choices button');await expect(choices).toHaveCount(2);
  const latest=Number((await choices.last().innerText()).replace('t=','').replace(' s',''));
  await choices.last().click();await expect.poll(async()=>(await snapshot(page)).plan.segments.length).toBe(1);
  expect((await snapshot(page)).plan.segments[0].start_s).toBeCloseTo(latest,2);
});

test("lost popout gesture ACK releases the owner transaction without replay",async({page,context})=>{
  const mock=await fixture(page,context);await clickTrack(page);
  const before=(await snapshot(page)).plan;
  const popupPromise=page.waitForEvent('popup');await page.getByRole('button',{name:'Popout',exact:true}).click();const popup=await popupPromise;
  await expect(popup.getByTestId('maneuver-node-card')).toBeVisible();
  await page.evaluate(()=>{
    const send=BroadcastChannel.prototype.postMessage;
    let dropped=false;
    BroadcastChannel.prototype.postMessage=function(message){if(message.kind==='ack'&&!dropped){dropped=true;return;}send.call(this,message);};
  });
  const failure=await popup.evaluate(async()=>{
    const path='/static/src/stores/maneuverInteraction.ts';
    try { await (await import(path)).useManeuverInteractionStore().port.beginGesture();return ''; } catch(cause){return String(cause);}
  });
  expect(failure).toContain('超时');
  await expect.poll(async()=>(await snapshot(page)).gestureOwner).toBe('');
  expect((await snapshot(page)).plan).toEqual(before);
  expect(mock.commands.filter(c=>c.command==='maneuver.commit')).toHaveLength(0);
});

test("popout heartbeats and edit acknowledgements reuse immutable predictions",async({page,context})=>{
  await fixture(page,context);await clickTrack(page);await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  const popupPromise=page.waitForEvent('popup');await page.getByRole('button',{name:'Popout',exact:true}).click();const popup=await popupPromise;
  // The popup event precedes Vue mounting and Pinia installation. Match the
  // other popout tests by waiting for its UI before importing a live store.
  await expect(popup.getByTestId('maneuver-node-card')).toBeVisible();
  await expect.poll(async()=>(await snapshot(popup)).canConfirm).toBe(true);
  await page.evaluate(()=>{
    const original=BroadcastChannel.prototype.postMessage;
    (window as any).__maneuverMessages=[];
    BroadcastChannel.prototype.postMessage=function(message){
      (window as any).__maneuverMessages.push({kind:message.kind,hasPrediction:JSON.stringify(message).includes('tracks_m')});
      original.call(this,message);
    };
  });
  // Exercise actual owner/replica heartbeat traffic through two timer periods.
  await page.waitForTimeout(4200);
  const idle=await page.evaluate(()=>(window as any).__maneuverMessages as Array<{kind:string;hasPrediction:boolean}>);
  expect(idle.length).toBeGreaterThan(0);expect(idle.every(message=>message.kind==='heartbeat'&&!message.hasPrediction)).toBe(true);
  const isolation=await popup.evaluate(async()=>{
    const path='/static/src/stores/maneuverInteraction.ts',port=(await import(path)).useManeuverInteractionStore().port;
    const before=port.readonlyState.snapshot(),publicCopy=port.snapshot();
    const original=before.displayPreview.tracks_m.ship[0][0];
    publicCopy.displayPreview.tracks_m.ship[0][0]=original+1;
    publicCopy.plan.name='external mutation';
    await port.execute({op:'select',id:before.selectedSegmentId});
    const after=port.readonlyState.snapshot();
    return{same:before.displayPreview===after.displayPreview,
      isolated:after.displayPreview.tracks_m.ship[0][0]===original&&after.plan.name!=='external mutation',
      frozen:Object.isFrozen(after.displayPreview.tracks_m.ship[0])};
  });
  expect(isolation).toEqual({same:true,isolated:true,frozen:true});
  const messages=await page.evaluate(()=>(window as any).__maneuverMessages as Array<{kind:string;hasPrediction:boolean}>);
  expect(messages.some(message=>message.kind==='ack')).toBe(true);
  expect(messages.every(message=>!message.hasPrediction)).toBe(true);
});

test("handle rendering records bounded input latency measurements",async({page,context})=>{
  await fixture(page,context);await clickTrack(page);
  await page.evaluate(()=>performance.clearMeasures('cde2.maneuver.input-to-render'));
  await dragAxis(page,'N',1,20);
  const durations=await page.evaluate(()=>performance.getEntriesByName('cde2.maneuver.input-to-render').map(entry=>entry.duration));
  expect(durations.length).toBeGreaterThan(0);
  expect(durations.every(duration=>Number.isFinite(duration)&&duration>=0)).toBe(true);
});

test("local interactive coverage preserves earlier and later nodes with a moving reference",async({page,context})=>{
  const mock=await fixture(page,context,{moving:true,interactiveLocal:true});
  for (const time of [300,700,1100]) {
    await page.evaluate(async(time)=>{const path='/static/src/stores/maneuverInteraction.ts';await (await import(path)).useManeuverInteractionStore().port.addNode(time,'impulse');},time);
    await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  }
  const middle=(await snapshot(page)).plan.segments[1].id;
  await page.evaluate(async(id)=>{const path='/static/src/stores/maneuverInteraction.ts';await (await import(path)).useManeuverInteractionStore().port.execute({op:'select',id});},middle);
  await expect.poll(async()=>(await snapshot(page)).canConfirm).toBe(true);
  await expect(page.locator('.maneuver-node')).toHaveCount(3);
  const positions=()=>page.locator('.maneuver-node').evaluateAll(nodes=>nodes.map(node=>({id:node.getAttribute('data-node-id'),
    x:Number(node.querySelector('circle')!.getAttribute('cx')),y:Number(node.querySelector('circle')!.getAttribute('cy'))})));
  const before=await positions();mock.holdFormal(true);
  await page.evaluate(async(id)=>{const path='/static/src/stores/maneuverInteraction.ts',port=(await import(path)).useManeuverInteractionStore().port;
    await port.beginGesture();await port.execute({op:'delta',id,value:[0,0,10],reference:'earth'});},middle);
  await expect.poll(async()=>(await snapshot(page)).displayPreview?.purpose).toBe('interactive');
  expect((await snapshot(page)).displayPreview.times_s[0]).toBe(700);
  expect((await snapshot(page)).displayPreview.times_s.at(-1)).toBe(1000);
  await expect(page.locator('.maneuver-node')).toHaveCount(3);
  const after=await positions();expect(after.map(node=>node.id)).toEqual(before.map(node=>node.id));
  for (const index of [0,2]) {expect(after[index]!.x).toBeCloseTo(before[index]!.x,5);expect(after[index]!.y).toBeCloseTo(before[index]!.y,5);}
  await expect(page.getByTestId('maneuver-previous-tail')).toHaveAttribute('opacity','0.2');
  mock.holdFormal(false);mock.release();
  await page.evaluate(async()=>{const path='/static/src/stores/maneuverInteraction.ts';await (await import(path)).useManeuverInteractionStore().port.cancelGesture();});
});
