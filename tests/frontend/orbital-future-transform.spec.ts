import { expect, test, type Page } from "../../src/frontend/test-support/playwright";

type Packet = Record<string, any>;
type Sample = {
  frame: {
    fitExtent: number;
    scale: number;
    simTime: number;
    positionsAreFloat32: boolean;
    bodyPositions: number[];
    renderOrigin: number[];
    futureSegments: Array<{ idx: number; part: number; points: number[] }>;
    previewBodyIdx: number[];
    previewBodyPositions: number[];
    previewBodyVelocities: number[];
  };
  snapshot: Packet;
  displayBodyOrbit: Packet;
  futureBytes: number;
};

async function openWorker(page: Page, patches = false) {
  await page.goto("/static/");
  await page.evaluate(async patches => {
    const path = "/static/src/domain/viewerTrailDelivery.ts";
    const { TrailPatchReader } = await import(path);
    const reader = new TrailPatchReader();
    const worker = new Worker("/static/src/workers/streamStore.worker.ts", { type: "module" });
    if (patches) worker.postMessage({ type: "enable_trail_patches" });
    let latestFrame: any;
    let futureBytes = 0;
    let displayBodyOrbit: any;
    let serial = 0;
    let failure: Error | undefined;
    const pending = new Map<string, { resolve: (value: any) => void; reject: (error: Error) => void; timer: number }>();
    const fail = (error: Error) => {
      failure = error;
      for (const entry of pending.values()) {
        clearTimeout(entry.timer);
        entry.reject(error);
      }
      pending.clear();
    };
    worker.onerror = (event) => fail(Error(event.message));
    worker.onmessage = ({ data }) => {
      if (data.type === "parse_error") fail(Error(data.error));
      if (data.type === "viewer_frame") {
        latestFrame = data.frame;
        futureBytes = latestFrame.futureSegments.reduce((n: number, s: any) => n + s.points.byteLength, 0);
        if (patches) latestFrame.futureSegments = reader.decode(latestFrame.futureSegments);
      }
      if (data.type === "table_frame") displayBodyOrbit = data.displayBodyOrbit;
      if (data.type !== "export_state") return;
      const entry = pending.get(data.requestId);
      if (!entry) return;
      clearTimeout(entry.timer);
      pending.delete(data.requestId);
      entry.resolve({
        frame: {
          fitExtent: latestFrame.fitExtent,
          scale: latestFrame.scale,
          simTime: latestFrame.simTime,
          positionsAreFloat32: latestFrame.futureSegments.every((segment: any) => segment.points instanceof Float32Array),
          bodyPositions: Array.from(latestFrame.bodyPositions),
          renderOrigin: latestFrame.renderOrigin,
          futureSegments: latestFrame.futureSegments.map((segment: any) => ({
            idx: segment.idx, part: segment.part, points: Array.from(segment.points),
          })),
          previewBodyIdx: latestFrame.previewBodyIdx,
          previewBodyPositions: Array.from(latestFrame.previewBodyPositions),
          previewBodyVelocities: Array.from(latestFrame.previewBodyVelocities),
        },
        snapshot: data.snapshot,
        displayBodyOrbit,
        futureBytes,
      });
    };
    const send = (message: any) => {
      if (message.type !== "test_binary_future") {
        worker.postMessage(message);
        return;
      }
      const packet = message.packet;
      const width = message.hermite ? 7 : 4;
      const values: number[] = [];
      const trails = packet.trails.map((trail: any) => {
        const { points, ...metadata } = trail;
        const offset = values.length / width;
        for (const point of points) values.push(...point);
        return { ...metadata, offset, count: points.length };
      });
      const header = new TextEncoder().encode(JSON.stringify({ ...packet, trails }));
      const offset = Math.ceil((16 + header.length) / 8) * 8;
      const buffer = new ArrayBuffer(offset + values.length * 8);
      const bytes = new Uint8Array(buffer);
      bytes.set(new TextEncoder().encode(message.hermite ? "CDE2FT2\0" : "CDE2FT1\0"));
      const view = new DataView(buffer);
      view.setUint32(8, header.length, true);
      view.setUint32(12, offset, true);
      bytes.set(header, 16);
      values.forEach((value, index) => view.setFloat64(offset + index * 8, value, true));
      worker.postMessage({ type: "ingest_binary", buffer }, [buffer]);
    };
    (window as any).__futureTransformProbe = {
      sample(messages: any[]) {
        if (failure) return Promise.reject(failure);
        const requestId = `future-transform-${++serial}`;
        return new Promise((resolve, reject) => {
          const timer = window.setTimeout(() => {
            pending.delete(requestId);
            reject(Error("future transform worker timeout"));
          }, 5000);
          pending.set(requestId, { resolve, reject, timer });
          for (const message of messages) send(message);
          // export_state is a FIFO barrier after the explicit complete frame.
          // init/configure may also emit frames, so waiting for any frame is insufficient.
          worker.postMessage({ type: "request_viewer" });
          worker.postMessage({ type: "request_table" });
          worker.postMessage({ type: "export_state", requestId });
        });
      },
      poisonReceivedGeometry() {
        for (const segment of latestFrame.futureSegments) segment.points.fill(999);
      },
      close() { worker.terminate(); },
    };
  }, patches);
}

