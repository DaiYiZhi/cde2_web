import { expect, test, type Browser, type Page, type WebSocketRoute } from "../../src/frontend/test-support/playwright";
import { Buffer } from "node:buffer";

type JsonPacket = Record<string, unknown>;

interface MockConnection {
  commands: JsonPacket[];
  readonly connectionCount: number;
  send: (packet: JsonPacket) => void;
  sendBinary: (packet: Buffer) => void;
  close: () => Promise<void>;
}

const SAMPLE_BODIES = [
  {
    idx: 0,
    id: "Sun",
    m: 1.989e30,
    r: 696_340,
    tags: { group: "star" },
    visual: { geometry: "sphere", dimensions: { radius: 696_340 } },
  },
  {
    idx: 1,
    id: "Probe-Alpha-with-a-name-that-must-never-resize-the-table-column",
    m: 950,
    r: 0.02,
    tags: { group: "probe", dynamic: true, rail_overlay: true },
    visual: {
      geometry: "capsule",
      dimensions: { radius: 0.02, height: 0.08 },
      orientation: { mode: "velocity", forward_axis: "+z" },
    },
  },
] satisfies JsonPacket[];

function initPacket(withAbsoluteTime = true): JsonPacket {
  return {
    type: "init",
    units: { position: "km", velocity: "km/s" },
    G: 1.0,
    position_scale: 1,
    radius_scale: 1,
    ...(withAbsoluteTime ? {
      time_basis: {
        type: "seconds_since_epoch",
        unit: "s",
        epoch_utcgregorian: "21 May 2026 00:00:00.000",
        source: "playwright",
      },
    } : {}),
    bodies: SAMPLE_BODIES,
  };
}

function statePacket(
  t: number,
  options: { x?: number; ax?: number | null; energy?: number } = {},
): JsonPacket {
  const probe: JsonPacket = {
    idx: 1,
    id: SAMPLE_BODIES[1].id,
    m: 950,
    r: 0.02,
    x: options.x ?? 0.01001,
    y: -1.23456789e8,
    z: 4.2e-12,
    vx: -7.654321e4,
    vy: 0.00999,
    vz: 1.2e9,
    ay: -9.99e-12,
    az: 0,
    ngax: 0.01001,
    ngay: -0.00999,
    ngaz: 4.2e11,
  };
  if (options.ax !== null) probe.ax = options.ax ?? 0.01001;
  return {
    type: "state",
    t,
    energy: options.energy ?? -1.23456789e18,
    bodies: [
      {
        idx: 0,
        id: "Sun",
        m: 1.989e30,
        r: 696_340,
        x: 0,
        y: 0,
        z: 0,
        vx: 0,
        vy: 0,
        vz: 0,
        ax: 0,
        ay: 0,
        az: 0,
      },
      probe,
    ],
  };
}

async function openMockDashboard(page: Page): Promise<MockConnection> {
  const commands: JsonPacket[] = [];
  let currentSocket!: WebSocketRoute;
  let connectionCount = 0;
  let resolveSocket!: (socket: WebSocketRoute) => void;
  const socketPromise = new Promise<WebSocketRoute>((resolve) => { resolveSocket = resolve; });
  await page.routeWebSocket(/\/ws$/, (socket) => {
    currentSocket = socket;
    connectionCount += 1;
    socket.onMessage((message) => {
      const text = typeof message === "string" ? message : message.toString("utf8");
      commands.push(JSON.parse(text) as JsonPacket);
    });
    resolveSocket(socket);
  });
  await page.goto("/static/");
  await socketPromise;
  await expect(page.getByTestId("dashboard-toolbar").locator(".status-pill")).toHaveText("connected");
  return {
    commands,
    get connectionCount() { return connectionCount; },
    send: (packet) => currentSocket.send(JSON.stringify(packet)),
    sendBinary: (packet) => currentSocket.send(packet),
    close: () => currentSocket.close({ code: 1001, reason: "test connection loss" }),
  };
}

async function seedDashboard(page: Page, absoluteTime = true): Promise<MockConnection> {
  const mock = await openMockDashboard(page);
  mock.send(initPacket(absoluteTime));
  mock.send(statePacket(12.5));
  await expect(page.locator("tr.body-row")).toHaveCount(2);
  await expect(page.getByTestId("three-viewer")).toHaveAttribute("data-frame-version", /\d+/);
  return mock;
}

async function viewerApplyCount(page: Page): Promise<number> {
  return Number(await page.getByTestId("three-viewer").getAttribute("data-apply-count"));
}

function observeRenderedMap(): void {
  // Read the geometry and camera used for the completed WebGL draw.
  const hook = new EventTarget();
  (window as any).__THREE_DEVTOOLS__ = hook;
  hook.addEventListener("observe", (event) => {
    const scene = (event as CustomEvent).detail;
    if (!scene.isScene) return;
    scene.onAfterRender = (renderer: any, _scene: any, camera: any) => {
      const metrics = { icons: [] as number[], geometries: [] as string[], bodyColors: [] as string[], colors: [] as string[],
        zoom: camera.zoom, viewportWidth: renderer.domElement.clientWidth };
      scene.traverse((object: any) => {
        if (object.isMesh && object.visible) {
          metrics.geometries.push(object.geometry.type);
          metrics.bodyColors.push(object.material.color.getHexString());
          if (object.geometry.type === "CircleGeometry") {
            const extent = (x: number) => object.localToWorld(object.position.clone().set(x, 0, 0)).project(camera).x;
            metrics.icons.push(Math.abs(extent(0.5) - extent(-0.5)) * renderer.domElement.clientWidth / 2);
          }
        }
        if (object.isLine && object.userData.bodyKey === "1") metrics.colors.push(object.material.color.getHexString());
      });
      (window as any).__mapVisual = metrics;
    };
  });
}

test("a fleet shares its opaque draw and returns to individual meshes after a catalog replacement", async ({ page }) => {
  await page.addInitScript(() => {
    const hook = new EventTarget();
    (window as any).__THREE_DEVTOOLS__ = hook;
    hook.addEventListener("observe", event => {
      const scene = (event as CustomEvent).detail;
      if (!scene.isScene) return;
      scene.onAfterRender = () => {
        const instances: number[] = [];
        let individuals = 0;
        scene.traverse((object: any) => {
          if (!object.isMesh || !object.visible || object.geometry.type !== "BoxGeometry") return;
          if (object.isInstancedMesh) instances.push(object.count);
          else individuals++;
        });
        (window as any).__fleetDraw = { instances, individuals };
      };
    });
  });
  const mock = await openMockDashboard(page);
  const sendFleet = (count: number, t: number) => {
    const bodies = Array.from({ length: count }, (_, idx) => ({
      idx, id: `Ship-${idx}`, body_id: `ship-${idx}`, m: 0, r: .01, tags: { group: "ship" },
      visual: { geometry: "box", dimensions: { width: .01, height: .01, depth: .01 } },
    }));
    mock.send({ ...initPacket(false), bodies });
    mock.send({ type: "state", t, bodies: bodies.map(body => ({ ...body, x: (body.idx % 8) * .01, y: 0, z: 0,
      vx: 0, vy: 0, vz: 0 })) });
  };
  const observed = () => page.evaluate(() => (window as any).__fleetDraw);
  sendFleet(40, 1);
  await expect.poll(observed).toEqual({ instances: [40], individuals: 0 });
  mock.send({ type: "body_visuals", ok: true, bodies: [{ idx: 1, body_id: "ship-1",
    visual: { geometry: "box", dimensions: { width: .02, height: .01, depth: .01 }, geometry_color: "#00ff33" } }] });
  await expect.poll(observed).toEqual({ instances: [39], individuals: 1 });
  sendFleet(3, 2);
  await expect.poll(observed).toEqual({ instances: [], individuals: 3 });
});

test("paused appearance edits preview, cancel and save fixed-pixel icons and orbit colors", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.addInitScript(observeRenderedMap);
  const mock = await openMockDashboard(page);
  const bodies = [
    { idx: 0, id: "Earth", body_id: "earth", m: 1e24, r: 1, tags: { group: "planet" } },
    { idx: 1, id: "Surveyor", body_id: "ship_a", m: 0, r: .1, tags: { group: "probe" },
      visual: { geometry: "sphere", dimensions: { radius: .1 } } },
    { idx: 2, id: "Relay", body_id: "relay", m: 0, r: .1, tags: { group: "probe" } },
  ];
  mock.send({ ...initPacket(false), bodies });
  for (const t of [0, 60]) mock.send({ type: "state", t, bodies: bodies.map((b, i) =>
    ({ ...b, display_name: b.id, x: i * (10 + t / 60), y: i * 2, z: 0, vx: 0, vy: i, vz: 0 })) });
  mock.send({ type: "future_trails", t: 60, t0: 60, horizon: 120, dt: 60,
    trails: [{ idx: 1, points: [[60, 11, 2, 0], [120, 12, 3, 0], [180, 11, 4, 0]] }] });
  mock.send({ type: "runtime_timing", paused: true, time_scale: 1, output_fps: 30 });
  const metrics = () => page.evaluate(() => (window as any).__mapVisual as
    { icons: number[]; geometries: string[]; bodyColors: string[]; colors: string[]; zoom: number; viewportWidth: number } | undefined);
  await expect.poll(async () => (await metrics())?.colors.length).toBe(2);
  const initialColors = (await metrics())!.colors;
  await page.getByLabel("Jump", { exact: true }).fill("t=120");
  const dialog = page.locator("dialog.visual-dialog");
  const tintedMeshes = async () => (await metrics())?.bodyColors.filter(color => color === "26b873").length;
  const open = async () => {
    await page.locator(".body-name-cell .body-name").filter({ hasText: /^Surveyor$/ }).click({ button: "right" });
    await page.getByRole("button", { name: "Edit Visual" }).click();
    await expect(dialog).toBeVisible();
  };
  const chooseIcon = async () => {
    await dialog.getByLabel("Map symbol").selectOption("icon");
    await dialog.getByLabel("Icon size (px)").fill("28");
    await dialog.getByLabel("Orbit color").selectOption("custom");
    await dialog.getByLabel("Trail color").fill("#f524ab");
    await expect.poll(async () => (await metrics())?.icons.map(Math.round)).toEqual([28, 28]);
    await expect.poll(async () => (await metrics())?.colors).toEqual(["f524ab", "f524ab"]);
  };
  const chooseBodyColor = async () => {
    await dialog.getByLabel("Geometry color").selectOption("custom");
    await dialog.getByLabel("Body color").fill("#26b873");
    // The live body and its seek preview share the edit. Relay is in the same group.
    await expect.poll(tintedMeshes).toBe(2);
  };
  await open();
  await dialog.getByRole("combobox", { name: "Geometry", exact: true }).selectOption("box");
  await expect.poll(async () => (await metrics())?.geometries).toContain("BoxGeometry");
  await chooseBodyColor();
  expect((await metrics())?.colors).toEqual(initialColors);
  await chooseIcon();
  await expect.poll(tintedMeshes).toBe(2);
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
  await expect.poll(async () => (await metrics())?.icons).toEqual([]);
  await expect.poll(async () => (await metrics())?.colors).toEqual(initialColors);
  await expect.poll(tintedMeshes).toBe(0);
  expect(mock.commands.filter(c => c.command === "set_visual")).toHaveLength(0);

  await open();
  await chooseIcon();
  await chooseBodyColor();
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect.poll(() => mock.commands.filter(c => c.command === "set_visual").length).toBe(1);
  const command = mock.commands.find(c => c.command === "set_visual")!;
  expect(command.body_id).toBe("ship_a");
  expect(command.visual).toMatchObject({ icon_size_px: 28, orbit_color: "#f524ab", geometry_color: "#26b873" });
  mock.send({ type: "body_visuals", ok: true, request_id: command.request_id,
    bodies: [{ idx: 1, body_id: command.body_id, visual: command.visual }] });
  await expect(dialog).not.toBeVisible();
  await open();
  await expect(dialog.getByLabel("Icon size (px)")).toHaveValue("28");
  await expect(dialog.getByLabel("Body color")).toHaveValue("#26b873");
  await dialog.getByLabel("Geometry color").selectOption("group");
  await expect.poll(tintedMeshes).toBe(0);
  expect((await metrics())?.colors).toEqual(["f524ab", "f524ab"]);
  await dialog.getByLabel("Orbit color").selectOption("group");
  await expect.poll(async () => (await metrics())?.colors).toEqual(initialColors);
  await dialog.getByRole("button", { name: "Close" }).click();
  await expect.poll(tintedMeshes).toBe(2);
  await expect.poll(async () => (await metrics())?.colors).toEqual(["f524ab", "f524ab"]);
  const initialZoom = (await metrics())!.zoom;
  const view = (await page.getByTestId("scene-viewport").boundingBox())!;
  await page.mouse.move(view.x + view.width / 2, view.y + view.height / 2);
  await page.mouse.wheel(0, -600);
  await expect.poll(async () => (await metrics())?.zoom).toBeGreaterThan(initialZoom);
  await expect.poll(async () => (await metrics())?.icons.map(Math.round)).toEqual([28, 28]);
  await page.getByRole("button", { name: "XZ", exact: true }).click();
  await expect(page.getByTestId("three-viewer")).toHaveAttribute("data-grid-axes", "xz");
  await page.setViewportSize({ width: 1280, height: 720 });
  await expect.poll(async () => (await metrics())?.viewportWidth).toBe(1280);
  await expect.poll(async () => (await metrics())?.icons.map(Math.round)).toEqual([28, 28]);
});

