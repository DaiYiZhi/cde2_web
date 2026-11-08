// Boundary-only test instrumentation. Does not retain trajectory buffers.
// Injected before the unchanged production Worker bundle in test responses.
export function workerProbe() {
  const rawPost = self.postMessage.bind(self), rawTimeout = self.setTimeout.bind(self);
  let began = 0, input = '', future = null, ordinal = 0;
  const absolute = () => performance.timeOrigin + performance.now();
  self.postMessage = (value, ...args) => {
    if (value?.type === 'viewer_frame' || value?.type === 'event') {
      value.__multi = {at: absolute(), task_begin: began, input, future, ordinal};
    }
    return rawPost(value, ...args);
  };
  self.setTimeout = (callback, delay, ...args) => rawTimeout((...values) => {
    began = absolute(); input = 'timer'; ordinal++;
    return callback(...values);
  }, delay, ...args);
  Object.defineProperty(self, 'onmessage', {configurable: true, set(callback) {
    self.addEventListener('message', event => {
      began = absolute(); input = event.data?.type; ordinal++;
      if (input === 'ingest_binary') {
        const b = event.data.buffer, v = new DataView(b);
        const header = JSON.parse(new TextDecoder().decode(new Uint8Array(b,16,v.getUint32(8,true))));
        future = {id: header.trajectory_id, t0: header.t0, horizon: header.horizon};
      }
      return callback(event);
    });
  }});
}