function ingest(packet: Packet) { return { type: "ingest", text: JSON.stringify(packet) }; }
function configure(config: Packet) { return { type: "configure", config }; }
function sample(page: Page, messages: Packet[] = []): Promise<Sample> {
  return page.evaluate(messages => (window as any).__futureTransformProbe.sample(messages), messages);
}
function line(result: Sample, idx: number, part = 0) {
  const segment = result.frame.futureSegments.find(segment => segment.idx === idx && segment.part === part);
  expect(segment).toBeDefined();
  return segment!.points;
}
function xs(result: Sample, idx = 0, part = 0) {
  return line(result, idx, part).filter((_, index) => index % 3 === 0);
}
const f32 = (values: number[]) => Array.from(new Float32Array(values));
test("adaptive FT1 keeps its independent knots and aligns a moving reference", async ({page}) => {
  await openWorker(page);
  const bodies = [{idx: 0, id: "earth"}, {idx: 1, id: "ship"}];
  const knots = [0, .125, .25, 1, 3, 5, 8];
  const result = await sample(page, [
    ingest({type: "init", G: 1, bodies}),
    configure({...defaultConfig, referenceBodyIdx: 0, defaultTrajectory: {futureSamples: 2, futureHorizon: 1}}),
    ingest({type:"state", t:0, bodies: bodies.map((b,i) => ({...b,x:100+i,y:0,z:0}))}),
    {type:"test_binary_future", packet:{t0:0, horizon:8, sampling_kind:"sim-core-adaptive-v1",
      future_mode:"adaptive_turns", trails:[
        {...bodies[0],points:[[0,100,0,0],[8,116,0,0]]},
        {...bodies[1],points:knots.map(t => [t,101+3*t,0,0])},
      ]}},
  ]);
  expect(xs(result,1)).toEqual(knots.map(t => 1+t));
  const restored = await sample(page, [{type:"import_state",snapshot:result.snapshot}]);
  expect(xs(restored,1)).toEqual(xs(result,1));
});
const defaultConfig = {
  viewExtentOverride: 8,
  viewerIntervalMs: 60_000,
  tableIntervalMs: 60_000,
  defaultTrajectory: { futureHorizon: 10, futureSamples: 64 },
};

