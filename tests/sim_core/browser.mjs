import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFile } from "node:fs/promises";
import { setTimeout as delay } from "node:timers/promises";

const require = createRequire(new URL("../../src/frontend/package.json", import.meta.url));
const { chromium } = require("@playwright/test");
if (process.env.CONDA_PREFIX) {
  process.env.LD_LIBRARY_PATH = [process.env.CONDA_PREFIX + "/lib", process.env.LD_LIBRARY_PATH].filter(Boolean).join(":");
  process.env.FONTCONFIG_PATH ||= process.env.CONDA_PREFIX + "/etc/fonts";
}
const url = process.argv[2];
const browser = await chromium.launch({ headless: true, args: ["--enable-unsafe-swiftshader"] });
try {
  const page = await browser.newPage({ viewport: { width: 1100, height: 720 } });
  const errors = [];
  let binary = 0, catalogs = 0, lastTick = 0, craftForecasts = 0;
  page.on("pageerror", e => errors.push(String(e)));
  page.on("websocket", ws => ws.on("framereceived", ({ payload }) => {
    if (typeof payload === "string") {
      if (JSON.parse(payload).type === "init") catalogs++;
    } else if (payload.subarray(0, 8).toString() === "CDE2KIN1") {
      binary++;
      const header = JSON.parse(payload.subarray(24, 24 + payload.readUInt32LE(16)).toString());
      assert.equal(header.total_sim_entities, 10000);
      assert.equal(payload.readUInt32LE(12), 512);
      lastTick = header.tick;
    } else if (payload.subarray(0, 8).toString() === "CDE2FT2\0") {
      const header = JSON.parse(payload.subarray(16,16+payload.readUInt32LE(8)).toString());
      if (header.trails.some(trail => trail.id.startsWith("ent_"))) craftForecasts++;
    }
  }));
  await page.addInitScript(() => {
    window.submittedFrames = 0;
    let previousTime = -1;
    for (const name of ["drawElements", "drawArrays", "drawElementsInstanced", "drawArraysInstanced"]) {
      const original = WebGL2RenderingContext.prototype[name];
      WebGL2RenderingContext.prototype[name] = function (...args) {
        if (this.canvas.closest?.('[data-testid="three-viewer"]') && document.timeline.currentTime !== previousTime) {
          previousTime = document.timeline.currentTime;
          window.submittedFrames++;
        }
        return original.apply(this, args);
      };
    }
  });
  for (let i = 0; i < 80; ++i) {
    if (await fetch(url).then(r => r.ok).catch(() => false)) break;
    await delay(100);
  }
  await page.goto(url);
  await page.getByText("512 displayed · 10000 spacecraft", {exact: true}).waitFor();
  await page.waitForFunction(() => window.submittedFrames > 5);
  const before = { binary, catalogs, lastTick };
  const result = await page.evaluate(async () => {
    const start = performance.now(), draws = window.submittedFrames, gaps = [];
    let previous = await new Promise(requestAnimationFrame);
    while (performance.now() - start < 4000) {
      const now = await new Promise(requestAnimationFrame);
      gaps.push(now - previous);
      previous = now;
    }
    gaps.sort((a, b) => a-b);
    const elapsed = (performance.now()-start)/1000;
    return { elapsed, rafFps: gaps.length/elapsed, submittedFps: (window.submittedFrames-draws)/elapsed,
      medianMs: gaps[Math.floor(gaps.length/2)], p95Ms: gaps[Math.floor(gaps.length*.95)] };
  });
  const stats = { ...result, binaryFrames: binary-before.binary, catalogs: catalogs-before.catalogs,
    simulatedTicks: lastTick-before.lastTick };
  console.log("sim_core Dashboard", JSON.stringify(stats));
  assert.equal(stats.catalogs, 0);
  assert.ok(stats.simulatedTicks > 0 && stats.binaryFrames >= 30);
  assert.ok(stats.rafFps >= 24 && stats.p95Ms <= 100 && stats.submittedFps >= 12, JSON.stringify(stats));
  await page.getByRole("button", { name: "Focus Craft 0", exact: true }).click();
  await page.waitForFunction(() => {
    const stores = document.querySelector("#app").__vue_app__.config.globalProperties.$pinia._s;
    return stores.get("stream").viewerFrame?.focusName === "Craft 0";
  });
  await page.waitForFunction(() => {
    const frame = document.querySelector("#app").__vue_app__.config.globalProperties.$pinia._s.get("stream").viewerFrame;
    return frame.futureSegments.some(segment => segment.idx !== 0 && segment.points.length >= 6);
  });
  assert.ok(craftForecasts > 0);
  // Exercise the bundled editor, including its pause/status handshake.
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.getByRole("button", { name: "使用焦点", exact: true }).click();
  await page.getByRole("button", { name: "暂停并规划", exact: true }).click();
  await page.getByRole("button", { name: "预览 Preview", exact: true }).click();
  const confirm = page.getByRole("button", { name: "确认 执行", exact: true });
  await confirm.click();
  await page.waitForFunction(() => {
    const stores = document.querySelector("#app").__vue_app__.config.globalProperties.$pinia._s;
    return stores.get("maneuvers").currentCraft?.status === "scheduled";
  });
  assert.deepEqual(errors, []);
  const cameraBucket = await page.evaluate(() => {
    const workspace = document.querySelector("#app").__vue_app__.config.globalProperties.$pinia._s.get("workspace");
    workspace.setCameraState({...workspace.cameraState,zoom:1});
    return new Promise(resolve => requestAnimationFrame(()=>resolve(workspace.tessellationUnitsPerPx)));
  });
  const zoomBucket = await page.evaluate(() => {
    const workspace = document.querySelector("#app").__vue_app__.config.globalProperties.$pinia._s.get("workspace");
    workspace.setCameraState({...workspace.cameraState,zoom:1000});
    return new Promise(resolve => requestAnimationFrame(()=>resolve(workspace.tessellationUnitsPerPx)));
  });
  assert.ok(Number.isInteger(Math.log2(zoomBucket)) && [512,1024].includes(cameraBucket/zoomBucket));
  const fixture = await readFile(process.argv[3]);
  const workerUrl = page.workers().find(w => w.url().includes("streamStore.worker"))?.url();
  assert.ok(workerUrl, "bundled stream Worker");
  const measured = await page.evaluate(async ({workerUrl,bytes}) => {
    const buffer = Uint8Array.from(bytes).buffer;
    const header = JSON.parse(new TextDecoder().decode(buffer.slice(16,16+new DataView(buffer).getUint32(8,true))));
    const ship = header.trails.find(t=>t.id.startsWith("ent_"));
    const earth = header.trails.find(t=>t.id==="earth");
    const worker = new Worker(workerUrl,{type:"module"});
    try {
      worker.postMessage({type:"ingest",text:JSON.stringify({type:"init",bodies:header.trails.map(({id,idx})=>({id,idx}))})});
      worker.postMessage({type:"ingest_binary",buffer},[buffer]);
      const results = [];
      for (const zoom of [1,1000]) {
        worker.postMessage({type:"configure",config:{viewExtentOverride:8, referenceBodyIdx:earth.idx,
          defaultTrajectory:{futureHorizon:300000}}});
        worker.postMessage({type:"set_tessellation_scale",unitsPerPx:2**Math.floor(Math.log2(1/(32*zoom)))});
        // The export response is a FIFO barrier after the requested viewer frame.
        const line = await new Promise((resolve,reject) => {
          let points;
          const timeout = setTimeout(()=>reject(Error("production forecast timed out")),5000);
          worker.onmessage = ({data}) => {
            if (data.type === "viewer_frame") points = data.frame.futureSegments.find(s=>s.idx===ship.idx)?.points;
            if (data.type === "export_state" && data.requestId === String(zoom)) {
              clearTimeout(timeout);
              resolve(points);
            }
          };
          worker.postMessage({type:"request_viewer"});
          worker.postMessage({type:"export_state",requestId:String(zoom)});
        });
        let errorPx=0, nearErrorPx=0;
        for (let i=0;i<16384;i++) {
          const E=2*Math.PI*i/16384, x=Math.cos(E)-.92, y=Math.sqrt(1-.92**2)*Math.sin(E);
          let best=Infinity;
          for (let j=3;j<line.length;j+=3) {
            const ax=line[j-3], ay=-line[j-1], dx=line[j]-ax, dy=-line[j+2]-ay;
            const u=Math.max(0,Math.min(1,((x-ax)*dx+(y-ay)*dy)/(dx*dx+dy*dy || 1)));
            best=Math.min(best,(x-ax-u*dx)**2+(y-ay-u*dy)**2);
          }
          const px=Math.sqrt(best)*32*zoom;
          errorPx=Math.max(errorPx,px);
          if (Math.abs(Math.atan2(y,x))<Math.PI/6) nearErrorPx=Math.max(nearErrorPx,px);
        }
        results.push({zoom,nodes:ship.count,vertices:line.length/3,errorPx,nearErrorPx});
      }
      return results;
    } finally { worker.terminate(); }
  }, {workerUrl,bytes:[...fixture]});
  console.log("sim_core FT2 ellipse",JSON.stringify(measured));
  assert.ok(measured[0].nodes >= 24 && measured[0].nodes <= 64 && measured[0].vertices<200);
  assert.ok(measured[1].vertices>measured[0].vertices && measured[1].vertices<=4096);
  assert.ok(measured.every(m=>m.errorPx<.75));
} finally {
  await browser.close();
}
