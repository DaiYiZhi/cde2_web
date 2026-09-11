import * as THREE from "three";
import { basisAt, nodeBasis, sample, subtract } from "./maneuverGeometry";
import { createManeuverGizmos } from "./maneuverGizmos";
import { toSceneAxes } from "./viewCoordinates";
import { ORBIT_VISUAL_THEME } from "./visualTheme";
import type { ViewerFrame } from "../types/dashboard";
import type { ManeuverInteractionPort, ManeuverInteractionSnapshot, ManeuverEditCommand, ManeuverPreview, ManeuverReference, Vector3 } from "../types/maneuvers";

type Track = ManeuverPreview | ManeuverReference;
type Hit = {time:number; distance:number; x:number; y:number};
type Handle = {id:string; axis:number; sign:number; dx:number; dy:number};
type Anchor = {point:Vector3; basis:[Vector3,Vector3,Vector3]|null; data:Track; frame:ViewerFrame; referencePoint?:Vector3};
type Drag = {pointer:number; x:number; y:number; id:string; axis:number; sign:number; dx:number; dy:number; value:Vector3; time:number;
  reference:string; data:ManeuverReference|null; state:ManeuverInteractionSnapshot; frame:ViewerFrame; canceled:boolean;
  anchor:Anchor; granted:boolean; desired:ManeuverEditCommand|null; writing:Promise<void>|null};
const NS = "http://www.w3.org/2000/svg";
const colors = [ORBIT_VISUAL_THEME.axes.x,ORBIT_VISUAL_THEME.axes.y,ORBIT_VISUAL_THEME.axes.z];
function element<K extends keyof SVGElementTagNameMap>(tag:K, attrs:Record<string,string|number> = {}): SVGElementTagNameMap[K] {
  const value = document.createElementNS(NS,tag);
  for (const [name,content] of Object.entries(attrs)) value.setAttribute(name,String(content));
  return value;
}

/** Keep the actual hit targets mounted across telemetry and gesture updates. */
function reconcile(parent:Element, next:Element): void {
  const key=(e:Element,index:number)=>e.tagName+":"+(e.getAttribute("data-testid") || e.getAttribute("data-node-id") || e.getAttribute("data-handle") || index);
  const existing=new Map(Array.from(parent.children,(child,index)=>[key(child,index),child]));
  const live=new Set<Element>();
  Array.from(next.children).forEach((fresh,index)=>{
    const child=existing.get(key(fresh,index)) || fresh.cloneNode(false) as Element;
    for (const attr of Array.from(child.attributes)) if (!fresh.hasAttribute(attr.name)) child.removeAttribute(attr.name);
    for (const attr of Array.from(fresh.attributes)) if (child.getAttribute(attr.name)!==attr.value) child.setAttribute(attr.name,attr.value);
    if (fresh.children.length) reconcile(child,fresh);
    else if (child.textContent!==fresh.textContent) child.textContent=fresh.textContent;
    live.add(child);
    if (parent.children[index]!==child) parent.insertBefore(child,parent.children[index] || null);
  });
  for (const child of Array.from(parent.children)) if (!live.has(child)) child.remove();
}