test("FT2 reference interpolation and impulse tangents survive independent grids", async ({page}) => {
  await openWorker(page);
  const bodies = [{idx:0,id:"earth"}, {idx:1,id:"ship"}];
  const linear = (t: number, p: number, v: number) => [t,p,0,0,v,0,0];
  const packet = (tracks: number[][][]) => ({type:"test_binary_future",hermite:true,packet:{t0:0,
    sampling_kind:"sim-core-adaptive-hermite-v2",trails:tracks.map((points,i) => ({...bodies[i],points}))}});
  const track = [linear(0,10,1),linear(1,11,1),linear(1,11,-2),linear(2,9,-2)];
  const start = await sample(page,[ingest({type:"init",bodies}),configure({...defaultConfig,referenceBodyIdx:0}),
    packet([[linear(0,8,0),linear(2,8,0)],track])]);
  expect(xs(start,1)).toEqual([2,3,1]);
  expect(start.frame.futureSegments.filter(s=>s.idx===1)).toHaveLength(1);
  const jump = track.map(row=>[...row]);
  jump[2]![1] = 21; jump[3]![1] = 19;
  const split = await sample(page,[packet([[linear(0,8,0),linear(2,8,0)],jump])]);
  expect(xs(split,1)).toEqual([2,3]);
  expect(xs(split,1,1)).toEqual([13,11]);
  const crossing = await sample(page,[packet([track,[linear(0,20,0),linear(2,20,0)]])]);
  expect(xs(crossing,1)).toEqual([10,9,11]);

  const h = 2*Math.PI/32;
  const circle = Array.from({length:33},(_,i)=>[i*h,Math.cos(i*h),Math.sin(i*h),0,-Math.sin(i*h),Math.cos(i*h),0]);
  await sample(page,[packet([circle,[linear(0,0,0),linear(2*Math.PI,0,0)]])]);
  let maxError = 0;
  for (let i=0;i<32;i++) {
    const t = (i+.5)*h;
    const frame = (await sample(page,[{type:"set_seek_preview",targetTime:t}])).frame;
    const j = frame.previewBodyIdx.indexOf(1)*3;
    expect(j).toBeGreaterThanOrEqual(0);
    maxError = Math.max(maxError,Math.hypot(frame.previewBodyPositions[j]!+Math.cos(t),
      frame.previewBodyPositions[j+2]!-Math.sin(t)));
  }
  const linearError = 1-Math.cos(h/2);
  console.log("FT2 reference midpoint", {linearError,maxError,improvement:linearError/maxError});
  expect(maxError*1000).toBeLessThan(linearError);
});

test("FT2 screen-space flattening resolves S curves and zoomed eccentric periapsis", async ({page}) => {
  await openWorker(page);
  const body = {idx:0,id:"ship"};
  const packet = (points: number[][]) => ({type:"test_binary_future",hermite:true,packet:{
    t0:0,sampling_kind:"sim-core-adaptive-hermite-v2",trails:[{...body,points}]}});
  const tolerance = (zoom: number) => 2**Math.floor(Math.log2(1/(32*zoom)));
  const zoomCamera = (zoom: number) => ({type:"set_tessellation_scale",unitsPerPx:tolerance(zoom)});
  const s = await sample(page,[ingest({type:"init",bodies:[body]}),configure(defaultConfig),zoomCamera(1),
    packet([[0,0,0,0,1,6,0],[1,1,0,0,1,6,0]])]);
  expect(line(s,0).length).toBeGreaterThan(9);
  expect(Math.max(...line(s,0))).toBeGreaterThan(.5);
  expect(Math.min(...line(s,0))).toBeLessThan(-.5);

  // Nonuniform physical times and exact Kepler velocities on a whole ellipse.
  const ecc = .92, minor = Math.sqrt(1-ecc*ecc);
  const oracle = (E: number) => [Math.cos(E)-ecc,minor*Math.sin(E)];
  const points = Array.from({length:65},(_,i) => {
    const E = i*2*Math.PI/64, [x,y] = oracle(E), dt = 1-ecc*Math.cos(E);
    return [E-ecc*Math.sin(E),x!,y!,0,-Math.sin(E)/dt,minor*Math.cos(E)/dt,0];
  });
  const raw = packet(points);
  const counts: number[] = [];
  for (const zoom of [1,1000]) {
    const data = await sample(page,[zoomCamera(zoom),raw]);
    const p = line(data,0);
    let errorPx = 0, near = 0;
    for (let j=0;j<p.length;j+=3) if (p[j]! > .065) near++;
    // Direct distance from independent analytical positions to the rendered
    // polyline, including both sides of periapsis and the remote apoapsis.
    for (let i=0;i<8192;i++) {
      const E = (i+.5)*2*Math.PI/8192, [x,y] = oracle(E);
      let best = Infinity;
      for (let j=3;j<p.length;j+=3) {
        const ax=p[j-3]!, ay=-p[j-1]!, dx=p[j]!-ax, dy=-p[j+2]!-ay;
        const u=Math.max(0,Math.min(1,((x!-ax)*dx+(y!-ay)*dy)/(dx*dx+dy*dy || 1)));
        best=Math.min(best,(x!-ax-u*dx)**2+(y!-ay-u*dy)**2);
      }
      errorPx=Math.max(errorPx,Math.sqrt(best)*32*zoom);
    }
    console.log("FT2 ellipse", {zoom,vertices:p.length/3,near,errorPx});
    counts.push(near);
    if (zoom===1) expect(p.length/3).toBeLessThan(200);
    expect(p.length/3).toBeLessThanOrEqual(4096);
    expect(errorPx).toBeLessThan(.75);
  }
  expect(counts[1]!).toBeGreaterThan(counts[0]!);
});