export function installMultiProbe() {
  const now = () => performance.now(), absolute = () => performance.timeOrigin+now();
  const b = globalThis.__multi = {rows:[], dropped:0, frame:null, commands:[], phase:'setup',
    gl:{bytes:0, calls:0, cpu_ms:0, draw_calls:0, draw_cpu_ms:0}, futures:[]};
  const add = value => {if(b.rows.length < 30000) b.rows.push({phase:b.phase,...value}); else b.dropped++;};
  b.drain = () => ({rows:b.rows.slice(), commands:b.commands.slice(), dropped:b.dropped});
  b.ack = batch => {b.rows.splice(0,batch.rows); b.commands.splice(0,batch.commands);};
  const RawSocket = WebSocket;
  globalThis.WebSocket = class extends RawSocket {
    constructor(...args) {
      super(...args);
      this.addEventListener('message', event => {
        const at = now();
        if (event.data instanceof ArrayBuffer) {
          const data = event.data, view = new DataView(data);
          const header = JSON.parse(new TextDecoder().decode(new Uint8Array(data,16,view.getUint32(8,true))));
          const offset = view.getUint32(12,true);
          const trails = header.trails.map(t => ({...t,
            first:view.getFloat64(offset+32*t.offset,true),
            last:view.getFloat64(offset+32*(t.offset+t.count-1),true)}));
          const row = {kind:'future_ws', at, absolute:performance.timeOrigin+at, bytes:data.byteLength,
            id:header.trajectory_id, t0:header.t0, horizon:header.horizon, dt:header.dt, trails};
          add(row); b.futures.push(row);
          if (b.futures.length > 8) b.futures.shift();
        } else if (typeof event.data === 'string') {
          const raw = event.data, type = /"type"\s*:\s*"([^"]+)"/.exec(raw)?.[1];
          const id = /"request_id"\s*:\s*"([^"]+)"/.exec(raw)?.[1];
          if (type === 'state' || id) add({kind:'ws',at,type,id,chars:raw.length,
            sim_time: type === 'state' ? Number(/"t"\s*:\s*([\d.e+-]+)/.exec(raw)?.[1]) : null,
            sequence:Number(/"sequence"\s*:\s*(\d+)/.exec(raw)?.[1]),
            part:/"kind"\s*:\s*"(chunk|final)"/.exec(raw)?.[1]});
        }
      });
    }
    send(raw) {
      b.commands.push({at:now(),packet:JSON.parse(raw)});
      return super.send(raw);
    }
  };
  const RawWorker = Worker;
  globalThis.Worker = class extends RawWorker {
    set onmessage(callback) {
      super.onmessage = event => {
        const at = now(), data = event.data, probe = data?.__multi;
        callback.call(this,event);
        const end = now();
        if(data?.type === 'viewer_frame') {
          const frame = data.frame;
          const row = {kind:'viewer',at,end,main_callback_ms:end-at,version:frame.version,
            sim_time:frame.simTime,authoritative_time:frame.authoritativeTime,
            future_horizon:frame.futureAvailableHorizon,future_dt:frame.futureDt,ref:frame.refName,
            future_id:probe?.future?.id, worker_post_absolute:probe?.at,
            worker_task_to_post_ms:probe ? probe.at-probe.task_begin : null, worker_input:probe?.input,
            worker_to_main_ms:probe ? performance.timeOrigin+at-probe.at : null,
            segments:frame.futureSegments.map(s=>({idx:s.idx,part:s.part,points:s.points.length/3,bytes:s.points.byteLength})),
            future_bytes:frame.futureSegments.reduce((n,s)=>n+s.points.byteLength,0)};
          b.frame = {version:row.version,future_id:row.future_id,at};
          add(row);
        }
      };
    }
  };
  for (const Class of [globalThis.WebGLRenderingContext,globalThis.WebGL2RenderingContext]) {
    if(!Class) continue;
    for(const name of ['bufferData','bufferSubData']) {
      const original = Class.prototype[name];
      Class.prototype[name] = function(...args) {
        if(!b.gpu){const info=this.getExtension('WEBGL_debug_renderer_info');
          if(info)b.gpu=this.getParameter(info.UNMASKED_RENDERER_WEBGL);}
        const source = args[name==='bufferData'?1:2], start = name==='bufferData'?3:3;
        let bytes = typeof source === 'number' ? source : source?.byteLength || 0;
        if(ArrayBuffer.isView(source) && args.length > start) {
          const offset = args[start] || 0, length = args[start+1] || source.length-offset;
          bytes = length*source.BYTES_PER_ELEMENT;
        }
        const at = now(), result = original.apply(this,args);
        b.gl.cpu_ms += now()-at; b.gl.calls++; b.gl.bytes += bytes;
        return result;
      };
    }
    for(const name of ['drawArrays','drawElements','drawArraysInstanced','drawElementsInstanced']) {
      const original = Class.prototype[name]; if(!original) continue;
      Class.prototype[name] = function(...args) {
        const at=now(), result=original.apply(this,args);
        b.gl.draw_cpu_ms += now()-at; b.gl.draw_calls++;
        return result;
      };
    }
  }
  const rawRaf=requestAnimationFrame.bind(window);
  globalThis.requestAnimationFrame=callback=>rawRaf(timestamp=>{
    const at=now(), before={...b.gl};
    callback(timestamp);
    const end=now();
    if(b.gl.draw_calls !== before.draw_calls || b.gl.calls !== before.calls) {
      const scene=document.querySelector('[data-render-count]');
      add({kind:'draw',at,end,callback_ms:end-at,frame:b.frame,
        frame_version:Number(scene?.dataset.frameVersion),apply_count:Number(scene?.dataset.applyCount),
        render_count:Number(scene?.dataset.renderCount),
        upload_bytes:b.gl.bytes-before.bytes,upload_calls:b.gl.calls-before.calls,
        upload_cpu_ms:b.gl.cpu_ms-before.cpu_ms,draw_calls:b.gl.draw_calls-before.draw_calls,
        draw_api_cpu_ms:b.gl.draw_cpu_ms-before.draw_cpu_ms});
    }
  });
  new PerformanceObserver(list=>{for(const entry of list.getEntries())
    add({kind:'longtask',at:entry.startTime,duration:entry.duration});
  }).observe({type:'longtask',buffered:true});
  b.snapshot=()=>{
    const frame=__rail.stores().get('stream').viewerFrame;
    const state=__rail.state();
    return {at:now(),phase:b.phase,frame:b.frame,gl:{...b.gl},dropped:b.dropped,
      gpu:b.gpu || null,
      future_horizon:frame?.futureAvailableHorizon, future_dt:frame?.futureDt,
      segments:frame?.futureSegments.map(s=>({idx:s.idx,points:s.points.length/3})),
      feedback:state.predictionFeedback,error:state.error,stream_error:__rail.stores().get('stream').lastError,
      preview:state.displayPreview?{complete:state.displayPreview.complete,revision:state.displayPreview.edit_revision,
        coverage:[state.displayPreview.coverage_start_s,state.displayPreview.coverage_end_s],points:state.displayPreview.times_s.length}:null};
  };
}