test("repeated trajectory updates release or reuse WebGL buffers", async ({ page }) => {
  await page.addInitScript(() => {
    const stats = { created: 0, deleted: 0 };
    (window as any).__trajectoryBuffers = stats;
    const proto = WebGL2RenderingContext.prototype;
    const create = proto.createBuffer;
    const remove = proto.deleteBuffer;
    proto.createBuffer = function () { stats.created += 1; return create.call(this); };
    proto.deleteBuffer = function (buffer) { if (buffer) stats.deleted += 1; remove.call(this, buffer); };
  });
  const mock = await seedDashboard(page);
  const sample = () => page.evaluate(() => {
    const stats = (window as any).__trajectoryBuffers;
    return { ...stats, live: stats.created - stats.deleted } as { created: number; deleted: number; live: number };
  });
  const update = async (iteration: number, count: number) => {
    const before = await viewerApplyCount(page);
    mock.send({ type: "future_trails", t: iteration, t0: iteration, horizon: 3600, dt: 60,
      trails: [{ idx: 1, points: Array.from({ length: count }, (_, i) => [iteration + i * 60, i * 1000, -1.23456789e8 + i * 1000, 0]) }] });
    await expect.poll(() => viewerApplyCount(page)).toBeGreaterThan(before);
    await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  };
  await update(0, 64);
  // Grid creation is deferred by the viewer's redraw timer. Include those
  // initial buffers in the warm baseline before measuring trajectory churn.
  await page.waitForTimeout(200);
  const warm = await sample();
  expect(warm.created).toBeGreaterThan(0);
  for (let i = 1; i <= 30; i += 1) await update(i, 64);
  const stable = await sample();
  expect(stable.live - warm.live).toBeLessThanOrEqual(4);
  expect(stable.created - warm.created).toBeLessThanOrEqual(4);
  for (let i = 31; i <= 50; i += 1) await update(i, i % 2 ? 129 : 16);
  const resized = await sample();
  await test.info().attach("trajectory-buffer-counts", {
    body: JSON.stringify({ warm, stable, resized }), contentType: "application/json",
  });
  expect(resized.live - warm.live).toBeLessThanOrEqual(4);
  mock.send({ type: "future_trails", trails: [] });
  await expect.poll(async () => (await sample()).deleted).toBeGreaterThan(stable.deleted);
});

async function exportWorkerSnapshot(page: Page): Promise<JsonPacket> {
  return page.evaluate(() => new Promise<Record<string, unknown>>((resolve, reject) => {
    const channel = new BroadcastChannel("cde2.dashboard.sync.v1");
    const requestId = `playwright-${Date.now()}`;
    const timer = window.setTimeout(() => {
      channel.close();
      reject(new Error("snapshot timeout"));
    }, 2_000);
    channel.onmessage = (event) => {
      const message = event.data as Record<string, unknown>;
      if (message.kind !== "snapshot_response" || message.requestId !== requestId) return;
      window.clearTimeout(timer);
      channel.close();
      resolve(message.workerSnapshot as Record<string, unknown>);
    };
    channel.postMessage({
      kind: "snapshot_request",
      requestId,
      sourceWindowId: "playwright-snapshot-peer",
      sourceIsViewer: true,
      sentAt: Date.now(),
    });
  }));
}

async function workerProbeX(page: Page): Promise<number> {
  const snapshot = await exportWorkerSnapshot(page);
  const bodyState = snapshot.bodyState as Record<string, JsonPacket> | undefined;
  return Number(bodyState?.["1"]?.x);
}

test("six-column display rows use their baseline and sampled thrust", async ({ page }) => {
  const mock = await seedDashboard(page);
  mock.send({ type: "init", metadata_revision: 42, G: 2, bodies: [
    { idx: 0, id: "Primary", body_id: "primary", m: 8, r: 1 },
    { idx: 1, id: "Probe", body_id: "probe", m: 0, r: 1 },
  ] });
  const header = Buffer.from(JSON.stringify({type: "state", t: 100, thrust_acceleration: {probe: [0, .5, 0]}}));
  const offset = Math.ceil((24 + header.length) / 8) * 8;
  const bytes = Buffer.alloc(offset + 2 * 48);
  bytes.write("CDE2KIN1"); bytes.writeUInt32LE(42, 8); bytes.writeUInt32LE(2, 12);
  bytes.writeUInt32LE(header.length, 16); bytes.writeUInt32LE(offset, 20); header.copy(bytes, 24);
  bytes.writeDoubleLE(1e13 + .125, offset);
  bytes.writeDoubleLE(1e13 + 2.125, offset + 48);
  mock.sendBinary(bytes);
  await expect.poll(() => workerProbeX(page)).toBe(1e13 + 2.125);
  const snapshot = await exportWorkerSnapshot(page);
  expect((snapshot.bodyState as Record<string, JsonPacket>)["1"]).toMatchObject({
    id: "probe", gax: -4, ax: -4, ngax: 0, ngay: .5, ay: .5,
  });
});

test("binary live states preserve double precision, catalog changes and ordered JSON fallback", async ({ page }) => {
  const mock = await seedDashboard(page);
  expect(mock.commands.some(p => p.kinematic_format === "cde2.kinematics.v1")).toBe(true);
  expect(mock.commands.some(p => p.type === "display_subscribe" && p.state_format === "cde2.live-state.v1")).toBe(true);
  const meta = { ...SAMPLE_BODIES[1], body_id: "probe-id", display_name: "探测器" };
  const catalog = { type: "state_layout", format: "cde2.live-state.v1", revision: 7, bodies: [meta] };
  const frame = (revision: number, t: number, x: number) => {
    const header = Buffer.from(JSON.stringify({ type: "state", t, authoritative_time_s: t + .25 }));
    const offset = Math.ceil((24 + header.length) / 8) * 8;
    const bytes = Buffer.alloc(offset + 29 * 8);
    bytes.write("CDE2POS1"); bytes.writeUInt32LE(revision, 8); bytes.writeUInt32LE(1, 12);
    bytes.writeUInt32LE(header.length, 16); bytes.writeUInt32LE(offset, 20); header.copy(bytes, 24);
    for (let i = 0; i < 29; i++) bytes.writeDoubleLE(i + .125, offset + 8 * i);
    bytes.writeDoubleLE(x, offset); bytes.writeDoubleLE(NaN, offset + 8 * 21);
    return bytes;
  };
  const x = 1e13 + .125;
  mock.send(catalog);
  mock.sendBinary(frame(7, 1e8, x));
  await expect.poll(() => workerProbeX(page)).toBe(x);
  let snapshot = await exportWorkerSnapshot(page);
  const first = (snapshot.bodyState as Record<string, JsonPacket>)["1"];
  expect(first).toMatchObject({ body_id: "probe-id", display_name: "探测器", vx: 3.125, ngaz: 14.125,
    orbit: { a: 15.125, P: null, r_apo: 28.125 } });
  mock.sendBinary(frame(7, 1e8 + 1, x + .5));
  await expect.poll(() => workerProbeX(page)).toBe(x + .5);
  mock.send({ ...catalog, revision: 8, bodies: [{ ...meta, display_name: "新名字" }] });
  mock.sendBinary(frame(7, 1e8 + 2, 999));
  mock.sendBinary(frame(8, 1e8 + 2, 300).subarray(0, -8));
  mock.send({ type: "command_ack", command: "barrier", ok: true });
  await expect.poll(() => page.evaluate(async () => {
    const path = "/static/src/stores/stream.ts";
    return (await import(path)).useStreamStore().lastEvent?.command;
  })).toBe("barrier");
  expect(await workerProbeX(page)).toBe(x + .5);
  mock.sendBinary(frame(8, 1e8 + 3, 432));
  await expect.poll(() => workerProbeX(page)).toBe(432);
  snapshot = await exportWorkerSnapshot(page);
  expect((snapshot.bodyState as Record<string, JsonPacket>)["1"].display_name).toBe("新名字");
  mock.send(statePacket(1e8 + 4, { x: 15.75 }));
  await expect.poll(() => workerProbeX(page)).toBe(15.75);
});

test("dense binary future at a large epoch preserves coordinates and subsequent live positions", async ({ page }) => {
  const mock = await seedDashboard(page);
  const epoch = 1e8;
  const count = 8192;
  const step = 120.125;
  const header = Buffer.from(JSON.stringify({ type: "future_trails", t: epoch, t0: epoch,
    horizon: step * (count - 1), dt: step, source: "native",
    trails: [{ idx: 1, id: "probe", kind: "native", offset: 0, count }] }));
  const offset = Math.ceil((16 + header.length) / 8) * 8;
  const payload = Buffer.alloc(offset + count * 32);
  payload.write("CDE2FT1\0", 0, "ascii");
  payload.writeUInt32LE(header.length, 8);
  payload.writeUInt32LE(offset, 12);
  header.copy(payload, 16);
  for (let i = 0; i < count; i += 1) {
    payload.writeDoubleLE(epoch + i * step, offset + i * 32);
    payload.writeDoubleLE(1e13 + i * .125, offset + i * 32 + 8);
    payload.writeDoubleLE(-1.23456789e8, offset + i * 32 + 16);
    payload.writeDoubleLE(4.2e-12, offset + i * 32 + 24);
  }
  mock.send(statePacket(epoch));
  mock.sendBinary(payload);
  mock.send(statePacket(epoch + 1, { x: 42.25 }));
  await expect.poll(() => workerProbeX(page)).toBe(42.25);
  const snapshot = await exportWorkerSnapshot(page);
  const futures = snapshot.futureTrails as Record<string, { points: { t: number; x: number; y: number; z: number }[] }>;
  expect(futures["1"].points).toHaveLength(count);
  expect(futures["1"].points[count - 1]).toEqual({
    t: epoch + (count - 1) * step, x: 1e13 + (count - 1) * .125, y: -1.23456789e8, z: 4.2e-12,
  });
  expect(snapshot.simTime).toBe(epoch + 1);
  await expect(page.getByTestId("three-viewer")).toHaveAttribute("data-frame-version", /\d+/);
});