/** Projection-only UI: never integrates or writes live spacecraft coordinates. */
export function createManeuverOverlay(root:HTMLElement, canvas:HTMLCanvasElement, camera:THREE.Camera, scene:THREE.Scene,
  getFrame:()=>ViewerFrame|null, port:ManeuverInteractionPort, setDragging:(active:boolean)=>void, report:(error:string)=>void) {
  const svg = element("svg",{"aria-label":"轨道机动节点",class:"maneuver-overlay"});
  Object.assign(svg.style,{position:"absolute",inset:"0",width:"100%",height:"100%",pointerEvents:"none",overflow:"hidden",zIndex:"3"});
  const hint = document.createElement("div");
  hint.className = "maneuver-pick-hint"; hint.dataset.testid = "maneuver-hover"; hint.setAttribute("role","status");
  Object.assign(hint.style,{position:"absolute",pointerEvents:"none",zIndex:"4",display:"none"});
  const choices = document.createElement("div"); choices.className = "maneuver-time-choices";
  Object.assign(choices.style,{position:"absolute",zIndex:"6",display:"none"});
  root.append(svg,hint,choices);
  const gizmos = createManeuverGizmos(scene,camera);
  let state = port.snapshot(), drag:Drag|null = null, down:{pointer:number;x:number;y:number;hits:Hit[]}|null = null;
  let handles = new Map<string,Handle>(), anchors = new Map<string,Anchor>(), disposed = false, finishing = false;
  let transformKey = "", originKey = "", width = 1, height = 1;
  let dirty = true, output: SVGElement = svg;
  const unsubscribe = port.subscribe((next) => {
    const changed = state.instanceId !== next.instanceId || state.contextRevision !== next.contextRevision || state.plan.body_id !== next.plan.body_id;
    state = next; dirty = true;
    if (changed || !next.online || !next.visual || next.gestureOwner && next.gestureOwner !== port.windowId) cancel();
  });
  function permitted(): boolean {
    return state.visual && state.online && state.planningReady && state.capabilities.enabled && !state.awaitingPause && state.effectiveTimeS >= state.runtimeTime
      && (!state.gestureOwner || state.gestureOwner === port.windowId) && !!state.referenceBodyId
      && (!state.active || state.replaceActive);
  }
  function project(point:Vector3,time:number,data:Track,frame:ViewerFrame,stateAt=state,exactReference?:Vector3): {x:number;y:number;world:THREE.Vector3}|null {
    const reference = exactReference || (stateAt.viewReferenceBodyId ? sample(data.times_s,data.tracks_m[stateAt.viewReferenceBodyId],time) : [0,0,0] as Vector3);
    if (!reference) return null;
    const relative = subtract(point,reference), origin = frame.focusOrigin || [0,0,0];
    const world = new THREE.Vector3(...toSceneAxes(relative.map((x,i)=>(x*stateAt.metersToRaw-origin[i]!)*frame.scale) as Vector3));
    const position = world.clone().project(camera);
    if (![position.x,position.y,position.z].every(Number.isFinite) || position.z < -1 || position.z > 1) return null;
    return {x:(position.x+1)*width/2,y:(1-position.y)*height/2,world};
  }
  function trackPoints(data:Track,frame:ViewerFrame,stateAt=state): Array<{time:number;x:number;y:number}|null> {
    const times = new Float64Array(data.times_s);
    return (data.tracks_m[stateAt.plan.body_id] || []).map((p,i) => {
      const point = project(p,times[i]!,data,frame,stateAt); return point ? {time:times[i]!,x:point.x,y:point.y} : null;
    });
  }
  function pick(data:Track|null,frame:ViewerFrame,x:number,y:number,minimum:number,maximum=Infinity,stateAt=state): Hit[] {
    if (!data) return [];
    const points = trackPoints(data,frame,stateAt), hits:Array<Hit & {index:number}> = [];
    for (let i=1;i<points.length;i++) {
      const a=points[i-1],b=points[i];
      if (!a || !b || b.time<minimum || a.time>maximum) continue;
      const dx=b.x-a.x,dy=b.y-a.y,length=dx*dx+dy*dy;
      if (length<1e-10) continue;
      let f=Math.max(0,Math.min(1,((x-a.x)*dx+(y-a.y)*dy)/length));
      const rawTime=a.time+(b.time-a.time)*f, time=Math.max(minimum,Math.min(maximum,rawTime));
      f=(time-a.time)/(b.time-a.time || 1);
      const px=a.x+f*dx,py=a.y+f*dy,distance=Math.hypot(x-px,y-py);
      if (distance<=10 && time>=minimum && time<=maximum) hits.push({time,distance,x:px,y:py,index:i});
    }
    // Pick local distance minima along the polyline, rather than many nearby
    // vertices of the same branch near a projected turning point.
    const minima=hits.filter((hit,i)=>{
      const a=hits[i-1],b=hits[i+1];
      return (!a || a.index!==hit.index-1 || a.distance>=hit.distance-1e-7)
        && (!b || b.index!==hit.index+1 || b.distance>=hit.distance-1e-7);
    });
    return minima.sort((a,b)=>a.distance-b.distance).filter((hit,i,list)=>!list.slice(0,i).some((h)=>Math.abs(h.time-hit.time)<Math.max(1e-6,(data.times_s[1]!-data.times_s[0]!)*1.5)));
  }
  function addTrack(data:Track|null,frame:ViewerFrame,color:string,dashed:boolean,stale:boolean): void {
    if (!data) return;
    const points=trackPoints(data,frame);
    let path="", pen=false;
    for (const p of points) {
      if (!p || p.time<Math.max(state.runtimeTime,state.effectiveTimeS)) { pen=false; continue; }
      path+=(pen?" L ":" M ")+p.x.toFixed(2)+" "+p.y.toFixed(2); pen=true;
    }
    const line=element("path",{d:path,fill:"none",stroke:color,"stroke-width":dashed?1.5:2.5,opacity:stale?0.38:0.95,"data-testid":dashed?"maneuver-reference-track":"maneuver-candidate-track"});
    if (dashed || stale) line.setAttribute("stroke-dasharray",dashed?"5 5":"3 4");
    output.append(line);
  }
  function draw(): void {
    if (disposed) return;
    const frame=getFrame(); width=root.clientWidth; height=root.clientHeight;
    svg.style.display=state.visual?"block":"none";
    if (!state.visual || !frame) { hint.style.display="none"; gizmos.begin(width,height,false); return; }
    camera.updateMatrixWorld();
    const nextTransform=JSON.stringify([frame.focusName,state.viewReferenceBodyId,camera.projectionMatrix.elements,camera.matrixWorld.elements,width,height]);
    if (drag && transformKey && transformKey!==nextTransform) cancel();
    const nextOrigin=JSON.stringify([frame.focusOrigin,frame.scale]);
    if (!dirty && transformKey===nextTransform && originKey===nextOrigin) return;
    dirty=false;
    transformKey=nextTransform; originKey=nextOrigin;
    svg.setAttribute("viewBox","0 0 "+width+" "+height);
    output=element("g"); handles=new Map(); anchors=new Map(); gizmos.begin(width,height,true);
    addTrack(state.reference,frame,"#7c899c",true,!state.referenceFresh);
    addTrack(state.displayPreview,frame,ORBIT_VISUAL_THEME.maneuver,false,state.previewStale);
    for (const [index,segment] of state.plan.segments.entries()) {
      const time=state.effectiveTimeS+segment.start_s;
      let data:Track|null=state.displayPreview, point:Vector3|null=null;
      const node=state.nodes.find((n)=>n.segment_id===segment.id);
      if (node && Math.abs(node.time_s-time)<1e-7) point=node.position_m;
      if ((!node || state.previewStale || Math.abs(node.time_s-time)>=1e-7) && segment.id===state.selectedSegmentId && state.referenceFresh && state.reference) {
        data=state.reference; point=sample(data.times_s,data.tracks_m[state.plan.body_id],time);
      }
      if (!point && data) point=sample(data.times_s,data.tracks_m[state.plan.body_id],time);
      const currentDrag = drag?.id===segment.id ? drag : null;
      let referencePoint = !state.previewStale && node ? node.reference_states?.[state.viewReferenceBodyId]?.position_m : undefined;
      let basis=(!state.previewStale && node ? nodeBasis(node,segment.direction.reference_body_id) : null)
        || state.reference && basisAt(state.reference,state.plan.body_id,segment.direction.reference_body_id,time);
      if (currentDrag) {
        referencePoint=currentDrag.axis<0 ? undefined : currentDrag.anchor.referencePoint;
        data=currentDrag.axis<0 ? currentDrag.data : currentDrag.anchor.data;
        point=currentDrag.axis<0 && data ? sample(data.times_s,data.tracks_m[state.plan.body_id],time) : currentDrag.anchor.point;
        basis=currentDrag.axis<0 && currentDrag.data ? basisAt(currentDrag.data,state.plan.body_id,segment.direction.reference_body_id,time) : currentDrag.anchor.basis;
      }
      if (!point || !data) continue;
      const drawingFrame=currentDrag?.anchor.frame || frame;
      const position=project(point,time,data,drawingFrame,currentDrag?.state || state,referencePoint); if (!position) continue;
      anchors.set(segment.id,{point,basis,data,frame:drawingFrame,referencePoint});
      const selected=segment.id===state.selectedSegmentId;
      gizmos.place(segment.id,{nodeId:segment.id},position.world,position.x,position.y,String(index+1),ORBIT_VISUAL_THEME.maneuver,true,selected,state.previewStale);
      const group=element("g",{"data-node-id":segment.id,class:"maneuver-node",role:"button",tabindex:0,"aria-label":"机动节点 "+(index+1),opacity:0});
      group.style.pointerEvents="all"; group.style.cursor="grab";
      group.append(element("circle",{cx:position.x,cy:position.y,r:selected?10:8,fill:selected?ORBIT_VISUAL_THEME.maneuver:"#ffffff",stroke:ORBIT_VISUAL_THEME.maneuver,"stroke-width":2,opacity:state.previewStale?0.7:1}));
      const label=element("text",{x:position.x,y:position.y+4,"text-anchor":"middle","font-size":11,fill:selected?"#fff":"#805025"});
      label.textContent=String(index+1); group.append(label); output.append(group);
      if (!selected || segment.kind!=="impulse" || segment.direction.mode!=="frame" || segment.direction.frame!=="RTN" || !permitted() || !state.referenceFresh) continue;
      if (!basis) continue;
      const occupied:Array<{x:number;y:number}>=[];
      for (let axis=0;axis<3;axis++) for (const sign of [1,-1]) {
        const direction=new THREE.Vector3(...toSceneAxes(basis[axis]!)).transformDirection(camera.matrixWorldInverse);
        let dx=direction.x*sign,dy=-direction.y*sign,len=Math.hypot(dx,dy);
        if (len<0.15) { const angle=-Math.PI/2+axis*Math.PI/3+(sign<0?Math.PI:0); dx=Math.cos(angle);dy=Math.sin(angle);len=1; }
        dx/=len;dy/=len;
        let hx=position.x+dx*62,hy=position.y+dy*62;
        if (occupied.some((p)=>Math.hypot(p.x-hx,p.y-hy)<27)) {
          for (let attempt=0;attempt<12;attempt++) {
            const angle=axis*Math.PI/3+(sign<0?Math.PI:0)+attempt*Math.PI/6;
            dx=Math.cos(angle);dy=Math.sin(angle);hx=position.x+dx*62;hy=position.y+dy*62;
            if (!occupied.some((p)=>Math.hypot(p.x-hx,p.y-hy)<27)) break;
          }
        }
        occupied.push({x:hx,y:hy});
        output.append(element("line",{x1:position.x,y1:position.y,x2:hx,y2:hy,stroke:colors[axis]!,"stroke-width":1.5}));
        const id=axis+":"+sign,handle=element("g",{"data-handle":id,"data-axis":["R","T","N"][axis]!,"data-sign":sign,class:"maneuver-handle",role:"button",tabindex:0,"aria-label":(sign>0?"+":"−")+["R","T","N"][axis]+" Δv",opacity:0});
        gizmos.place("handle:"+id,{nodeId:segment.id,handleId:id},position.world,hx,hy,(sign>0?"+":"−")+["R","T","N"][axis],colors[axis]!,false);
        handle.style.pointerEvents="all";handle.style.cursor="ew-resize";
        handle.append(element("rect",{x:hx-15,y:hy-12,width:30,height:24,rx:7,fill:"#fff",stroke:colors[axis]!,"stroke-width":2}));
        const text=element("text",{x:hx,y:hy+4,"text-anchor":"middle","font-size":11,fill:colors[axis]!});
        text.textContent=(sign>0?"+":"−")+["R","T","N"][axis];handle.append(text);output.append(handle);
        handles.set(id,{id:segment.id,axis,sign,dx,dy});
      }
    }
    gizmos.end();
    reconcile(svg,output);
  }
  function coordinates(event:PointerEvent): {x:number;y:number} { const rect=root.getBoundingClientRect(); return {x:event.clientX-rect.left,y:event.clientY-rect.top}; }
  function consume(event:Event): void { event.preventDefault();event.stopImmediatePropagation(); }
  function release(pointer:number): void { if (root.hasPointerCapture(pointer)) root.releasePointerCapture(pointer);setDragging(false); }
  async function write(d:Drag): Promise<void> {
    if (d.writing) return d.writing;
    d.writing=(async () => { while (d.desired && !d.canceled && d.granted) { const command=d.desired;d.desired=null;await port.execute(command); } })();
    try { await d.writing; } finally { d.writing=null; }
  }
  async function create(time:number): Promise<void> {
    choices.style.display="none";
    try { await port.addNode(time,"impulse"); } catch (cause) { report(String(cause)); }
  }
  function cancel(): void {
    choices.style.display="none"; hint.style.display="none";
    if (down) { const pointer=down.pointer;down=null;release(pointer); }
    const d=drag; if (!d) return; d.canceled=true;drag=null;release(d.pointer);
    if (d.granted) void port.cancelGesture().catch((cause)=>report(String(cause)));
  }
  async function finish(d:Drag): Promise<void> {
    finishing = true;
    try { if (d.granted) { await write(d); if (!d.canceled) await port.endGesture(); } else d.canceled=true; }
    catch (cause) { report(String(cause)); await port.cancelGesture().catch(()=>{}); }
    finally { if (drag===d) drag=null;finishing=false;release(d.pointer); }
  }
  function pointerdown(event:PointerEvent): void {
    if (event.button!==0 || finishing || !permitted()) return;
    const target=event.target as Element;
    if (target!==canvas && !svg.contains(target)) return;
    const frame=getFrame();if (!frame) return;
    const point=coordinates(event),hit=gizmos.pick(point.x,point.y);
    const handle=hit?.handleId?handles.get(hit.handleId):null;
    const id=hit?.nodeId;
    if (id) {
      consume(event);
      if (id!==state.selectedSegmentId) { void port.execute({op:"select",id}).catch((cause)=>report(String(cause)));return; }
      const segment=state.plan.segments.find((s)=>s.id===id);
      const anchor=anchors.get(id);
      if (!segment || segment.kind!=="impulse" || !state.referenceFresh || !state.reference || !anchor) return;
      const d:Drag={pointer:event.pointerId,...point,id,axis:handle?.axis??-1,sign:handle?.sign??1,dx:handle?.dx??0,dy:handle?.dy??0,
        value:segment.direction.vector.map((x)=>x*segment.delta_v_m_s) as Vector3,time:state.effectiveTimeS+segment.start_s,
        reference:segment.direction.reference_body_id,data:state.reference,state:state,frame:frame,anchor,canceled:false,granted:false,desired:null,writing:null};
      drag=d;root.setPointerCapture(event.pointerId);setDragging(true);
      void port.beginGesture().then(async()=>{d.granted=true;if(d.canceled) await port.cancelGesture();else await write(d);}).catch((cause)=>{report(String(cause));cancel();});
      return;
    }
    const data=state.plan.segments.length ? state.preview : state.referenceFresh?state.reference:null;
    const hits=pick(data,frame,point.x,point.y,Math.max(state.runtimeTime,state.effectiveTimeS));
    if (hits.length) { consume(event);down={pointer:event.pointerId,...point,hits};root.setPointerCapture(event.pointerId);setDragging(true); }
  }
  function pointermove(event:PointerEvent): void {
    const point=coordinates(event),frame=getFrame();
    if (drag && drag.pointer===event.pointerId) {
      consume(event);const d=drag;
      if (d.axis>=0) {
        const value=[...d.value] as Vector3;value[d.axis]=d.value[d.axis]!+((point.x-d.x)*d.dx+(point.y-d.y)*d.dy)*d.sign*(event.shiftKey?0.1:1);
        d.desired={op:"delta",id:d.id,value,reference:d.reference};
      } else {
        const index=d.state.plan.segments.findIndex((s)=>s.id===d.id),previous=d.state.plan.segments[index-1],next=d.state.plan.segments[index+1];
        const minimum=Math.max(d.state.runtimeTime,d.state.effectiveTimeS+(previous?previous.start_s+previous.duration_s+1e-6:0));
        const maximum=next?d.state.effectiveTimeS+next.start_s-1e-6:Infinity;
        const hits=pick(d.data,d.frame,point.x,point.y,minimum,maximum,d.state);
        if (hits.length) { const nearest=hits.sort((a,b)=>Math.abs(a.time-d.time)-Math.abs(b.time-d.time))[0]!;d.time=nearest.time;d.desired={op:"time",id:d.id,time:d.time}; }
      }
      if (d.granted) void write(d).catch((cause)=>{report(String(cause));cancel();});return;
    }
    if (down) { consume(event);return; }
    if (!frame || !permitted() || event.target!==canvas) { hint.style.display="none";return; }
    const hover=pick(state.plan.segments.length?state.preview:state.referenceFresh?state.reference:null,frame,point.x,point.y,Math.max(state.runtimeTime,state.effectiveTimeS));
    hint.style.display=hover.length?"block":"none";
    hint.style.left=Math.min(width-160,point.x+12)+"px";hint.style.top=point.y+16+"px";
    hint.textContent=hover.length>1?"轨道重叠 · 点击选择时刻":hover[0]?"＋节点 · t="+hover[0].time.toFixed(3)+" s":"";
  }
  function pointerup(event:PointerEvent): void {
    if (drag?.pointer===event.pointerId) { consume(event);void finish(drag);return; }
    const click=down;if (!click || click.pointer!==event.pointerId) return;
    consume(event);down=null;release(click.pointer);
    const point=coordinates(event);if (Math.hypot(point.x-click.x,point.y-click.y)>5) return;
    if (click.hits.length===1) { void create(click.hits[0]!.time);return; }
    choices.replaceChildren();choices.style.display="grid";choices.style.left=Math.min(width-180,point.x)+"px";choices.style.top=point.y+"px";
    for (const hit of click.hits.sort((a,b)=>a.time-b.time)) {
      const button=document.createElement("button");button.type="button";button.textContent="t="+hit.time.toFixed(3)+" s";
      button.onclick=()=>void create(hit.time);choices.append(button);
    }
    choices.style.maxHeight=Math.max(60,Math.min(240,height-16))+"px";
    choices.style.overflowY="auto";
    choices.style.top=Math.max(8,Math.min(height-choices.offsetHeight-8,point.y))+"px";
  }
  function key(event:KeyboardEvent): void { if (event.key==="Escape") cancel(); }
  function lostCapture(): void { if (!finishing && (drag || down)) cancel(); }
  root.addEventListener("pointerdown",pointerdown,true);root.addEventListener("pointermove",pointermove,true);root.addEventListener("pointerup",pointerup,true);
  root.addEventListener("pointercancel",cancel);root.addEventListener("lostpointercapture",lostCapture);window.addEventListener("blur",cancel);window.addEventListener("keydown",key);
  return {draw,cancel,dispose() {
    disposed=true;cancel();unsubscribe();gizmos.dispose();svg.remove();hint.remove();choices.remove();
    root.removeEventListener("pointerdown",pointerdown,true);root.removeEventListener("pointermove",pointermove,true);root.removeEventListener("pointerup",pointerup,true);
    root.removeEventListener("pointercancel",cancel);root.removeEventListener("lostpointercapture",lostCapture);window.removeEventListener("blur",cancel);window.removeEventListener("keydown",key);
  }};
}