test.afterEach(async ({ page }) => {
  await page.evaluate(() => (window as any).__futureTransformProbe?.close());
});

test("display clock coalesces a slow viewer through its next animation frame", async ({page}) => {
  await page.goto("/static/");
  const reports = await page.evaluate(async () => {
    const worker = new Worker("/static/src/workers/streamStore.worker.ts", { type: "module" });
    const frames: Array<{ sequence: number; time: number }> = [];
    const post = (message: Record<string, unknown>) => worker.postMessage(message);
    const barrier = () => new Promise<void>(resolve => {
      const requestId = crypto.randomUUID();
      const receive = ({ data }: MessageEvent) => {
        if (data.type === "export_state" && data.requestId === requestId) {
          worker.removeEventListener("message", receive);
          resolve();
        }
      };
      worker.addEventListener("message", receive);
      post({ type: "export_state", requestId });
    });
    const settled = async () => {
      await barrier();
      await new Promise(resolve => setTimeout(resolve, 60)); // beyond configured 16 ms timer
      await barrier();
      return frames.slice();
    };
    worker.onmessage = ({ data }) => {
      if (data.type === "viewer_frame") frames.push({ sequence: data.sequence, time: data.frame.simTime });
    };
    const state = (t: number) => post({ type: "ingest", text: JSON.stringify({
      type: "state", t, bodies: [{ idx: 0, body_id: "ship", x: t, y: 0, z: 0 }],
    }) });
    try {
      post({ type: "enable_trail_patches", displayClock: true });
      post({ type: "configure", config: { viewerIntervalMs: 16, tableIntervalMs: 60_000 } });
      post({ type: "ingest", text: JSON.stringify({ type: "init", bodies: [{ idx: 0, id: "ship" }] }) });
      await barrier();
      const baseline = frames.at(-1)!;
      frames.length = 0;
      for (let t = 1; t <= 30; t++) state(t);
      post({ type: "viewer_frame_ack", sequence: baseline.sequence - 1 });
      const blocked = await settled();
      post({ type: "viewer_frame_ack", sequence: baseline.sequence });
      const afterAck = await settled();
      state(31);
      post({ type: "request_viewer" });
      await barrier();
      const forced = frames.at(-1)!;
      state(32);
      post({ type: "viewer_frame_ack", sequence: afterAck[0]!.sequence });
      const afterStaleAck = await settled();
      post({ type: "viewer_frame_ack", sequence: forced.sequence });
      const last = await settled();
      post({ type: "viewer_frame_ack", sequence: last.at(-1)!.sequence });
      return { blocked, afterAck, forced, afterStaleAck, last, idle: await settled() };
    } finally { worker.terminate(); }
  });
  expect(reports.blocked).toEqual([]);
  expect(reports.afterAck.map(x => x.time)).toEqual([30]);
  expect(reports.forced.time).toBe(31);
  expect(reports.afterStaleAck.map(x => x.time)).toEqual([30, 31]);
  expect(reports.last.map(x => x.time)).toEqual([30, 31, 32]);
  expect(reports.idle).toEqual(reports.last);
});

test("long forecasts retain their vertices across live anchors and refresh reference fallback", async ({page}) => {
  await openWorker(page, true);
  const bodies = [{ idx: 0, id: "earth" }, { idx: 1, id: "ship" }];
  const live = (t: number, earthX: number, shipX: number) => ingest({ type: "state", t, bodies:
    bodies.map((b,i) => ({ ...b, x: i ? shipX : earthX, y: 0, z: 0, vx: 0, vy: 0, vz: 0 })) });
  const grid = (n: number, x: number) => Array.from({ length: n }, (_, t) => [t, x+t, 0, 0]);
  const forecast = (n: number) => ingest({ type: "future_trails", t: 0, horizon: 64, trails: [
    {idx: 0, id: "earth", points: grid(n, 20)}, {idx: 1, id: "ship", points: grid(65, 120)},
  ] });
  await sample(page, [configure({ ...defaultConfig, referenceBodyIdx: 0, defaultTrajectory: {futureSamples: 100, futureHorizon: 100} }),
    ingest({ type: "init", G: 1, bodies }), live(.125, 20.125, 230.125), forecast(65)]);
  const moving = await sample(page, [live(.25, 20.25, 235.25)]);
  expect(xs(moving, 1)).toEqual([215, ...Array(64).fill(100)]);
  expect(moving.frame.previewBodyIdx).toEqual([]);
  expect(moving.futureBytes).toBeLessThanOrEqual(24);
  const stable = await sample(page);
  expect(stable.futureBytes).toBe(0);
  const fallback = await sample(page, [forecast(8), live(.5, 30, 235.5)]);
  expect(xs(fallback, 1).at(-1)).toBe(154);
  const changed = await sample(page, [live(.75, 40, 235.75), {type:"set_seek_preview", targetTime:0}]);
  expect(xs(changed, 1)[0]).toBe(215);
  expect(xs(changed, 1).at(-1)).toBe(144);
  expect(changed.frame.previewBodyIdx).toEqual([0,1]);
  const cleared = await sample(page, [{type:"set_seek_preview", targetTime:null}, ingest({type:"init", G:1, bodies})]);
  expect(cleared.frame.previewBodyIdx).toEqual([]);
  expect(cleared.frame.futureSegments).toEqual([]);
});