test("responsive viewport and DPR matrix keeps the shell bounded", async ({ browser }) => {
  test.setTimeout(90_000);
  const cases = [
    { width: 1920, height: 1080, dpr: 1 },
    { width: 1440, height: 900, dpr: 1 },
    { width: 1024, height: 768, dpr: 1 },
    { width: 1023, height: 768, dpr: 1 },
    { width: 768, height: 1024, dpr: 1 },
    { width: 1440, height: 900, dpr: 2 },
    { width: 768, height: 1024, dpr: 2 },
    { width: 342, height: 192, dpr: 4 },
  ];

  for (const item of cases) {
    const context = await browser.newContext({
      viewport: { width: item.width, height: item.height },
      deviceScaleFactor: item.dpr,
      reducedMotion: "reduce",
    });
    const page = await context.newPage();
    await seedDashboard(page);
    const metrics = await page.evaluate(() => {
      const viewer = document.querySelector<HTMLElement>("[data-testid='three-viewer']");
      const canvas = viewer?.querySelector<HTMLCanvasElement>("canvas");
      const rect = canvas?.getBoundingClientRect();
      const toolbar = document.querySelector<HTMLElement>("[data-testid='dashboard-toolbar']");
      return {
        dpr: window.devicePixelRatio,
        documentWidth: document.documentElement.scrollWidth,
        viewportWidth: document.documentElement.clientWidth,
        canvasRatio: rect && canvas ? canvas.width / Math.max(1, rect.width) : 0,
        canvasWidth: rect?.width || 0,
        desktopGrid: Boolean(document.querySelector(".grid-stack")),
        tabletTools: Boolean(document.querySelector(".tablet-tools")),
        viewerHeight: rect?.height || 0,
        toolbarScrollable: Boolean(toolbar && toolbar.scrollHeight > toolbar.clientHeight),
      };
    });
    expect(metrics.documentWidth).toBe(metrics.viewportWidth);
    expect(metrics.dpr).toBe(item.dpr);
    expect(metrics.canvasRatio).toBeCloseTo(Math.min(item.dpr, 2), 1);
    // The orbit scene is a full-bleed background layer at every breakpoint.
    expect(Math.abs(metrics.canvasWidth - metrics.viewportWidth)).toBeLessThanOrEqual(1);
    expect(metrics.desktopGrid).toBe(item.width >= 1024);
    expect(metrics.tabletTools).toBe(item.width < 1024);
    expect(metrics.viewerHeight).toBeGreaterThan(24);
    if (item.height <= 240) expect(metrics.toolbarScrollable).toBe(true);
    await context.close();
  }
});

test("toolbar and fixed body table do not reflow when telemetry formats change", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const mock = await openMockDashboard(page);
  mock.send(initPacket(false));
  mock.send(statePacket(1, { x: 0.01001, ax: null }));
  await expect(page.locator("tr.body-row")).toHaveCount(2);

  const toolbar = page.getByTestId("dashboard-toolbar");
  const table = page.getByTestId("body-table");
  const scroller = page.getByTestId("body-table-scroll");
  const probeRow = page.locator("tr.body-row").filter({ hasText: "Probe-Alpha" });
  await expect(probeRow).toHaveCount(1);
  const relativeHeight = await toolbar.evaluate((element) => element.getBoundingClientRect().height);

  await scroller.evaluate((element) => { element.scrollLeft = 640; });
  const baseline = await page.evaluate(() => {
    const targetTable = document.querySelector<HTMLElement>("[data-testid='body-table']")!;
    const targetScroller = document.querySelector<HTMLElement>("[data-testid='body-table-scroll']")!;
    const row = Array.from(document.querySelectorAll<HTMLElement>("tr.body-row")).find((item) => item.textContent?.includes("Probe-Alpha"))!;
    return {
      tableWidth: targetTable.getBoundingClientRect().width,
      rowHeight: row.getBoundingClientRect().height,
      nameWidth: row.querySelector<HTMLElement>("td")!.getBoundingClientRect().width,
      scrollLeft: targetScroller.scrollLeft,
    };
  });
  expect(baseline.scrollLeft).toBeGreaterThan(0);
  expect(baseline.nameWidth).toBeLessThan(260);
  const stickyGroup = await page.evaluate(() => {
    const scrollerRect = document.querySelector<HTMLElement>("[data-testid='body-table-scroll']")!.getBoundingClientRect();
    const groupRect = document.querySelector<HTMLElement>("tbody[data-group='star'] .group-toggle")!.getBoundingClientRect();
    return { scrollerLeft: scrollerRect.left, groupLeft: groupRect.left };
  });
  expect(stickyGroup.groupLeft).toBeGreaterThanOrEqual(stickyGroup.scrollerLeft);

  mock.send(initPacket(true));
  mock.send(statePacket(123_456_789_012, { x: 0.00999, ax: -9.999e-14 }));
  await expect.poll(() => workerProbeX(page)).toBe(0.00999);
  await expect(probeRow.locator("td").nth(3)).toHaveText("9.990e-3");
  const absoluteHeight = await toolbar.evaluate((element) => element.getBoundingClientRect().height);
  expect(absoluteHeight).toBe(relativeHeight);

  const changed = await page.evaluate(() => {
    const targetTable = document.querySelector<HTMLElement>("[data-testid='body-table']")!;
    const targetScroller = document.querySelector<HTMLElement>("[data-testid='body-table-scroll']")!;
    const row = Array.from(document.querySelectorAll<HTMLElement>("tr.body-row")).find((item) => item.textContent?.includes("Probe-Alpha"))!;
    return {
      tableWidth: targetTable.getBoundingClientRect().width,
      rowHeight: row.getBoundingClientRect().height,
      nameWidth: row.querySelector<HTMLElement>("td")!.getBoundingClientRect().width,
      scrollLeft: targetScroller.scrollLeft,
    };
  });
  expect(changed.tableWidth).toBeCloseTo(baseline.tableWidth, 5);
  expect(changed.rowHeight).toBeCloseTo(baseline.rowHeight, 5);
  expect(changed.nameWidth).toBeCloseTo(baseline.nameWidth, 5);
  expect(changed.scrollLeft).toBe(baseline.scrollLeft);

  const catalogUpdates = await page.locator(".bodies-panel").getAttribute("data-catalog-updates");
  mock.send(statePacket(123_456_789_013, { x: 42.25, ax: null }));
  await expect.poll(() => workerProbeX(page)).toBe(42.25);
  await expect(probeRow.locator("td").nth(3)).toHaveText("42.25");
  await expect(page.locator(".bodies-panel")).toHaveAttribute("data-catalog-updates", catalogUpdates!);

  await page.getByTestId("distance-unit").selectOption("AU");
  await page.getByTestId("time-unit").selectOption("yr");
  expect(await toolbar.evaluate((element) => element.getBoundingClientRect().height)).toBe(relativeHeight);
  expect(await table.evaluate((element) => element.getBoundingClientRect().width)).toBeCloseTo(baseline.tableWidth, 5);
  expect(await scroller.evaluate((element) => element.scrollLeft)).toBe(baseline.scrollLeft);
  await page.screenshot({ path: testInfo.outputPath("desktop-mock-stream.png"), fullPage: false });

  mock.send({
    ...initPacket(true),
    bodies: [
      ...SAMPLE_BODIES,
      { idx: 2, id: "Lander-Beta", m: 100, r: 0.01, tags: { group: "lander" } },
    ],
  });
  await expect(page.locator("tr.body-row")).toHaveCount(3);
  await expect(page.locator("tbody[data-group='lander']")).toContainText("Lander-Beta");
  await expect(page.locator(".bodies-panel .panel-header .muted")).toContainText("3/3");
});

test("the fleet table scrolls through every body and preserves selections across sorting and filtering", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const mock = await openMockDashboard(page);
  const ships = Array.from({ length: 1024 }, (_, i) => ({
    idx: i + 1, id: `Fleet-${String(i + 1).padStart(4, "0")}`, m: 1024 - i, r: 1, group: "ship",
  }));
  mock.send({ ...initPacket(false), bodies: [SAMPLE_BODIES[0], ...ships] });
  const table = page.getByTestId("body-table");
  const scroll = page.getByTestId("body-table-scroll");
  const rows = table.locator(".body-row");
  const shipRows = table.locator("tbody[data-group='ship'] .body-row");
  const lastShip = table.getByRole("checkbox", { name: "Select trajectory for Fleet-1024", exact: true });
  await expect(table).toHaveAttribute("aria-rowcount", "1029");
  await expect(shipRows.first()).toContainText("Fleet-0001");
  await expect(lastShip).toHaveCount(0);
  await expect.poll(() => rows.count()).toBeLessThan(40);

  await scroll.evaluate((el) => { el.scrollTop = el.scrollHeight; });
  await expect(lastShip).toBeInViewport();
  await expect(shipRows.last()).toHaveAttribute("aria-rowindex", "1029");
  await lastShip.check();
  await shipRows.last().click({ button: "right" });
  await page.getByRole("button", { name: "聚焦视角" }).click();
  await expect(shipRows.last()).toHaveClass(/is-focused/);

  const filter = page.getByPlaceholder("Filter bodies");
  await filter.fill("Fleet-0512");
  await expect(rows).toHaveCount(1);
  await expect(rows).toContainText("Fleet-0512");
  await expect(table).toHaveAttribute("aria-rowcount", "4");
  await filter.fill("");
  await expect(shipRows.first()).toContainText("Fleet-0001");
  const mass = table.getByRole("columnheader", { name: "Mass", exact: true });
  await mass.click();
  await expect(shipRows.first()).toContainText("Fleet-1024");
  await expect(lastShip).toBeChecked();
  await expect(shipRows.first()).toHaveClass(/is-focused/);
  mock.send({ type: "state", t: 1, bodies: [{ ...ships[511], m: 0.5, x: 1, y: 0, z: 0 }] });
  await expect(shipRows.first()).toContainText("Fleet-0512");
  await expect(lastShip).toBeChecked();

  const toggle = table.locator("tbody[data-group='ship'] .group-toggle");
  await toggle.click();
  await expect(table).toHaveAttribute("aria-rowcount", "5");
  await expect(shipRows).toHaveCount(0);
  await toggle.click();
  await expect(lastShip).toBeChecked();

  // The tablet drawer remounts the table with a different scroll viewport.
  await page.setViewportSize({ width: 1023, height: 768 });
  await page.getByRole("button", { name: "Data", exact: true }).click();
  await expect(lastShip).toBeChecked();
  await scroll.scrollIntoViewIfNeeded();
  await expect.poll(() => rows.count()).toBeLessThan(45);
  await scroll.evaluate((el) => { el.scrollTop = el.scrollHeight; });
  await expect(table.getByRole("checkbox", { name: "Select trajectory for Fleet-0001", exact: true })).toBeInViewport();
});

