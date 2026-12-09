import * as THREE from "three";
import { basisAt, nodeBasis, sample, subtract } from "./maneuverGeometry";
import { createManeuverGizmos } from "./maneuverGizmos";
import { createManeuverProjectionCache, pickManeuverProjection } from "./maneuverProjection";
import { createFrameCoalescer } from "./frameCoalescer";
import { toSceneAxes } from "./viewCoordinates";
import { axisColors, type ScenePalette } from "./visualTheme";
import type { SceneRect } from "./sceneSafeArea";
import type { ViewerFrame } from "../types/dashboard";
import type { ManeuverInteractionPort, ManeuverInteractionSnapshot, ManeuverEditCommand, ManeuverPreview, ManeuverReference, Vector3 } from "../types/maneuvers";

type Track = ManeuverPreview | ManeuverReference;
type Hit = {time:number; distance:number; x:number; y:number};
type Handle = {id:string; axis:number; sign:number; dx:number; dy:number};
type PointerInput = {pointer:number; x:number; y:number; shift:boolean; canvas:boolean; inputAt:number};
type Anchor = {point:Vector3; basis:[Vector3,Vector3,Vector3]|null; data:Track; frame:ViewerFrame; referencePoint?:Vector3};
type Drag = {pointer:number; x:number; y:number; id:string; axis:number; sign:number; dx:number; dy:number; value:Vector3; time:number;
  reference:string; data:Track|null; state:ManeuverInteractionSnapshot; frame:ViewerFrame; canceled:boolean;
  anchor:Anchor; granted:boolean; desired:ManeuverEditCommand|null; desiredAt:number; writing:Promise<void>|null};
const NS = "http://www.w3.org/2000/svg";
/** Elements floating over the scene; handles are never placed beneath them. */
const OCCLUDER_SELECTOR = "[data-scene-occluder]";
export interface OverlayView {
  palette: () => ScenePalette;
  /** Unobstructed canvas area (root-relative pixels) that popups stay inside. */
  safeArea: () => SceneRect;
}
function element<K extends keyof SVGElementTagNameMap>(tag:K, attrs:Record<string,string|number> = {}): SVGElementTagNameMap[K] {
  const value = document.createElementNS(NS,tag);
  for (const [name,content] of Object.entries(attrs)) value.setAttribute(name,String(content));
  return value;
}