test("unfocused view preserves metre offsets at one AU while panning", async ({ page }) => {
  await openWorker(page);
  const au = 149_597_870_700;
  const bodies = [{ idx: 0, id: "leader" }, { idx: 1, id: "wing" }];
  const at = (x: number) => ({ type: "set_render_origin", origin: [x, 0, 0] });
  const view = await sample(page, [
    ingest({ type: "init", bodies }), configure(defaultConfig), at(au),
    ingest({ type: "state", t: 0, bodies: bodies.map((body, i) => ({ ...body, x: au + i, y: 0, z: 0 })) }),
    ingest({ type: "future_trails", t0: 0, horizon: 1, trails: [
      { ...bodies[0], points: [[0, au, 0, 0], [1, au + 2, 0, 0]] },
    ] }),
  ]);
  expect(view.frame.renderOrigin).toEqual([au, 0, 0]);
  expect([view.frame.bodyPositions[0], view.frame.bodyPositions[3]]).toEqual([0, 1]);
  expect(xs(view)).toEqual([0, 2]);
  const panned = await sample(page, [at(au + 3)]);
  expect([panned.frame.bodyPositions[0], panned.frame.bodyPositions[3]]).toEqual([-3, -2]);
  expect(xs(panned)).toEqual([-3, -1]);
});

test("table preserves equatorial periapsis and distinguishes unbound conics", async ({ page }) => {
  await openWorker(page);
  const bodies = [{ idx: 0, id: "primary", m: 1 }, { idx: 1, id: "ship", m: 0 }];
  const stateAtPeri = (ecc: number) => ingest({ type: "state", t: 0, bodies: [
    { ...bodies[0], x: 0, y: 0, z: 0 }, { ...bodies[1], x: 0, y: 4, z: 0, vx: Math.sqrt((1 + ecc) / 4) },
  ] });
  const view = await sample(page, [
    ingest({ type: "init", G: 1, bodies }), configure(defaultConfig), stateAtPeri(1.75),
  ]);
  const hyperbola = view.displayBodyOrbit["1"];
  expect(hyperbola.r_peri).toBeCloseTo(4, 13);
  expect(hyperbola.a).toBeCloseTo(-4 / 0.75, 13);
  expect(hyperbola.r_apo).toBeNull();
  expect(hyperbola.omega).toBeCloseTo(1.5 * Math.PI, 13);
  const parabola = (await sample(page, [stateAtPeri(1)])).displayBodyOrbit["1"];
  expect(parabola.r_peri).toBeCloseTo(4, 13);
  expect(parabola.a).toBeNull();
  expect(parabola.r_apo).toBeNull();
});