test("a viewer frame is applied once and tablet drawers suspend Orbit controls", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const mock = await seedDashboard(page);
  // init and the seeded state have separate viewer frames. Count from the
  // applied state, even if the initial catalog rendered first under load.
  const seeded = await exportWorkerSnapshot(page);
  expect(seeded.simTime).toBe(12.5);
  await expect(page.getByTestId("three-viewer")).toHaveAttribute("data-frame-version", String(seeded.version));
  const before = await viewerApplyCount(page);
  mock.send(statePacket(13.5, { x: -9.99e9, ax: 0.00999 }));
  await expect.poll(() => viewerApplyCount(page)).toBe(before + 1);
  const snapshot = await exportWorkerSnapshot(page);
  expect(snapshot.energyHistory).toHaveLength(2);
  await expect(page.locator(".energy-panel .panel-header .muted")).toHaveText("2 samples");

  const viewer = page.getByTestId("three-viewer");
  const zoomFromHud = async (): Promise<number> => {
    const text = await viewer.locator(".orbit-hud").innerText();
    return Number(text.match(/zoom\s+([\d.]+)x/)?.[1] || 0);
  };
  const initialZoom = await zoomFromHud();
  await expect(viewer).toHaveAttribute("data-grid-axes", "xy");
  // The canvas fills the window behind the panels; wheel over the unobstructed scene area.
  const view = await page.getByTestId("scene-viewport").boundingBox();
  await page.mouse.move(view!.x + view!.width / 2, view!.y + view!.height / 2);
  await page.mouse.wheel(0, -500);
  await expect.poll(zoomFromHud).toBeGreaterThan(initialZoom);
  const userZoom = await zoomFromHud();

  await page.setViewportSize({ width: 1023, height: 768 });
  await expect(page.locator(".tablet-tools")).toBeVisible();
  await expect.poll(zoomFromHud).toBeCloseTo(userZoom, 2);
  const dataButton = page.getByRole("button", { name: "Data", exact: true });
  await expect(dataButton).toHaveCount(1);
  await dataButton.click();
  await expect(page.locator("dialog.tablet-drawer[open]")).toBeVisible();
  await expect(page.getByTestId("three-viewer")).toHaveAttribute("data-controls-enabled", "false");
  await page.screenshot({ path: testInfo.outputPath("tablet-data-drawer.png"), fullPage: false });

  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(page.locator(".grid-stack")).toBeVisible();
  await expect.poll(zoomFromHud).toBeCloseTo(userZoom, 2);
  await page.setViewportSize({ width: 1023, height: 768 });
  await expect(page.locator("dialog.tablet-drawer[open]")).toHaveCount(0);
  await expect(page.getByTestId("three-viewer")).toHaveAttribute("data-controls-enabled", "true");

  await dataButton.click();
  await expect(page.locator("dialog.tablet-drawer[open]")).toBeVisible();
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await expect(page.getByTestId("three-viewer")).toHaveAttribute("data-controls-enabled", "true");
});

test("trajectory draft survives responsive remounts and drawer tab changes", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await seedDashboard(page);
  const horizonInput = (scope: ReturnType<typeof page.locator>) => scope.getByLabel(/^Horizon s$/);
  await expect(horizonInput(page.locator(".trajectory-panel"))).toHaveValue("86400");
  await expect(page.locator(".trajectory-panel").getByLabel("Table Hz")).toHaveValue("4");
  await horizonInput(page.locator(".trajectory-panel")).fill("12345");

  await page.setViewportSize({ width: 1023, height: 768 });
  await page.getByRole("button", { name: "Trajectory", exact: true }).click();
  const drawer = page.locator("dialog.tablet-drawer[open]");
  await expect(horizonInput(drawer)).toHaveValue("12345");
  await drawer.getByRole("button", { name: "Data", exact: true }).click();
  await drawer.getByRole("button", { name: "Trajectory", exact: true }).click();
  await expect(horizonInput(drawer)).toHaveValue("12345");

  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(horizonInput(page.locator(".trajectory-panel"))).toHaveValue("12345");
});

test("desktop workbench keeps every panel open and survives tablet round-trips", async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem("cde2.panelLayout.v2", JSON.stringify([{ id: "orbit", x: 9, y: 30, w: 2, h: 2 }]));
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await seedDashboard(page);
  const panelIds = ["objects", "bodies", "trajectory", "maneuver", "spawn", "energy", "events"];
  await expect(page.locator(".grid-stack-item")).toHaveCount(panelIds.length);
  for (const id of panelIds) {
    const panel = page.locator(`.grid-stack-item[gs-id='${id}']`);
    await expect(panel.locator(".panel-header").first()).toBeInViewport();
    await expect(panel.locator(".panel").first()).toBeVisible();
  }
  // The orbit view is the full-screen scene; the old orbit tile is its unobstructed area.
  await expect(page.locator(".grid-stack-item[gs-id='orbit']")).toHaveCount(0);
  const bodies = page.locator(".grid-stack-item[gs-id='bodies']");
  await expect(bodies).toHaveAttribute("gs-x", "2");
  await expect(bodies).toHaveAttribute("gs-w", "6");
  const gridBox = (await page.locator(".grid-stack").boundingBox())!;
  await expect.poll(async () => {
    const view = (await page.getByTestId("scene-viewport").boundingBox())!;
    return [
      Math.abs(view.x - (gridBox.x + gridBox.width * 2 / 12)) <= 12,
      Math.abs(view.width - gridBox.width * 6 / 12) <= 16,
      Math.abs(view.y - gridBox.y) <= 12,
    ];
  }).toEqual([true, true, true]);

  await page.setViewportSize({ width: 1023, height: 768 });
  await expect(page.locator(".tablet-tools")).toBeVisible();
  const savedLayout = await page.evaluate(() => localStorage.getItem("cde2.panelLayout.v3"));
  expect(savedLayout).not.toBeNull();
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(bodies).toBeVisible();
  await expect(bodies).toHaveAttribute("gs-w", "6");
  expect(await page.evaluate(() => localStorage.getItem("cde2.panelLayout.v3"))).toBe(savedLayout);
  await page.reload();
  await expect(page.locator(".grid-stack-item[gs-id='bodies']")).toHaveAttribute("gs-w", "6");
});

test("the previous default v3 layout upgrades to the resident workbench", async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem("cde2.panelLayout.v3", JSON.stringify([
      { id: "orbit", x: 0, y: 0, w: 8, h: 8 },
      { id: "trajectory", x: 8, y: 0, w: 4, h: 4 },
      { id: "maneuver", x: 8, y: 4, w: 4, h: 4 },
      { id: "bodies", x: 0, y: 8, w: 8, h: 7 },
      { id: "spawn", x: 8, y: 8, w: 4, h: 5 },
      { id: "events", x: 8, y: 13, w: 4, h: 3 },
      { id: "energy", x: 0, y: 15, w: 8, h: 3 },
    ]));
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await seedDashboard(page);
  await expect(page.locator(".grid-stack-item[gs-id='orbit']")).toHaveCount(0);
  const bodies = page.locator(".grid-stack-item[gs-id='bodies']");
  await expect(bodies).toHaveAttribute("gs-x", "2");
  await expect(bodies).toHaveAttribute("gs-w", "6");
  await expect(page.locator(".grid-stack-item[gs-id='objects']")).toBeVisible();
  const saved = await page.evaluate(() => JSON.parse(localStorage.getItem("cde2.panelLayout.v3") || "[]") as Array<{ id: string; w: number }>);
  expect(saved).toHaveLength(7);
  expect(saved.some((panel) => panel.id === "orbit")).toBe(false);
  expect(saved.find((panel) => panel.id === "bodies")?.w).toBe(6);
});

test("custom v3 panel coordinates survive migration, reload and responsive changes until reset", async ({ page }) => {
  const customLayout = [
    { id: "orbit", x: 0, y: 0, w: 7, h: 8 },
    { id: "trajectory", x: 8, y: 0, w: 4, h: 4 },
    { id: "maneuver", x: 8, y: 4, w: 4, h: 4 },
    { id: "bodies", x: 0, y: 8, w: 8, h: 7 },
    { id: "spawn", x: 8, y: 8, w: 4, h: 5 },
    { id: "events", x: 8, y: 13, w: 4, h: 3 },
    { id: "energy", x: 0, y: 15, w: 8, h: 3 },
  ].sort((left, right) => left.id.localeCompare(right.id));
  await page.addInitScript((layout) => {
    if (sessionStorage.getItem("cde2.playwright.layout-seeded")) return;
    localStorage.setItem("cde2.panelLayout.v3", JSON.stringify(layout));
    sessionStorage.setItem("cde2.playwright.layout-seeded", "1");
  }, customLayout);
  await page.setViewportSize({ width: 1440, height: 900 });
  await seedDashboard(page);
  // The retired orbit tile is dropped; every other custom coordinate is kept.
  const expectedLayout = customLayout.filter((panel) => panel.id !== "orbit");
  const currentLegacyLayout = () => page.locator(".grid-stack-item:not([gs-id='objects'])").evaluateAll((panels) => panels.map((panel) => ({
    id: panel.getAttribute("gs-id") || "",
    x: Number(panel.getAttribute("gs-x")),
    y: Number(panel.getAttribute("gs-y")),
    w: Number(panel.getAttribute("gs-w")),
    h: Number(panel.getAttribute("gs-h")),
  })).sort((left, right) => left.id.localeCompare(right.id)));
  await expect.poll(currentLegacyLayout).toEqual(expectedLayout);
  const bodies = page.locator(".grid-stack-item[gs-id='bodies']");
  const objects = page.locator(".grid-stack-item[gs-id='objects']");
  await expect(objects).toBeVisible();
  await expect(objects).toHaveAttribute("gs-y", "18");
  expect(await page.evaluate(() => localStorage.getItem("cde2.panelLayout.v3"))).not.toContain("\"orbit\"");
  await page.setViewportSize({ width: 1023, height: 768 });
  await expect(page.locator(".tablet-tools")).toBeVisible();
  const savedLayout = await page.evaluate(() => localStorage.getItem("cde2.panelLayout.v3"));
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect.poll(currentLegacyLayout).toEqual(expectedLayout);
  await page.reload();
  await expect.poll(currentLegacyLayout).toEqual(expectedLayout);
  await expect(objects).toHaveAttribute("gs-y", "18");
  expect(await page.evaluate(() => localStorage.getItem("cde2.panelLayout.v3"))).toBe(savedLayout);

  // "Layout" now lives in the floating scene dock.
  await page.getByTestId("scene-viewport").getByRole("button", { name: "Layout", exact: true }).click();
  await expect(bodies).toHaveAttribute("gs-x", "2");
  await expect(bodies).toHaveAttribute("gs-w", "6");
  await expect(objects).toHaveAttribute("gs-y", "0");
  await page.reload();
  await expect(bodies).toHaveAttribute("gs-w", "6");
  await expect(objects).toHaveAttribute("gs-y", "0");
});