/** Keep the actual hit targets mounted across telemetry and gesture updates. */
function reconcile(parent:Element, next:Element): void {
  const key=(e:Element,index:number)=>e.tagName+":"+(e.getAttribute("data-testid") || e.getAttribute("data-node-id") || e.getAttribute("data-handle") || index)+":"+(e.getAttribute("data-segment-id") || "");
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
  getFrame:()=>ViewerFrame|null, port:ManeuverInteractionPort, setDragging:(active:boolean)=>void, report:(error:string)=>void, view:OverlayView) {
  const svg = element("svg",{"aria-label":"轨道机动节点",class:"maneuver-overlay"});
  Object.assign(svg.style,{position:"absolute",inset:"0",width:"100%",height:"100%",pointerEvents:"none",overflow:"hidden",zIndex:"3"});
  const hint = document.createElement("div");
  hint.className = "maneuver-pick-hint glass-surface"; hint.dataset.testid = "maneuver-hover"; hint.setAttribute("role","status");
  Object.assign(hint.style,{position:"absolute",pointerEvents:"none",zIndex:"4",display:"none"});
  const choices = document.createElement("div"); choices.className = "maneuver-time-choices glass-surface";
  Object.assign(choices.style,{position:"absolute",zIndex:"6",display:"none"});
  root.append(svg,hint,choices);
  const gizmos = createManeuverGizmos(scene,camera);
  const renderPort = port.readonlyState || port, projectionCache = createManeuverProjectionCache();
  let state = renderPort.snapshot(), drag:Drag|null = null, down:{pointer:number;x:number;y:number;hits:Hit[]}|null = null;
  let handles = new Map<string,Handle>(), anchors = new Map<string,Anchor>(), disposed = false, finishing = false;
  const projection = new THREE.Matrix4(), world = new THREE.Matrix4(), origin = new THREE.Vector3();
  let lastFocus: string | undefined, lastReference = "", lastScale = NaN;
  let width = 1, height = 1;
  let dirty = true, output: SVGElement = svg, gizmosVisible = false;
  let renderedInputAt: number | null = null, inputMeasurements = 0;
  let predictedInputAt: number | null = null, predictionMeasurements = 0;
  const pointerFrames = createFrameCoalescer<PointerInput>(processPointer);
  const unsubscribe = renderPort.subscribe((next) => {
    const changed = state.instanceId !== next.instanceId || state.contextRevision !== next.contextRevision || state.plan.body_id !== next.plan.body_id;
    if (next.displayPreview && next.displayPreview !== state.displayPreview && next.predictionFeedback?.inputToResultMs != null)
      predictedInputAt = performance.now() - next.predictionFeedback.inputToResultMs;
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
  function projectedTrack(data:Track,frame:ViewerFrame,stateAt=state) {
    return projectionCache.get(data,frame,camera,stateAt.plan.body_id,stateAt.viewReferenceBodyId,stateAt.metersToRaw,width,height);
  }
  function pick(data:Track|null,frame:ViewerFrame,x:number,y:number,minimum:number,maximum=Infinity,stateAt=state): Hit[] {
    if (!data) return [];
    return pickManeuverProjection(projectedTrack(data,frame,stateAt),x,y,minimum,maximum,(data.times_s[1] || 0)-(data.times_s[0] || 0));
  }
  function addTrack(data:Track|null,frame:ViewerFrame,color:string,dashed:boolean,stale:boolean,minimum=Math.max(state.runtimeTime,state.effectiveTimeS),tail=false): void {
    if (!data) return;
    const path=projectedTrack(data,frame).path(minimum);
    const line=element("path",{d:path,fill:"none",stroke:color,"stroke-width":dashed?1.5:2.5,opacity:tail?0.2:stale?0.38:0.95,"data-testid":tail?"maneuver-previous-tail":dashed?"maneuver-reference-track":"maneuver-candidate-track"});
    if (dashed || stale) line.setAttribute("stroke-dasharray",dashed?"5 5":"3 4");
    output.append(line);
  }
  /** Returns true when the scene needs a new WebGL frame (gizmos rebuilt or hidden). */
  function draw(): boolean {
    if (disposed) return false;
    const frame=getFrame(), nextWidth=root.clientWidth, nextHeight=root.clientHeight;
    svg.style.display=state.visual?"block":"none";
    if (!state.visual || !frame) {
      hint.style.display="none"; gizmos.begin(width,height,false);
      const changed=gizmosVisible; gizmosVisible=false; return changed;
    }
    camera.updateMatrixWorld();
    const changed = frame.focusName !== lastFocus || state.viewReferenceBodyId !== lastReference
      || nextWidth !== width || nextHeight !== height
      || !projection.equals(camera.projectionMatrix) || !world.equals(camera.matrixWorld);
    if (drag && Number.isFinite(lastScale) && changed) cancel();
    const [x,y,z] = frame.focusOrigin || [0,0,0];
    if (!dirty && !changed && origin.x===x && origin.y===y && origin.z===z && lastScale===frame.scale) return false;
    dirty=false;
    width=nextWidth; height=nextHeight; lastFocus=frame.focusName; lastReference=state.viewReferenceBodyId;
    projection.copy(camera.projectionMatrix); world.copy(camera.matrixWorld); origin.set(x,y,z); lastScale=frame.scale;
    const palette=view.palette(), colors=axisColors(palette);
    svg.setAttribute("viewBox","0 0 "+width+" "+height);
    output=element("g"); handles=new Map(); anchors=new Map(); gizmos.begin(width,height,true,palette.gizmo); gizmosVisible=true;
    addTrack(state.reference,frame,palette.referenceTrack,true,!state.referenceFresh);
    if (state.previousDisplayPreview && state.displayPreview) {
      const coverageEnd=state.displayPreview.times_s.at(-1);
      if (coverageEnd !== undefined) addTrack(state.previousDisplayPreview,frame,palette.maneuver,false,true,
        Math.max(state.runtimeTime,state.effectiveTimeS,coverageEnd),true);
    }
    addTrack(state.displayPreview,frame,palette.maneuver,false,state.previewStale);
    const rootBounds=root.getBoundingClientRect();
    const occluders=Array.from(document.querySelectorAll(OCCLUDER_SELECTOR),(item)=>item.getBoundingClientRect())
      .filter((rect)=>rect.width>0 && rect.height>0)
      .map((rect)=>({left:rect.left-rootBounds.left-20,right:rect.right-rootBounds.left+20,top:rect.top-rootBounds.top-18,bottom:rect.bottom-rootBounds.top+18}));
    const free=(x:number,y:number,occupied:Array<{x:number;y:number}>)=>x>=20 && y>=20 && x<=width-20 && y<=height-20
      && !occluders.some((rect)=>x>=rect.left && x<=rect.right && y>=rect.top && y<=rect.bottom)
      && !occupied.some(p=>Math.hypot(p.x-x,p.y-y)<32);
    function controlPosition(center:{x:number;y:number},dx:number,dy:number,radius:number,occupied:Array<{x:number;y:number}>) {
      const angle=Math.atan2(dy,dx);
      for (const distance of [radius,radius+30,radius+60,radius+90]) for (let attempt=0;attempt<16;attempt++) {
        const offset=Math.ceil(attempt/2)*(attempt%2?1:-1)*Math.PI/8;
        const x=center.x+Math.cos(angle+offset)*distance,y=center.y+Math.sin(angle+offset)*distance;
        if (free(x,y,occupied)) return {x,y};
      }
      return {x:Math.max(20,Math.min(width-20,center.x+dx*radius)),y:Math.max(20,Math.min(height-20,center.y+dy*radius))};
    }
    const occupiedNodes:Array<{x:number;y:number}>=[];
    for (const [index,segment] of state.plan.segments.entries()) {
      const time=state.effectiveTimeS+segment.start_s;
      let data:Track|null=state.displayPreview, point:Vector3|null=null;
      let node=state.nodes.find((n)=>n.segment_id===segment.id && Math.abs(n.time_s-time)<1e-7);
      let nodeStale=state.previewStale;
      if (!node && state.previousDisplayPreview) {
        const previous=state.previousDisplayPreview.nodes.find((n)=>n.segment_id===segment.id && n.plan_id===state.plan.id
          && n.revision===state.plan.revision && Math.abs(n.time_s-time)<1e-7);
        if (previous) { node=previous;data=state.previousDisplayPreview;nodeStale=true; }
      }
      if (node) point=node.position_m;
      // Exact node reference states remain valid together with that node even
      // when the newly displayed local track starts after this earlier event.
      let referencePoint=node?.reference_states?.[state.viewReferenceBodyId]?.position_m;
      let basis=node ? nodeBasis(node,segment.direction.reference_body_id) : null;
      if ((!node || state.previewStale) && segment.id===state.selectedSegmentId && state.referenceFresh && state.reference) {
        const referencePosition=sample(state.reference.times_s,state.reference.tracks_m[state.plan.body_id],time);
        if (referencePosition) {
          data=state.reference;point=referencePosition;referencePoint=undefined;
          basis=basisAt(state.reference,state.plan.body_id,segment.direction.reference_body_id,time);
        }
      }
      if (!point && data) point=sample(data.times_s,data.tracks_m[state.plan.body_id],time);
      const currentDrag = drag?.id===segment.id ? drag : null;
      basis ||= state.reference && basisAt(state.reference,state.plan.body_id,segment.direction.reference_body_id,time);
      if (currentDrag) {
        referencePoint=currentDrag.axis===-1 ? undefined : currentDrag.anchor.referencePoint;
        data=currentDrag.axis===-1 ? currentDrag.data : currentDrag.anchor.data;
        point=currentDrag.axis===-1 && data ? sample(data.times_s,data.tracks_m[state.plan.body_id],time) : currentDrag.anchor.point;
        basis=currentDrag.axis===-1 && currentDrag.data ? basisAt(currentDrag.data,state.plan.body_id,segment.direction.reference_body_id,time) : currentDrag.anchor.basis;
      }
      if (!point || !data) continue;
      const drawingFrame=currentDrag?.anchor.frame || frame;
      const position=project(point,time,data,drawingFrame,currentDrag?.state || state,referencePoint); if (!position) continue;
      anchors.set(segment.id,{point,basis,data,frame:drawingFrame,referencePoint});
      const selected=segment.id===state.selectedSegmentId;
      const original={x:position.x,y:position.y};
      for (let attempt=0;occupiedNodes.some(p=>Math.hypot(p.x-position.x,p.y-position.y)<27) && attempt<48;attempt++) {
        const angle=attempt*Math.PI/4,radius=30*(1+Math.floor(attempt/8));
        position.x=original.x+Math.cos(angle)*radius;position.y=original.y+Math.sin(angle)*radius;
      }
      occupiedNodes.push(position);
      if (position.x!==original.x || position.y!==original.y) output.append(element("line",{x1:original.x,y1:original.y,x2:position.x,y2:position.y,stroke:palette.maneuver}));
      gizmos.place(segment.id,{nodeId:segment.id},position.world,position.x,position.y,String(index+1),palette.maneuver,true,selected,nodeStale);
      const group=element("g",{"data-node-id":segment.id,class:"maneuver-node",role:"button",tabindex:0,"aria-label":"机动节点 "+(index+1),opacity:0});
      group.style.pointerEvents="all"; group.style.cursor="grab";
      group.append(element("circle",{cx:position.x,cy:position.y,r:selected?10:8,fill:selected?palette.maneuver:palette.gizmo.fill,stroke:palette.maneuver,"stroke-width":2,opacity:nodeStale?0.7:1}));
      const label=element("text",{x:position.x,y:position.y+4,"text-anchor":"middle","font-size":11,fill:selected?palette.gizmo.selectedText:palette.maneuver});
      label.textContent=String(index+1); group.append(label); output.append(group);
      const occupiedControls:Array<{x:number;y:number}>=[];
      if (segment.kind==="burn") {
        const endTime=time+segment.duration_s;
        const covers=(track:Track|null|undefined)=>track && track.times_s[0]!<=time && track.times_s.at(-1)!>=endTime;
        const burnData=currentDrag?.axis===-2 ? currentDrag.data : covers(state.displayPreview) ? state.displayPreview : covers(state.previousDisplayPreview) ? state.previousDisplayPreview : state.displayPreview;
        if (burnData) {
          const path=projectedTrack(burnData,drawingFrame,currentDrag?.state || state).path(time,endTime);
          output.append(element("path",{d:path,fill:"none",stroke:palette.maneuver,"stroke-width":selected?7:4,opacity:state.previewStale ? .3 : .65,"data-testid":"maneuver-burn-track","data-segment-id":segment.id}));
          const endPoint=sample(burnData.times_s,burnData.tracks_m[state.plan.body_id],endTime);
          const end=endPoint && project(endPoint,endTime,burnData,drawingFrame,currentDrag?.state || state);
          if (end && selected) {
            let hx=end.x,hy=end.y;
            // Short burns need a separate endpoint target even at an end-on view.
            if (Math.hypot(hx-position.x,hy-position.y)<90) {
              const angle=Math.atan2(hy-position.y,hx-position.x);
              hx=position.x+Math.cos(angle)*96;hy=position.y+Math.sin(angle)*96;
            }
            if (!free(hx,hy,occupiedNodes)) {
              const distance=Math.hypot(hx-position.x,hy-position.y) || 1;
              const placed=controlPosition(position,(hx-position.x)/distance,(hy-position.y)/distance,96,occupiedNodes);
              hx=placed.x;hy=placed.y;
            }
            occupiedControls.push({x:hx,y:hy});
            output.append(element("line",{x1:end.x,y1:end.y,x2:hx,y2:hy,stroke:palette.maneuver,"stroke-dasharray":"3 3"}));
            const endpoint=element("g",{"data-testid":"maneuver-burn-end","data-node-id":segment.id,role:"button",tabindex:0,"aria-label":"拖动关机时刻",opacity:0});
            endpoint.style.pointerEvents="all";endpoint.style.cursor="grab";
            endpoint.append(element("rect",{x:hx-16,y:hy-12,width:32,height:24}));output.append(endpoint);
            gizmos.place("end:"+segment.id,{nodeId:segment.id,handleId:"duration"},end.world,hx,hy,"关",palette.maneuver,false);
            handles.set("duration",{id:segment.id,axis:-2,sign:1,dx:0,dy:0});
          }
        }
      }
      if (!selected || segment.direction.mode!=="frame" || segment.direction.frame!=="RTN" || !permitted() || !state.referenceFresh) continue;
      if (!basis) continue;
      const occupied=[...occupiedControls,...occupiedNodes.filter(p=>p!==position)];
      for (let axis=0;axis<3;axis++) for (const sign of [1,-1]) {
        const direction=new THREE.Vector3(...toSceneAxes(basis[axis]!)).transformDirection(camera.matrixWorldInverse);
        let dx=direction.x*sign,dy=-direction.y*sign,len=Math.hypot(dx,dy);
        if (len<0.15) { const angle=-Math.PI/2+axis*Math.PI/3+(sign<0?Math.PI:0); dx=Math.cos(angle);dy=Math.sin(angle);len=1; }
        dx/=len;dy/=len;
        let hx=position.x+dx*62,hy=position.y+dy*62;
        if (!free(hx,hy,occupied)) {
          const placed=controlPosition(position,dx,dy,62,occupied);hx=placed.x;hy=placed.y;
          const length=Math.hypot(hx-position.x,hy-position.y) || 1;dx=(hx-position.x)/length;dy=(hy-position.y)/length;
        }
        occupied.push({x:hx,y:hy});
        output.append(element("line",{x1:position.x,y1:position.y,x2:hx,y2:hy,stroke:colors[axis]!,"stroke-width":1.5}));
        const id=axis+":"+sign,handle=element("g",{"data-handle":id,"data-axis":["R","T","N"][axis]!,"data-sign":sign,class:"maneuver-handle",role:"button",tabindex:0,"aria-label":(sign>0?"+":"−")+["R","T","N"][axis]+(segment.kind==="burn"?" 燃烧方向":" Δv"),opacity:0});
        gizmos.place("handle:"+id,{nodeId:segment.id,handleId:id},position.world,hx,hy,(sign>0?"+":"−")+["R","T","N"][axis],colors[axis]!,false);
        handle.style.pointerEvents="all";handle.style.cursor="ew-resize";
        handle.append(element("rect",{x:hx-15,y:hy-12,width:30,height:24,rx:7,fill:palette.gizmo.fill,stroke:colors[axis]!,"stroke-width":2}));
        const text=element("text",{x:hx,y:hy+4,"text-anchor":"middle","font-size":11,fill:colors[axis]!});
        text.textContent=(sign>0?"+":"−")+["R","T","N"][axis];handle.append(text);output.append(handle);
        handles.set(id,{id:segment.id,axis,sign,dx,dy});
      }
    }
    gizmos.end();
    reconcile(svg,output);
    if (renderedInputAt !== null) {
      // This measures input delivery through applied edit and visible geometry
      // submission, not GPU scanout. Bound retained diagnostic entries.
      if (++inputMeasurements > 512) { performance.clearMeasures("cde2.maneuver.input-to-render"); inputMeasurements = 1; }
      performance.measure("cde2.maneuver.input-to-render",{start:renderedInputAt,end:performance.now()});
      renderedInputAt = null;
    }
    if (predictedInputAt !== null) {
      if (++predictionMeasurements > 512) { performance.clearMeasures("cde2.maneuver.prediction-input-to-render"); predictionMeasurements = 1; }
      performance.measure("cde2.maneuver.prediction-input-to-render",{start:Math.max(0,predictedInputAt),end:performance.now()});
      predictedInputAt = null;
    }
    return true;
  }
  function coordinates(event:PointerEvent): {x:number;y:number} { const rect=root.getBoundingClientRect(); return {x:event.clientX-rect.left,y:event.clientY-rect.top}; }
  function consume(event:Event): void { event.preventDefault();event.stopImmediatePropagation(); }
  function release(pointer:number): void { if (root.hasPointerCapture(pointer)) root.releasePointerCapture(pointer);setDragging(false); }
  async function write(d:Drag): Promise<void> {
    if (d.writing) return d.writing;
    d.writing=(async () => { while (d.desired && !d.canceled && d.granted) {
      const command=d.desired, inputAt=d.desiredAt;d.desired=null;await port.execute(command);
      if (!d.canceled) { renderedInputAt=inputAt;dirty=true; }
    } })();
    try { await d.writing; } finally { d.writing=null; }
  }
  async function create(time:number): Promise<void> {
    choices.style.display="none";
    try { await port.addNode(time,state.placementKind); } catch (cause) { report(String(cause)); }
  }
  function cancel(): void {
    pointerFrames.clear();
    renderedInputAt = null;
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
    pointerFrames.clear();
    const frame=getFrame();if (!frame) return;
    const point=coordinates(event),hit=gizmos.pick(point.x,point.y);
    const handle=hit?.handleId?handles.get(hit.handleId):null;
    const id=hit?.nodeId;
    if (id) {
      consume(event);
      if (id!==state.selectedSegmentId) { void port.execute({op:"select",id}).catch((cause)=>report(String(cause)));return; }
      const segment=state.plan.segments.find((s)=>s.id===id);
      const anchor=anchors.get(id);
      if (!segment || !state.referenceFresh || !state.reference || !anchor) return;
      if (handle?.axis===-2 && !state.preview) { report("请等待最新预览，再拖动关机时刻");return; }
      const axis=handle?.axis??-1;
      const d:Drag={pointer:event.pointerId,...point,id,axis:handle?.axis??-1,sign:handle?.sign??1,dx:handle?.dx??0,dy:handle?.dy??0,
        value:segment.direction.vector.map((x)=>x*(segment.kind==="burn"?1:segment.delta_v_m_s)) as Vector3,time:state.effectiveTimeS+segment.start_s+(axis===-2?segment.duration_s:0),
        reference:segment.direction.reference_body_id,data:axis===-2?state.preview:state.reference,state:state,frame:frame,anchor,canceled:false,granted:false,desired:null,desiredAt:0,writing:null};
      drag=d;root.setPointerCapture(event.pointerId);setDragging(true);
      void port.beginGesture().then(async()=>{d.granted=true;if(d.canceled) await port.cancelGesture();else await write(d);}).catch((cause)=>{report(String(cause));cancel();});
      return;
    }
    const data=state.plan.segments.length ? state.preview : state.referenceFresh?state.reference:null;
    const hits=pick(data,frame,point.x,point.y,Math.max(state.runtimeTime,state.effectiveTimeS));
    if (hits.length) { consume(event);down={pointer:event.pointerId,...point,hits};root.setPointerCapture(event.pointerId);setDragging(true); }
  }
  function pointermove(event:PointerEvent): void {
    if (drag?.pointer===event.pointerId || down) consume(event);
    if (down) return;
    pointerFrames.push({...coordinates(event),pointer:event.pointerId,shift:event.shiftKey,canvas:event.target===canvas,inputAt:performance.now()});
  }
  function processPointer(point:PointerInput): void {
    const frame=getFrame();
    if (drag && drag.pointer===point.pointer) {
      const d=drag;
      const index=d.state.plan.segments.findIndex((s)=>s.id===d.id),segment=d.state.plan.segments[index]!,previous=d.state.plan.segments[index-1],next=d.state.plan.segments[index+1];
      if (d.axis>=0) {
        const value=[...d.value] as Vector3;value[d.axis]=d.value[d.axis]!+((point.x-d.x)*d.dx+(point.y-d.y)*d.dy)*d.sign*(point.shift?0.1:1)*(segment.kind==="burn"?.01:1);
        if (segment.kind==="impulse" || Math.hypot(...value)>1e-10) d.desired={op:segment.kind==="burn"?"direction":"delta",id:d.id,value,reference:d.reference};
      } else {
        const start=d.state.effectiveTimeS+segment.start_s;
        const minimum=d.axis===-2?start+.001:Math.max(d.state.runtimeTime,d.state.effectiveTimeS+(previous?previous.start_s+previous.duration_s+1e-6:0));
        const maximum=next?d.state.effectiveTimeS+next.start_s-(d.axis===-2?0:segment.duration_s)-1e-6:Infinity;
        const hits=pick(d.data,d.frame,point.x,point.y,minimum,maximum,d.state);
        if (hits.length) {
          const nearest=hits.sort((a,b)=>Math.abs(a.time-d.time)-Math.abs(b.time-d.time))[0]!;d.time=nearest.time;
          d.desired=d.axis===-2?{op:"duration",id:d.id,duration:d.time-start}:{op:"time",id:d.id,time:d.time};
        }
      }
      if (d.desired) d.desiredAt=point.inputAt;
      if (d.granted) void write(d).catch((cause)=>{report(String(cause));cancel();});return;
    }
    if (!frame || !permitted() || !point.canvas) { hint.style.display="none";return; }
    const hover=pick(state.plan.segments.length?state.preview:state.referenceFresh?state.reference:null,frame,point.x,point.y,Math.max(state.runtimeTime,state.effectiveTimeS));
    hint.style.display=hover.length?"block":"none";
    const hintAt=insideSafe(point.x+12,point.y+16,160,28);
    hint.style.left=hintAt.x+"px";hint.style.top=hintAt.y+"px";
    hint.textContent=hover.length>1?"轨道重叠 · 点击选择时刻":hover[0]?"＋"+(state.placementKind==="burn"?"燃烧节点":"脉冲节点")+" · t="+hover[0].time.toFixed(3)+" s":"";
  }
  /** Keeps a popup of the given size inside the unobstructed area, so no panel covers it. */
  function insideSafe(x:number,y:number,popupWidth:number,popupHeight:number): {x:number;y:number} {
    const safe=view.safeArea();
    return {x:Math.max(safe.x+8,Math.min(safe.x+safe.width-popupWidth-8,x)),y:Math.max(safe.y+8,Math.min(safe.y+safe.height-popupHeight-8,y))};
  }
  function pointerup(event:PointerEvent): void {
    if (drag?.pointer===event.pointerId) { consume(event);pointerFrames.flush();void finish(drag);return; }
    const click=down;if (!click || click.pointer!==event.pointerId) return;
    consume(event);down=null;release(click.pointer);
    const point=coordinates(event);if (Math.hypot(point.x-click.x,point.y-click.y)>5) return;
    if (click.hits.length===1) { void create(click.hits[0]!.time);return; }
    choices.replaceChildren();choices.style.display="grid";
    for (const hit of click.hits.sort((a,b)=>a.time-b.time)) {
      const button=document.createElement("button");button.type="button";button.textContent="t="+hit.time.toFixed(3)+" s";
      button.onclick=()=>void create(hit.time);choices.append(button);
    }
    const safe=view.safeArea();
    choices.style.maxHeight=Math.max(60,Math.min(240,safe.height-16))+"px";
    choices.style.overflowY="auto";
    const choicesAt=insideSafe(point.x,point.y,Math.max(160,choices.offsetWidth),choices.offsetHeight);
    choices.style.left=choicesAt.x+"px";choices.style.top=choicesAt.y+"px";
  }
  function key(event:KeyboardEvent): void { if (event.key==="Escape") cancel(); }
  function lostCapture(): void { if (!finishing && (drag || down)) cancel(); }
  root.addEventListener("pointerdown",pointerdown,true);root.addEventListener("pointermove",pointermove,true);root.addEventListener("pointerup",pointerup,true);
  root.addEventListener("pointercancel",cancel);root.addEventListener("lostpointercapture",lostCapture);window.addEventListener("blur",cancel);window.addEventListener("keydown",key);
  return {draw,cancel,refreshPalette() { gizmos.clearTextures(); dirty=true; },dispose() {
    disposed=true;cancel();unsubscribe();gizmos.dispose();svg.remove();hint.remove();choices.remove();
    root.removeEventListener("pointerdown",pointerdown,true);root.removeEventListener("pointermove",pointermove,true);root.removeEventListener("pointerup",pointerup,true);
    root.removeEventListener("pointercancel",cancel);root.removeEventListener("lostpointercapture",lostCapture);window.removeEventListener("blur",cancel);window.removeEventListener("keydown",key);
  }};
}