for (const encoding of ["json", "binary"] as const) {
  test(`future reference interpolation preserves FP64 before Float32 transfer (${encoding})`, async ({ page }) => {
    await openWorker(page);
    const bodies = [{ idx: 0, id: "ship" }, { idx: 1, id: "ref" }, { idx: 2, id: "wing" }];
    const future = {
      type: "future_trails", t0: 0, horizon: 4,
      trails: [
        { ...bodies[0], points: [0, 1, 3, 4].map(t => [t, 1e13 + 10 + 5*t, 20 + 2*t, 30 + 4*t]) },
        { ...bodies[1], points: [0, 2, 4].map(t => [t, 1e13 + 2*t, 5 + t, 7 + 2*t]) },
        { ...bodies[2], points: [0, 1, 2, 3, 4].map(t => [t, 1e13 + 16 + 5*t, 20 + 2*t, 30 + 4*t]) },
      ],
    };
    const futureMessage = (packet: Packet) => encoding === "json" ? ingest(packet) : { type: "test_binary_future", packet };
    const initial = await sample(page, [
      ingest({ type: "init", bodies }),
      configure({ ...defaultConfig, referenceBodyIdx: 1, focusBodyIdx: 0 }),
      ingest({ type: "state", t: 0, bodies: [
        { ...bodies[0], x: 1e13 + 10, y: 20, z: 30 },
        { ...bodies[1], x: 1e13, y: 5, z: 7 },
        { ...bodies[2], x: 1e13 + 16, y: 20, z: 30 },
      ] }),
      futureMessage(future),
    ]);
    // Nonmatching time grids require interpolation. Another body shares queries.
    // Subtract in FP64 first: the 1e13 origin cancels to these small coordinates.
    const shipExpected = f32([0, 0, -0, 3, 2, -1, 9, 6, -3, 12, 8, -4]);
    expect(initial.frame.positionsAreFloat32).toBe(true);
    expect(line(initial, 0)).toEqual(shipExpected);
    expect(line(initial, 2)).toEqual(f32([6, 0, -0, 9, 2, -1, 12, 4, -2, 15, 6, -3, 18, 8, -4]));
    for (const trail of future.trails) {
      expect(initial.snapshot.futureTrails[String(trail.idx)].points).toEqual(
        trail.points.map(([t, x, y, z]) => ({ t, x, y, z })),
      );
    }
    await page.evaluate(() => (window as any).__futureTransformProbe.poisonReceivedGeometry());
    const repeated = await sample(page);
    expect(line(repeated, 0)).toEqual(shipExpected);
    expect(repeated.snapshot.futureTrails).toEqual(initial.snapshot.futureTrails);
    const remapped = structuredClone(future);
    remapped.trails[1]!.idx = 99; // Resolve reference by body ID when producer indices differ.
    const seek = await sample(page, [futureMessage(remapped), configure({ seekPreviewTargetTime: 3 })]);
    expect(seek.frame.futureSegments).toEqual(initial.frame.futureSegments);
    const shipOffset = seek.frame.previewBodyIdx.indexOf(0) * 3;
    expect(shipOffset).toBeGreaterThanOrEqual(0);
    expect(seek.frame.previewBodyPositions.slice(shipOffset, shipOffset + 3)).toEqual([9, 6, -3]);
    expect(seek.frame.previewBodyVelocities.slice(shipOffset, shipOffset + 3)).toEqual([9, 6, -3]);
    const replacement = structuredClone(future);
    replacement.trails[0]!.points.forEach(point => { point[1]! += 2; });
    const replaced = await sample(page, [futureMessage(replacement)]);
    // Same identity, times and count, new source positions; the live anchor stays put.
    expect(xs(replaced)).toEqual([0, 5, 11, 14]);
    expect(replaced.snapshot.futureTrails["0"].points[1].x).toBe(1e13 + 17);
  });
}