test("object navigation shares focus and reference with the table without editing a maneuver draft", async ({ page }) => {
  const mock = await seedDashboard(page);
  await prepareNativeDraft(page, mock);
  const objects = page.getByTestId("object-list-panel");
  const probe = objects.getByRole("button", { name: `Focus ${SAMPLE_BODIES[1].id}`, exact: true });
  const sun = objects.getByRole("button", { name: "Focus Sun", exact: true });
  const probeRow = page.locator("tr.body-row").filter({ hasText: "Probe-Alpha" });
  const sunRow = page.locator("tr.body-row").filter({ hasText: "Sun" });
  const maneuver = page.locator(".maneuver-panel");
  const duration = maneuver.getByLabel("持续时间 s", { exact: true });
  await duration.fill("93");
  await expect(objects.getByRole("button", { name: "Set reference", exact: true })).toBeDisabled();
  await expect(objects.getByRole("button", { name: "Inertial", exact: true })).toBeDisabled();
  // Connection setup requests read-only maneuver status before navigation.
  // Wait for that request so it cannot arrive after the command baseline.
  await expect.poll(() => mock.commands.some((command) => command.command === "maneuver.status")).toBe(true);
  const maneuverCommands = () => mock.commands.filter((command) => String(command.command).startsWith("maneuver."));
  const commandsBeforeNavigation = maneuverCommands();

  await probe.click();
  await expect(probe).toHaveAttribute("aria-pressed", "true");
  await expect(probeRow).toHaveClass(/is-focused/);
  await objects.getByRole("button", { name: "Set reference", exact: true }).click();
  await expect(probeRow).toHaveClass(/is-reference/);
  await expect(probe).toContainText("REF");

  await sunRow.click({ button: "right" });
  await page.getByRole("button", { name: "聚焦视角", exact: true }).click();
  await expect(sun).toHaveAttribute("aria-pressed", "true");
  await expect(probe).toHaveAttribute("aria-pressed", "false");
  await expect(sunRow).toHaveClass(/is-focused/);
  await expect(probeRow).toHaveClass(/is-reference/);
  await objects.getByRole("button", { name: "Inertial", exact: true }).click();
  await expect(probeRow).not.toHaveClass(/is-reference/);
  await expect(probe).not.toContainText("REF");
  await expect(sun).toHaveAttribute("aria-pressed", "true");
  await expect(maneuver.getByLabel("目标飞船", { exact: true })).toHaveValue(SAMPLE_BODIES[1].id);
  await expect(duration).toHaveValue("93");
  expect(maneuverCommands()).toEqual(commandsBeforeNavigation);
});

async function prepareNativeDraft(page: Page, mock: MockConnection): Promise<void> {
  await page.setViewportSize({ width: 1440, height: 1000 });
  const panel = page.locator(".maneuver-panel");
  mock.send({ ...initPacket(), stream_instance_id: "native-1", context_revision: 0,
    maneuver_capabilities: { enabled: true, reason: "", scene_frame: "simulation_inertial", meters_per_unit: 1000, target_ids: [SAMPLE_BODIES[1].id] } });
  await panel.getByLabel("目标飞船", { exact: true }).selectOption(SAMPLE_BODIES[1].id);
  await panel.getByLabel("规划方式", { exact: true }).selectOption("scheduled");
  await expect(panel.getByRole("button", { name: "预览 Preview", exact: true })).toBeEnabled();
}

function nativeResult(request: JsonPacket, override: JsonPacket = {}): JsonPacket {
  const plan = request.plan as { id: string; revision: number; body_id: string; segments: Array<{ id: string }> };
  return { type: "maneuver_result", ok: true, command: request.command, request_id: request.request_id,
    body_id: request.body_id, stream_instance_id: "native-1", context_revision: 0,
    plan_id: plan?.id, revision: plan?.revision, preview_token: "preview-token",
    preview: { time_s: 12.5, times_s: [12.5, 100], tracks_m: { [String(request.body_id)]: [[1, 2, 3], [10, 20, 30]] },
      nodes: [], final_states: {}, crafts: [{ body_id: request.body_id, fuel_mass_kg: 95 }] }, ...override };
}

async function previewNative(page: Page, mock: MockConnection): Promise<JsonPacket> {
  const panel = page.locator(".maneuver-panel");
  const previous = mock.commands.filter((c) => c.command === "maneuver.preview").length;
  await panel.getByRole("button", { name: "预览 Preview", exact: true }).click();
  await expect.poll(() => mock.commands.filter((c) => c.command === "maneuver.preview").length).toBe(previous + 1);
  return [...mock.commands].reverse().find((c) => c.command === "maneuver.preview")!;
}

test("native maneuver drafts keep seconds and invalidate confirmed preview on edit", async ({ page }) => {
  const mock = await seedDashboard(page);
  await prepareNativeDraft(page, mock);
  const panel = page.locator(".maneuver-panel");
  await page.getByTestId("time-unit").selectOption("min");
  await expect(panel.getByLabel("持续时间 s", { exact: true })).toHaveValue("60");
  const request = await previewNative(page, mock);
  expect((request.plan as { segments: Array<{ duration_s: number }> }).segments[0]?.duration_s).toBe(60);
  mock.send(nativeResult(request));
  const confirm = panel.getByRole("button", { name: "确认 执行", exact: true });
  await expect(confirm).toBeEnabled();
  const before = await workerProbeX(page);
  await panel.getByLabel("持续时间 s", { exact: true }).fill("90");
  await expect(confirm).toBeDisabled();
  expect(await workerProbeX(page)).toBe(before);
});

test("native preview ignores wrong requests and targets and recovers from commit rejection", async ({ page }) => {
  const mock = await seedDashboard(page);
  await prepareNativeDraft(page, mock);
  const panel = page.locator(".maneuver-panel");
  const request = await previewNative(page, mock);
  const confirm = panel.getByRole("button", { name: "确认 执行", exact: true });
  mock.send(nativeResult(request, { request_id: "other-request" }));
  mock.send(nativeResult(request, { body_id: "other-ship" }));
  await expect(confirm).toBeDisabled();
  mock.send(nativeResult(request));
  await expect(confirm).toBeEnabled();
  await confirm.click();
  await expect.poll(() => mock.commands.some((c) => c.command === "maneuver.commit")).toBe(true);
  const commit = mock.commands.find((c) => c.command === "maneuver.commit")!;
  expect(commit.preview_token).toBe("preview-token");
  mock.send(nativeResult(commit, { ok: false, code: "preview_expired", error: "effective time passed" }));
  await expect(panel.getByRole("alert")).toContainText("effective time passed");
  await expect(panel.getByRole("button", { name: "预览 Preview", exact: true })).toBeEnabled();
});

test("native pending commit disconnect never resubmits and requires fresh preview", async ({ page }) => {
  const mock = await seedDashboard(page);
  await prepareNativeDraft(page, mock);
  const panel = page.locator(".maneuver-panel");
  const request = await previewNative(page, mock);
  mock.send(nativeResult(request));
  const confirm = panel.getByRole("button", { name: "确认 执行", exact: true });
  await expect(confirm).toBeEnabled();
  await confirm.click();
  await expect.poll(() => mock.commands.filter((c) => c.command === "maneuver.commit").length).toBe(1);
  await mock.close();
  await expect.poll(() => mock.connectionCount).toBe(2);
  await prepareNativeDraft(page, mock);
  await expect(confirm).toBeDisabled();
  expect(mock.commands.filter((c) => c.command === "maneuver.commit")).toHaveLength(1);
});

test("native panel supports multiple burn nodes, direction curves and safe import errors", async ({ page }) => {
  const mock = await seedDashboard(page);
  await prepareNativeDraft(page, mock);
  const panel = page.locator(".maneuver-panel");
  await panel.getByRole("button", { name: "＋脉冲", exact: true }).click();
  await expect(panel.getByLabel("Δv m/s", { exact: true })).toBeVisible();
  await panel.getByRole("button", { name: "＋燃烧段", exact: true }).click();
  await panel.getByLabel("方向控制", { exact: true }).selectOption("curve");
  await panel.getByLabel("坐标轴", { exact: true }).selectOption("RTN");
  await panel.getByLabel("参考天体", { exact: true }).selectOption("Sun");
  const request = await previewNative(page, mock);
  expect((request.plan as { segments: unknown[] }).segments).toHaveLength(3);
  mock.send(nativeResult(request, { ok: false, error: "reference axes are undefined" }));
  await panel.locator("input[type=file]").setInputFiles({ name: "invalid.json", mimeType: "application/json", buffer: Buffer.from('{"schema":"cde2.maneuver-plan.v1","segments":[null]}') });
  await expect(panel.getByRole("alert")).toContainText("Error");
  await expect(panel.getByLabel("当前机动段", { exact: true }).locator("option")).toHaveCount(3);
});
test("create body numeric input keeps its value and focus while live frames arrive", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const mock = await seedDashboard(page);
  const input = page.locator(".spawn-panel").getByLabel(/^a km$/);
  await input.click();
  await input.press("Control+A");
  await input.press("Backspace");
  await expect(input).toHaveValue("");

  let frameIndex = 0;
  const frameTimer = setInterval(() => {
    mock.send(statePacket(20 + frameIndex * 0.1, { x: frameIndex }));
    frameIndex += 1;
  }, 25);
  try {
    await input.pressSequentially("10000", { delay: 90 });
  } finally {
    clearInterval(frameTimer);
  }

  await expect(input).toHaveValue("10000");
  await expect(input).toBeFocused();
  expect(mock.commands.filter((command) => command.command === "add_body")).toHaveLength(0);
  await page.screenshot({ path: testInfo.outputPath("create-body-10000-km.png"), fullPage: false });

  await input.press("Tab");
  await page.getByTestId("distance-unit").selectOption("m");
  await expect(page.locator(".spawn-panel").getByLabel(/^a m$/)).toHaveValue("10000000");
});

test("unknown events keep stable ids, a 500 item cap, and a 50 row view", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const mock = await seedDashboard(page);
  for (let index = 0; index < 501; index += 1) {
    mock.send({ type: `telemetry_extension_${index}`, value: index, note: "extension payload" });
  }
  const panel = page.locator(".events-panel");
  await expect(panel.locator(".panel-header .muted")).toHaveText("500/500");
  const rows = panel.locator(".event-row");
  await expect(rows).toHaveCount(50);
  const ids = await rows.evaluateAll((elements) => elements.map((element) => Number((element as HTMLElement).dataset.eventId)));
  expect(new Set(ids).size).toBe(50);
  expect(ids).toEqual([...ids].sort((left, right) => left - right));
  await expect(rows.last()).toContainText("telemetry_extension_500");
  await expect(rows.last().locator(".event-label")).toHaveText("telemetry_extension_500");
});

async function openPopoutHarness(browser: Browser): Promise<void> {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await context.addInitScript(observeRenderedMap);
  const sockets: WebSocketRoute[] = [];
  await context.routeWebSocket(/\/ws$/, (socket) => { sockets.push(socket); });
  const page = await context.newPage();
  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  await page.goto("/static/");
  await expect.poll(() => sockets.length).toBe(1);
  sockets[0]!.send(JSON.stringify(initPacket(true)));
  sockets[0]!.send(JSON.stringify(statePacket(20)));
  await expect(page.locator("tr.body-row")).toHaveCount(2);
  await page.evaluate(() => {
    const channel = new BroadcastChannel("cde2.dashboard.sync.v1");
    channel.postMessage({
      kind: "shared_settings",
      sourceWindowId: "legacy-v1-peer",
      sourceIsViewer: false,
      sentAt: Date.now(),
      syncVersion: 1,
      settings: {
        distanceUnit: "Mm",
        timeUnit: "h",
        sceneDistanceUnit: "km",
        projection: "yz",
        globalTrajectory: { futureHorizon: 7_200, futureSamples: 64, maxTrail: 120 },
      },
    });
    channel.close();
  });
  await expect(page.getByTestId("distance-unit")).toHaveValue("Mm");
  await expect(page.getByTestId("time-unit")).toHaveValue("h");
  await expect(page.getByTestId("three-viewer")).toHaveAttribute("data-projection", "yz");
  await page.evaluate(() => {
    const channel = new BroadcastChannel("cde2.dashboard.sync.v1");
    channel.postMessage({
      kind: "camera_state",
      sourceWindowId: "malformed-peer",
      syncVersion: 1,
      cameraState: { zoom: 1 },
    });
    channel.close();
  });
  await page.waitForTimeout(50);
  expect(pageErrors).toEqual([]);
  const popupPromise = page.waitForEvent("popup");
  await page.getByRole("button", { name: "Popout", exact: true }).click();
  const popup = await popupPromise;
  await expect.poll(() => sockets.length).toBe(2);
  sockets[1]!.send(JSON.stringify(initPacket(true)));
  sockets[1]!.send(JSON.stringify(statePacket(20)));
  await expect(popup.getByTestId("three-viewer")).toBeVisible();

  const probeRow = page.locator("tr.body-row").filter({ hasText: "Probe-Alpha" });
  await probeRow.click({ button: "right" });
  await page.getByRole("button", { name: "聚焦视角", exact: true }).click();
  await page.getByRole("button", { name: "XZ", exact: true }).click();
  await expect(popup.locator(".orbit-hud")).toContainText("focus Probe-Alpha");
  await expect(popup.getByRole("button", { name: "XZ", exact: true })).toHaveClass(/active/);
  await expect(page.getByTestId("three-viewer")).toHaveAttribute("data-projection", "xz");
  await expect(popup.getByTestId("three-viewer")).toHaveAttribute("data-projection", "xz");
  await probeRow.click({ button: "right" });
  await page.getByRole("button", { name: "Edit Visual" }).click();
  const editor = page.locator("dialog.visual-dialog");
  await editor.getByLabel("Map symbol").selectOption("icon");
  const popupIcons = () => popup.evaluate(() => (window as any).__mapVisual?.icons.map(Math.round));
  await expect.poll(popupIcons).toEqual([18]);
  await editor.getByRole("button", { name: "Close" }).click();
  await expect.poll(popupIcons).toEqual([]);
  await context.close();
}

test("popout receives focus, projection, and camera state through the existing channel", async ({ browser }) => {
  test.setTimeout(60_000);
  await openPopoutHarness(browser);
});

test("KSP editor port preserves node identity and cancels gestures without runtime mutation", async ({ page }) => {
  const mock = await seedDashboard(page);
  await prepareNativeDraft(page, mock);
  const commandsBefore = mock.commands.length;
  const result = await page.evaluate(async () => {
    const modulePath = "/static/src/stores/maneuvers.ts";
    const { useManeuversStore } = await import(modulePath);
    const store = useManeuversStore();
    const editor = store.editor;
    const original = editor.snapshot();
    let notifications = 0;
    const unsubscribe = editor.subscribe(() => notifications++);
    editor.beginGesture();
    const canceledId = editor.addNode(original.effectiveTimeS + 200, "impulse");
    editor.setNodeDeltaV(canceledId, { radial: -3, prograde: 4, normal: 12 }, "Sun");
    editor.cancelGesture();
    const canceled = editor.snapshot();
    editor.beginGesture();
    const id = editor.addNode(original.effectiveTimeS + 300, "impulse");
    editor.setNodeTime(id, original.effectiveTimeS + 240);
    editor.setNodeDeltaV(id, { radial: -3, prograde: 4, normal: 12 }, "Sun");
    editor.endGesture();
    const saved = editor.snapshot();
    saved.plan.name = "consumer-local-copy";
    const current = editor.snapshot();
    await new Promise((resolve) => setTimeout(resolve, 0));
    unsubscribe();
    return { original, canceled, current, id, notifications };
  });
  expect(result.canceled.plan).toEqual(result.original.plan);
  expect(result.canceled.selectedSegmentId).toBe(result.original.selectedSegmentId);
  const node = result.current.plan.segments.find((s: { id: string }) => s.id === result.id)!;
  expect(node.start_s).toBe(240);
  expect(node.delta_v_m_s).toBe(13);
  expect(node.direction.frame).toBe("RTN");
  expect(node.direction.vector).toEqual([-3 / 13, 4 / 13, 12 / 13]);
  expect(result.current.selectedSegmentId).toBe(result.id);
  expect(result.current.plan.name).not.toBe("consumer-local-copy");
  expect(result.current.canConfirm).toBe(false);
  expect(result.notifications).toBeGreaterThan(1);
  expect(mock.commands.length).toBe(commandsBefore);
});

test("native authoritative revision survives repeated older init metadata", async ({ page }) => {
  const mock = await seedDashboard(page);
  await prepareNativeDraft(page, mock);
  mock.send({ type: "maneuver_state", stream_instance_id: "native-1", context_revision: 1, time_s: 12.5, crafts: [] });
  mock.send(statePacket(20, { x: 321 }));
  await expect.poll(() => workerProbeX(page)).toBe(321);
  const request = await previewNative(page, mock);
  mock.send(nativeResult(request, { context_revision: 1 }));
  const confirm = page.locator(".maneuver-panel").getByRole("button", { name: "确认 执行", exact: true });
  await expect(confirm).toBeEnabled();
  mock.send(statePacket(21, { x: 654 }));
  await expect.poll(() => workerProbeX(page)).toBe(654);
  await expect(confirm).toBeEnabled();
  await confirm.click();
  await expect.poll(() => mock.commands.filter((c) => c.command === "maneuver.commit").length).toBe(1);
  mock.send({ type: "maneuver_state", stream_instance_id: "native-1", context_revision: 2, time_s: 21,
    crafts: [{ body_id: request.body_id, dry_mass_kg: 850, fuel_mass_kg: 99, thrust_n: 0,
      status: "completed", plan: request.plan, start_time_s: 0, pending_revision: 2, error: "" }] });
  const abort = page.locator(".maneuver-panel").getByRole("button", { name: "终止机动", exact: true });
  await expect(abort).toBeVisible();
  await abort.click();
  await expect.poll(() => mock.commands.some((c) => c.command === "maneuver.abort")).toBe(true);
});

test("maneuver status deltas preserve untouched craft and recover a missing revision", async ({ page }) => {
  const mock = await seedDashboard(page);
  await prepareNativeDraft(page, mock);
  const panel = page.locator(".maneuver-panel");
  const id = SAMPLE_BODIES[1].id;
  const row = { body_id: id, dry_mass_kg: 850, fuel_mass_kg: 99, thrust_n: 0, status: "idle", plan: null };
  const state = { type: "maneuver_state", stream_instance_id: "native-1", context_revision: 0,
    state_revision: 10, time_s: 20, crafts: [{ ...row, body_id: "other" }, row] };
  const runtimeTime = () => page.evaluate(async () => {
    const path = "/static/src/stores/maneuvers.ts";
    return (await import(path)).useManeuversStore().runtimeTime;
  });
  mock.send(statePacket(22));
  await expect.poll(runtimeTime).toBe(22);
  mock.send(state);
  await expect(panel).toContainText(/燃料 99(?:\.0+)? kg/);
  expect(await runtimeTime()).toBe(22);
  const delta = { ...state, type: "maneuver_state_delta", schema: "cde2.maneuver-state-delta.v1",
    base_state_revision: 10, state_revision: 11, crafts: [{ ...row, body_id: "other", fuel_mass_kg: 4 }] };
  mock.send(delta);
  mock.send({ ...delta, base_state_revision: 11, state_revision: 12, crafts: [{ ...row, fuel_mass_kg: 97 }] });
  await expect(panel).toContainText(/燃料 97(?:\.0+)? kg/);
  const subscriptions = () => mock.commands.filter(c => c.command === "maneuver.status" && c.state_protocol === delta.schema).length;
  const requests = subscriptions();
  mock.send({ ...delta, base_state_revision: 13, state_revision: 14, crafts: [{ ...row, fuel_mass_kg: 1 }] });
  await expect.poll(subscriptions).toBe(requests + 1);
  await expect(panel).toContainText(/燃料 97(?:\.0+)? kg/);
  mock.send({ ...state, state_revision: 15, crafts: [{ ...row, fuel_mass_kg: 94 }] });
  await expect(panel).toContainText(/燃料 94(?:\.0+)? kg/);
});

test("the full-screen scene takes pointer input only where no panel covers it", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await seedDashboard(page);
  const empty = await page.evaluate(async () => {
    const path = "/static/src/domain/sceneSafeArea.ts";
    const { largestEmptyRect } = await import(path);
    const options = { columns: 12, rowStart: 0, rowEnd: 18, cellWidth: 100, cellHeight: 40, minColumns: 2, minRows: 2 };
    const full = [{ id: "all", x: 0, y: 0, w: 12, h: 18 }];
    const strip = [{ id: "left", x: 0, y: 0, w: 5, h: 18 }, { id: "right", x: 7, y: 0, w: 5, h: 18 }];
    return {
      full: largestEmptyRect(full, options),
      strip: largestEmptyRect(strip, options),
      open: largestEmptyRect([], { ...options, rowEnd: 4 }),
    };
  });
  expect(empty.full).toBeNull();
  expect(empty.strip).toEqual({ x: 5, y: 0, w: 2, h: 18 });
  expect(empty.open).toEqual({ x: 0, y: 0, w: 12, h: 4 });

  const viewer = page.getByTestId("three-viewer");
  const zoom = async (): Promise<number> => Number((await viewer.locator(".orbit-hud").innerText()).match(/zoom\s+([\d.]+)x/)?.[1] || 0);
  const target = async (): Promise<number[]> => page.evaluate(async () => {
    const path = "/static/src/stores/workspace.ts";
    return (await import(path)).useWorkspaceStore().cameraState?.target || [];
  });
  const view = (await page.getByTestId("scene-viewport").boundingBox())!;
  const table = (await page.locator(".bodies-panel .body-table-scroll").boundingBox())!;

  const beforeWheel = await zoom();
  await page.mouse.move(table.x + table.width / 2, table.y + table.height / 2);
  await page.mouse.wheel(0, -400);
  await page.waitForTimeout(300);
  expect(await zoom()).toBeCloseTo(beforeWheel, 5);
  await page.mouse.move(view.x + view.width / 2, view.y + view.height / 2);
  await page.mouse.wheel(0, -400);
  await expect.poll(zoom).toBeGreaterThan(beforeWheel);

  await page.waitForTimeout(400);
  const beforePan = await target();
  await page.mouse.move(table.x + 40, table.y + table.height / 2);
  await page.mouse.down({ button: "right" });
  await page.mouse.move(table.x + 140, table.y + table.height / 2, { steps: 5 });
  await page.mouse.up({ button: "right" });
  await page.waitForTimeout(300);
  expect(await target()).toEqual(beforePan);
  await page.mouse.move(view.x + view.width / 2, view.y + view.height / 2);
  await page.mouse.down({ button: "right" });
  await page.mouse.move(view.x + view.width / 2 + 90, view.y + view.height / 2 + 30, { steps: 5 });
  await page.mouse.up({ button: "right" });
  await expect.poll(target).not.toEqual(beforePan);
});