test("future transforms refresh with time, live fallback, settings, reconnect and snapshot import", async ({ page }) => {
  await openWorker(page);
  const bodies = [{ idx: 0, id: "ship" }, { idx: 1, id: "ref" }];
  const state = (t: number, shipX: number, refX: number) => ingest({ type: "state", t, bodies: [
    { ...bodies[0], x: shipX, y: 0, z: 0 }, { ...bodies[1], x: refX, y: 0, z: 0 },
  ] });
  const initial = await sample(page, [
    ingest({ type: "init", bodies }), configure({ ...defaultConfig, referenceBodyIdx: 1 }), state(0, 10, 1),
    ingest({ type: "future_trails", t0: 0, horizon: 4, trails: [
      { ...bodies[0], points: [[0, 10, 0, 0], [1, 20, 0, 0], [2, 30, 0, 0], [3, 40, 0, 0], [4, 50, 0, 0]] },
      { ...bodies[1], points: [[0, 1, 0, 0], [1, 2, 0, 0], [2, 3, 0, 0]] },
    ] }),
  ]);
  expect(xs(initial)).toEqual([9, 18, 27, 39, 49]);
  const moved = await sample(page, [state(.25, 11, 1.5)]);
  // Window indices are unchanged. Anchor interpolates ref(.25); uncovered tail uses live ref.
  expect(xs(moved)).toEqual([9.75, 18, 27, 38.5, 48.5]);
  expect(xs(await sample(page, [configure({ referenceBodyIdx: null })]))).toEqual([11, 20, 30, 40, 50]);
  expect(xs(await sample(page, [configure({ referenceBodyIdx: 1, focusBodyIdx: 0 })]))).toEqual([.25, 8.5, 17.5, 29, 39]);
  expect(xs(await sample(page, [configure({ viewExtentOverride: 16 })]))).toEqual([.125, 4.25, 8.75, 14.5, 19.5]);
  expect(xs(await sample(page, [configure({ defaultTrajectory: { futureHorizon: 1.5 } })]))).toEqual([.125, 4.25]);
  expect(xs(await sample(page, [configure({ defaultTrajectory: { futureHorizon: 4, futureSamples: 2 } })]))).toEqual([.125, 4.25, 14.5, 19.5]);
  const hidden = await sample(page, [configure({ bodyTrajectory: { "0": { futureHorizon: 0 } } })]);
  expect(hidden.frame.futureSegments.some(segment => segment.idx === 0)).toBe(false);
  const clipped = await sample(page, [
    configure({ bodyTrajectory: {}, defaultTrajectory: { futureHorizon: 10, futureSamples: 64 } }),
    state(2.5, 35, 3.5),
  ]);
  expect(xs(clipped)).toEqual([0, 2.5, 7.5]);
  const fitted = await sample(page, [configure({ viewExtentOverride: null })]);
  expect(fitted.frame.fitExtent).toBe(31.5);
  expect(fitted.frame.scale).toBe(8 / 32);
  expect(xs(fitted)).toEqual(f32([0, 40 / 32, 120 / 32]));
  const reconnected = await sample(page, [ingest({ type: "init", stream_instance_id: "replacement", bodies })]);
  expect(reconnected.frame.futureSegments).toEqual([]);
  expect(reconnected.snapshot.futureTrails).toEqual({});
  const restored = await sample(page, [{ type: "import_state", snapshot: fitted.snapshot }]);
  expect(restored.frame.futureSegments).toEqual(fitted.frame.futureSegments);
  expect(restored.snapshot.futureTrails).toEqual(fitted.snapshot.futureTrails);
  const cleared = await sample(page, [ingest({ type: "future_trails", trails: [] })]);
  expect(cleared.frame.futureSegments).toEqual([]);
});

test("future exact event sides remain separate through repeated frames and moving windows", async ({ page }) => {
  await openWorker(page);
  const event = {
    time_s: 2, kind: "exact-event", continuous: false,
    left: { ship: [[20, 0, 0], [1, 0, 0]] },
    right: { ship: [[200, 0, 0], [2, 0, 0]] },
  };
  const live = (t: number) => ingest({ type: "state", t, bodies: [{ idx: 0, id: "ship", x: t, y: 0, z: 0 }] });
  const first = await sample(page, [
    ingest({ type: "init", bodies: [{ idx: 0, id: "ship" }] }), configure(defaultConfig), live(0),
    ingest({ type: "future_trails", t0: 0, horizon: 4, trajectory_events: [event],
      trails: [{ idx: 0, id: "ship", points: [0, 1, 2, 3, 4].map(t => [t, t, 0, 0]) }] }),
  ]);
  expect(first.frame.futureSegments).toHaveLength(2);
  expect(xs(first, 0, 0)).toEqual([0, 1, 20]);
  expect(xs(first, 0, 1)).toEqual([200, 3, 4]);
  const repeated = await sample(page);
  expect(repeated.frame.futureSegments).toEqual(first.frame.futureSegments);
  expect(repeated.snapshot.futureTrails["0"].events).toEqual([event]);
  const before = await sample(page, [live(1.5)]);
  expect(before.frame.futureSegments).toHaveLength(2);
  expect(xs(before, 0, 0)).toEqual([1.5, 20]);
  expect(xs(before, 0, 1)).toEqual([200, 3, 4]);
  const after = await sample(page, [live(2.5)]);
  expect(after.frame.futureSegments).toHaveLength(1);
  expect(xs(after)).toEqual([2.5, 3, 4]);
  expect(after.snapshot.futureTrails["0"].events).toEqual([event]);
});