test("the scene renders on demand and keeps one WebGL context across breakpoints", async ({ page }) => {
  await page.addInitScript(() => {
    const counts = { webgl: 0 };
    (window as any).__sceneContexts = counts;
    const getContext = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (this: HTMLCanvasElement, kind: string, ...rest: unknown[]) {
      if (kind === "webgl2" || kind === "webgl") counts.webgl += 1;
      return (getContext as (...args: unknown[]) => unknown).call(this, kind, ...rest);
    } as typeof HTMLCanvasElement.prototype.getContext;
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await seedDashboard(page);
  const viewer = page.getByTestId("three-viewer");
  const renders = async (): Promise<number> => Number(await viewer.getAttribute("data-render-count"));
  await expect.poll(renders).toBeGreaterThan(0);
  // Let damping, the deferred grid and the first frames settle before sampling idle.
  await page.waitForTimeout(1200);
  const idle = await renders();
  await page.waitForTimeout(500);
  expect(await renders()).toBe(idle);
  const view = (await page.getByTestId("scene-viewport").boundingBox())!;
  await page.mouse.move(view.x + view.width / 2, view.y + view.height / 2);
  await page.mouse.wheel(0, -300);
  await expect.poll(renders).toBeGreaterThan(idle);

  await page.setViewportSize({ width: 1023, height: 768 });
  await expect(page.locator(".tablet-tools")).toBeVisible();
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(page.locator(".grid-stack")).toBeVisible();
  expect(await page.evaluate(() => (window as any).__sceneContexts.webgl)).toBe(1);
});

test("theme and transparency choices apply live, persist, and never allocate scene buffers", async ({ browser }) => {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await context.addInitScript(() => {
    const stats = { created: 0 };
    (window as any).__themeBuffers = stats;
    const proto = WebGL2RenderingContext.prototype;
    const create = proto.createBuffer;
    proto.createBuffer = function () { stats.created += 1; return create.call(this); };
  });
  const page = await context.newPage();
  await seedDashboard(page);
  const html = page.locator("html");
  const viewer = page.getByTestId("three-viewer");
  const toolbar = page.getByTestId("dashboard-toolbar");
  await expect(html).toHaveAttribute("data-theme", "dark");
  await expect(viewer).toHaveAttribute("data-scene-theme", "dark");
  const darkHeight = (await toolbar.boundingBox())!.height;
  await page.waitForTimeout(400);
  const buffersBefore = await page.evaluate(() => (window as any).__themeBuffers.created);
  const themes = page.getByTestId("theme-toggle");
  for (let index = 0; index < 5; index += 1) {
    await themes.getByRole("button", { name: "Light", exact: true }).click();
    await expect(viewer).toHaveAttribute("data-scene-theme", "light");
    await themes.getByRole("button", { name: "Dark", exact: true }).click();
    await expect(viewer).toHaveAttribute("data-scene-theme", "dark");
  }
  await page.waitForTimeout(200);
  expect(await page.evaluate(() => (window as any).__themeBuffers.created)).toBe(buffersBefore);

  await themes.getByRole("button", { name: "Light", exact: true }).click();
  await expect(html).toHaveAttribute("data-theme", "light");
  expect((await toolbar.boundingBox())!.height).toBe(darkHeight);
  const panel = page.locator(".grid-stack-item-content > .panel").first();
  await expect.poll(() => panel.evaluate((element) => getComputedStyle(element).backdropFilter)).toContain("blur");
  await page.getByTestId("transparency-toggle").click();
  await expect(html).toHaveAttribute("data-transparency", "reduced");
  await expect.poll(() => panel.evaluate((element) => getComputedStyle(element).backdropFilter)).toBe("none");

  await page.reload();
  await expect(html).toHaveAttribute("data-theme", "light");
  await expect(html).toHaveAttribute("data-transparency", "reduced");
  await expect(page.getByTestId("three-viewer")).toHaveAttribute("data-scene-theme", "light");

  const popupPromise = page.waitForEvent("popup");
  // Keep the popout's own stream socket mocked; appearance does not depend on stream data.
  await context.routeWebSocket(/\/ws$/, () => {});
  await page.getByRole("button", { name: "Popout", exact: true }).click();
  const popup = await popupPromise;
  await expect(popup.locator("html")).toHaveAttribute("data-theme", "light");
  await page.getByTestId("theme-toggle").getByRole("button", { name: "Dark", exact: true }).click();
  await expect(popup.locator("html")).toHaveAttribute("data-theme", "dark");
  await expect(popup.getByTestId("three-viewer")).toHaveAttribute("data-scene-theme", "dark");
  await context.close();
});

test("glass opacity and blur sliders apply live and persist", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await seedDashboard(page);
  const panel = page.locator(".grid-stack-item-content > .panel").first();
  const alpha = () => panel.evaluate((element) => {
    const match = /\/\s*([\d.]+)\)/.exec(getComputedStyle(element).backgroundColor);
    return match ? Number(match[1]) : 1;
  });
  await page.getByTestId("glass-settings-toggle").click();
  const settings = page.getByTestId("glass-settings");
  await expect(settings).toBeVisible();
  await settings.getByTestId("glass-opacity").fill("0");
  await expect.poll(alpha).toBeLessThan(0.01);
  await settings.getByTestId("glass-opacity").fill("80");
  await expect.poll(alpha).toBeCloseTo(0.8, 2);
  await settings.getByTestId("glass-blur").fill("30");
  await expect.poll(() => panel.evaluate((element) => getComputedStyle(element).backdropFilter)).toContain("blur(30px)");
  await page.reload();
  await expect.poll(alpha).toBeCloseTo(0.8, 2);
  await expect.poll(() => panel.evaluate((element) => getComputedStyle(element).backdropFilter)).toContain("blur(30px)");
  // Solid overrides the chosen opacity without forgetting it.
  await page.getByTestId("transparency-toggle").click();
  await expect.poll(alpha).toBe(1);
  await page.getByTestId("transparency-toggle").click();
  await expect.poll(alpha).toBeCloseTo(0.8, 2);
});

test("window mode stacks freely with grid snapping, raising, resizing and maximize", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await seedDashboard(page);
  await page.getByTestId("glass-settings-toggle").click();
  await page.getByTestId("layout-mode").getByRole("button", { name: "Windows", exact: true }).click();
  await page.keyboard.press("Escape");
  const windows = page.locator(".floating-window");
  await expect(windows).toHaveCount(7);
  await expect(page.locator(".grid-stack")).toHaveCount(0);

  const stored = () => page.evaluate(() => JSON.parse(localStorage.getItem("cde2.windowLayout.v1") || "[]") as Array<{ id: string; x: number; y: number; w: number; h: number; maximized?: boolean }>);
  const events = page.locator(".floating-window[data-window-id='events']");
  const objects = page.locator(".floating-window[data-window-id='objects']");
  const z = (locator: typeof events) => locator.evaluate((element) => Number(getComputedStyle(element).zIndex));

  // Drag by the title bar: the stored origin lands on the 24 px grid, not on another window's edge.
  const title = (await objects.locator(".panel-header").boundingBox())!;
  await page.mouse.move(title.x + 60, title.y + title.height / 2);
  await page.mouse.down();
  await page.mouse.move(title.x + 60 + 377, title.y + title.height / 2 + 213, { steps: 8 });
  await expect(page.getByTestId("window-workspace")).toHaveClass(/shows-grid/);
  await page.mouse.up();
  await expect.poll(async () => (await stored()).find((rect) => rect.id === "objects")?.x).toBeGreaterThan(300);
  const moved = (await stored()).find((rect) => rect.id === "objects")!;
  expect(moved.x % 24).toBe(0);
  expect(moved.y % 24).toBe(0);
  // Windows may overlap; the last one touched is on top.
  expect(await z(objects)).toBeGreaterThan(await z(events));
  await events.locator(".panel-header").click({ position: { x: 40, y: 12 } });
  await expect.poll(() => z(events)).toBeGreaterThan(await z(objects));

  // Resize from the bottom-right corner, also snapped.
  const before = (await stored()).find((rect) => rect.id === "events")!;
  const corner = (await events.locator(".window-resize--se").boundingBox())!;
  await page.mouse.move(corner.x + corner.width / 2, corner.y + corner.height / 2);
  await page.mouse.down();
  await page.mouse.move(corner.x - 101, corner.y - 53, { steps: 6 });
  await page.mouse.up();
  await expect.poll(async () => (await stored()).find((rect) => rect.id === "events")!.w).toBeLessThan(before.w);
  const resized = (await stored()).find((rect) => rect.id === "events")!;
  expect((resized.x + resized.w) % 24).toBe(0);
  expect((resized.y + resized.h) % 24).toBe(0);

  // Alt drags place freely, off the grid.
  const freeTitle = (await objects.locator(".panel-header").boundingBox())!;
  await page.mouse.move(freeTitle.x + 60, freeTitle.y + freeTitle.height / 2);
  await page.keyboard.down("Alt");
  await page.mouse.down();
  await page.mouse.move(freeTitle.x + 60 + 13, freeTitle.y + freeTitle.height / 2 + 7, { steps: 4 });
  await page.mouse.up();
  await page.keyboard.up("Alt");
  await expect.poll(async () => (await stored()).find((rect) => rect.id === "objects")!.x).toBe(moved.x + 13);

  // Double-click the title bar to maximize, and again to restore.
  await objects.locator(".panel-header").dblclick({ position: { x: 40, y: 12 } });
  await expect(objects).toHaveClass(/is-maximized/);
  const workspaceBox = (await page.getByTestId("window-workspace").boundingBox())!;
  await expect.poll(async () => (await objects.boundingBox())!.width).toBeGreaterThan(workspaceBox.width - 20);
  await objects.locator(".panel-header").dblclick({ position: { x: 40, y: 12 } });
  await expect(objects).not.toHaveClass(/is-maximized/);

  // The arrangement and mode survive reload; the scene still frames the largest free region.
  const saved = await stored();
  await page.reload();
  await expect(page.locator(".floating-window")).toHaveCount(7);
  expect(await stored()).toEqual(saved);
  await expect(page.getByTestId("scene-viewport")).toBeVisible();

  // Tiles mode returns the grid; the window arrangement is kept for next time.
  await page.getByTestId("glass-settings-toggle").click();
  await page.getByTestId("layout-mode").getByRole("button", { name: "Tiles", exact: true }).click();
  await expect(page.locator(".grid-stack-item")).toHaveCount(7);
  await expect(page.locator(".floating-window")).toHaveCount(0);
  expect(await stored()).toEqual(saved);
});

test("liquid glass refracts the scene through the ported filter graph and reacts to the pointer", async ({ page }) => {
  // Clear, unfrosted glass over a vivid pattern makes the displacement measurable.
  await page.addInitScript(() => {
    localStorage.setItem("cde2.glassOpacity", "0");
    localStorage.setItem("cde2.glassBlur", "0");
    // Auto quality is exercised separately; this test measures the lens itself.
    localStorage.setItem("cde2.glassQuality", "full");
    localStorage.setItem("cde2.glassMode", "standard");
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await seedDashboard(page);
  await page.addStyleTag({ content: ".scene-layer::before { content: ''; position: absolute; inset: 0; z-index: 0; pointer-events: none; background: repeating-linear-gradient(90deg, #ff3399 0 4px, #001133 4px 30px), repeating-linear-gradient(0deg, #33ccff 0 4px, transparent 4px 30px); }" });
  const panel = page.locator(".grid-stack-item-content > .bodies-panel");
  const filterStateOf = (locator: typeof panel) => locator.evaluate((element) => {
    const id = /#([\w-]+)/.exec(getComputedStyle(element).backdropFilter)?.[1] || "";
    const filter = document.getElementById(id);
    return {
      backdrop: getComputedStyle(element).backdropFilter,
      maps: filter ? filter.querySelectorAll("feDisplacementMap").length : 0,
      scales: filter ? [...filter.querySelectorAll("feDisplacementMap")].map((node) => Number(node.getAttribute("scale"))) : [],
      href: filter?.querySelector("feImage")?.getAttribute("href")?.slice(0, 22) || "",
      rims: element.querySelectorAll(":scope > .lg-rim").length,
      hostBackdropRoot: getComputedStyle(element.parentElement!).backdropFilter,
    };
  });
  const filterState = () => filterStateOf(panel);

  // Standard lens. Small chrome splits color (three per-channel displacements);
  // large panels use one displacement unless color split on panels is enabled.
  await expect.poll(async () => (await filterState()).maps).toBe(1);
  expect((await filterStateOf(page.locator(".scene-dock"))).maps).toBe(3);
  await page.evaluate(async () => {
    const path = "/static/src/appearance.ts";
    (await import(path)).setPanelAberration(true);
  });
  await expect.poll(async () => (await filterState()).maps).toBe(3);
  const standard = await filterState();
  expect(standard.backdrop).toMatch(/url\(/);
  expect(standard.hostBackdropRoot).toBe("none");
  expect(standard.rims).toBe(1);
  expect(standard.href).toBe("data:image/jpeg;base64");
  expect(standard.scales[0]).toBe(70);
  expect(standard.scales[2]).toBeLessThan(standard.scales[0]!);

  // The lens visibly bends the backdrop; the scene outside the glass is untouched.
  const box = (await panel.boundingBox())!;
  const inside = { x: box.x + 6, y: box.y + 40, width: 180, height: 60 };
  // A patch of bare scene inside the unobstructed area (no glass surface covers it).
  const view = (await page.getByTestId("scene-viewport").boundingBox())!;
  const outside = { x: view.x + view.width / 2 - 60, y: view.y + view.height / 2 - 20, width: 120, height: 40 };
  await page.waitForTimeout(300);
  const [refractedInside, refractedOutside] = [await page.screenshot({ clip: inside }), await page.screenshot({ clip: outside })];
  await page.evaluate(async () => {
    const path = "/static/src/appearance.ts";
    (await import(path)).setRefraction("off");
  });
  await expect.poll(async () => (await filterState()).backdrop).not.toMatch(/url\(/);
  await page.waitForTimeout(300);
  expect((await page.screenshot({ clip: inside })).equals(refractedInside)).toBe(false);
  expect((await page.screenshot({ clip: outside })).equals(refractedOutside)).toBe(true);
  await page.evaluate(async () => {
    const path = "/static/src/appearance.ts";
    (await import(path)).setRefraction("on");
  });

  // Popover controls rebuild the filter live.
  await page.getByTestId("glass-settings-toggle").click();
  const settings = page.getByTestId("glass-settings");
  await settings.getByTestId("glass-aberration").fill("0");
  await expect.poll(async () => (await filterState()).maps).toBe(1);
  await settings.getByTestId("glass-refraction-scale").fill("120");
  await expect.poll(async () => (await filterState()).scales).toEqual([120]);
  await settings.getByTestId("glass-mode").getByRole("button", { name: "Bevel", exact: true }).click();
  await expect.poll(async () => (await filterState()).href).toBe("data:image/png;base64,");
  await settings.getByTestId("glass-mode").getByRole("button", { name: "Polar", exact: true }).click();
  await expect.poll(async () => (await filterState()).href).toBe("data:image/jpeg;base64");
  await page.reload();
  await expect.poll(async () => (await filterState()).scales).toEqual([120]);
  await page.keyboard.press("Escape");

  // Rim highlights follow the pointer; the dock is elastic, data panels stay still.
  const angle = () => panel.evaluate((element) => element.style.getPropertyValue("--lg-angle"));
  await page.mouse.move(box.x + 20, box.y + 20);
  await expect.poll(angle).not.toBe("");
  const firstAngle = await angle();
  await page.mouse.move(box.x + box.width - 20, box.y + box.height - 20, { steps: 4 });
  await expect.poll(angle).not.toBe(firstAngle);
  expect(await panel.evaluate((element) => getComputedStyle(element.parentElement!).transform)).toBe("none");
  const dock = page.locator(".scene-dock");
  const dockBox = (await dock.boundingBox())!;
  await page.mouse.move(dockBox.x + dockBox.width + 80, dockBox.y + dockBox.height + 60, { steps: 3 });
  await expect.poll(() => dock.evaluate((element) => getComputedStyle(element).transform)).not.toBe("none");
  await page.evaluate(async () => {
    const path = "/static/src/appearance.ts";
    (await import(path)).setGlassElasticity(0);
  });
  await page.mouse.move(dockBox.x + dockBox.width + 70, dockBox.y + dockBox.height + 50);
  await expect.poll(() => dock.evaluate((element) => getComputedStyle(element).transform)).toBe("none");

  // Solid removes the lens and the pointer-driven rims.
  await page.getByTestId("transparency-toggle").click();
  await expect.poll(async () => (await filterState()).backdrop).toBe("none");
  expect(await panel.locator(":scope > .lg-rim").first().evaluate((element) => getComputedStyle(element).display)).toBe("none");
});

test("auto glass quality steps down only when scene frames are slow, and a chosen level overrides it", async ({ page }) => {
  // Start pinned so real (software-rendered) frames during seeding cannot move the level.
  await page.addInitScript(() => localStorage.setItem("cde2.glassQuality", "full"));
  await page.setViewportSize({ width: 1440, height: 900 });
  await seedDashboard(page);
  const panel = page.locator(".grid-stack-item-content > .bodies-panel");
  const dock = page.locator(".scene-dock");
  const hasLens = (locator: typeof panel) => locator.evaluate((element) => /url\(/.test(getComputedStyle(element).backdropFilter));
  await expect.poll(() => hasLens(panel)).toBe(true);
  // With the scene idle, synthetic scene-frame timings make each step deterministic.
  const renders = async (): Promise<number> => Number(await page.getByTestId("three-viewer").getAttribute("data-render-count"));
  let previous = -1;
  await expect.poll(async () => { const now = await renders(); const still = now === previous; previous = now; return still; }, { intervals: [250], timeout: 20_000 }).toBe(true);
  const glass = async <T>(action: string, argument?: unknown): Promise<T> => page.evaluate(async ({ action, argument }) => {
    const path = "/static/src/domain/liquidGlass.ts";
    const module = await import(path);
    if (action === "software") module.setSoftwareRenderer(argument as boolean);
    if (action === "feed") {
      // One evaluation window (the first interval after the time jump is ignored).
      let now = performance.now() + 10_000;
      for (let i = 0; i <= 24; i += 1) module.noteSceneFrame((now += argument as number));
    }
    return module.glassQualityState.autoLevel as T;
  }, { action, argument });
  // Behave like a GPU machine regardless of the test browser's renderer.
  await glass("software", false);
  await page.getByTestId("glass-settings-toggle").click();
  const quality = page.getByTestId("glass-quality");
  await quality.getByRole("button", { name: "Auto", exact: true }).click();
  expect(await glass("level")).toBe("full");

  // Fast frames keep everything; slow frames step full → chrome → frost.
  expect(await glass("feed", 16)).toBe("full");
  await expect.poll(() => hasLens(panel)).toBe(true);
  expect(await glass("feed", 110)).toBe("chrome");
  await expect.poll(() => hasLens(panel)).toBe(false);
  expect(await hasLens(dock)).toBe(true);
  await expect(page.locator("html")).toHaveAttribute("data-glass-quality", "chrome");
  await expect(page.getByTestId("glass-quality-auto-note")).toContainText("110 ms");
  expect(await glass("feed", 16)).toBe("chrome");
  expect(await glass("feed", 90)).toBe("frost");
  await expect.poll(() => hasLens(dock)).toBe(false);
  // Frost keeps the glass itself.
  expect(await panel.evaluate((element) => getComputedStyle(element).backdropFilter)).toContain("blur");

  // A chosen level overrides auto; choosing auto again starts from the baseline.
  await quality.getByRole("button", { name: "Full", exact: true }).click();
  await expect.poll(() => hasLens(panel)).toBe(true);
  await expect(page.getByTestId("glass-quality-auto-note")).toHaveCount(0);
  await quality.getByRole("button", { name: "Chrome", exact: true }).click();
  await expect.poll(() => hasLens(panel)).toBe(false);
  expect(await hasLens(dock)).toBe(true);
  await quality.getByRole("button", { name: "Auto", exact: true }).click();
  await expect.poll(() => hasLens(panel)).toBe(true);

  // A software WebGL renderer starts at frost and says why.
  expect(await glass("software", true)).toBe("frost");
  await expect.poll(() => hasLens(dock)).toBe(false);
  await expect(page.getByTestId("glass-quality-auto-note")).toContainText("software");
});

test("corner radius, edge lines and bevel curvature are adjustable and persist", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("cde2.glassQuality", "full"));
  await page.setViewportSize({ width: 1440, height: 900 });
  await seedDashboard(page);
  const panel = page.locator(".grid-stack-item-content > .bodies-panel");
  const dock = page.locator(".scene-dock");
  const radius = (locator: typeof panel) => locator.evaluate((element) => getComputedStyle(element).borderTopLeftRadius);
  const edgeAlpha = () => panel.evaluate((element) => {
    // Chromium serializes rgb() alpha as "rgba(r, g, b, a)" or "rgb(r g b / a)"; opaque colors have none.
    const color = getComputedStyle(element).borderTopColor;
    const match = /(?:\/|,)\s*([\d.]+)\)$/.exec(color);
    return color.startsWith("rgba(") || color.includes("/") ? Number(match?.[1] ?? 1) : 1;
  });
  const rimMap = () => panel.evaluate((element) => {
    const id = /#([\w-]+)/.exec(getComputedStyle(element).backdropFilter)?.[1] || "";
    return document.getElementById(id)?.querySelector("feImage")?.getAttribute("href") || "";
  });
  // Bevel is the default lens; its map is generated per surface.
  await expect.poll(async () => (await rimMap()).slice(0, 22)).toBe("data:image/png;base64,");
  await page.getByTestId("glass-settings-toggle").click();
  const settings = page.getByTestId("glass-settings");

  await settings.getByTestId("glass-radius").fill("6");
  await expect.poll(() => radius(panel)).toBe("6px");
  expect(await radius(dock)).toBe("6px");
  await settings.getByTestId("glass-radius").fill("28");
  await expect.poll(() => radius(panel)).toBe("28px");

  // Edge lines scale every white border and rim; 0 removes the outline entirely.
  const defaultEdge = await edgeAlpha();
  await settings.getByTestId("glass-edge").fill("0");
  await expect.poll(edgeAlpha).toBe(0);
  await settings.getByTestId("glass-edge").fill("100");
  await expect.poll(edgeAlpha).toBeGreaterThan(defaultEdge);

  // Curvature and width reshape the bevel's displacement map.
  const before = await rimMap();
  await settings.getByTestId("glass-curvature").fill("100");
  await expect.poll(rimMap).not.toBe(before);
  const curved = await rimMap();
  await settings.getByTestId("glass-bevel").fill("48");
  await expect.poll(rimMap).not.toBe(curved);

  await page.reload();
  await expect.poll(() => radius(panel)).toBe("28px");
  expect(await edgeAlpha()).toBeGreaterThan(defaultEdge);
  expect(await page.evaluate(() => [localStorage.getItem("cde2.glassCurvature"), localStorage.getItem("cde2.glassBevel")])).toEqual(["100", "48"]);
});
