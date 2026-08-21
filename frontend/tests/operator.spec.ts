import { expect, test, type Browser, type Page } from "@playwright/test";
import { cloneConfig, EMPTY_CONFIG, type OperatorConfig } from "../src/operator/types";

interface MockOperator {
  actions: Array<Record<string, unknown>>;
  authFrames: Array<Record<string, unknown>>;
  bootstrapCalls: number;
  previewCalls: number;
  saveCalls: number;
  sendEvent: (event: Record<string, unknown>) => void;
  updateServerTimeScale: (value: string) => void;
  rejectNextAction: (payload: Record<string, unknown>) => void;
}

function commands() {
  return [
    { kind: "workflow.dashboard", argv: ["python", "dashboard.py"], cwd: "C:/workspace", display: "python dashboard.py --listen 127.0.0.1:7777" },
    { kind: "workflow.streamer", argv: ["python", "rebound_to_jolt.py"], cwd: "C:/workspace", display: "python rebound_to_jolt.py --mode tcp --port 7777" },
    { kind: "dashboard", argv: ["python", "dashboard.py"], cwd: "C:/workspace", display: "python dashboard.py --listen 127.0.0.1:7777" },
    { kind: "streamer", argv: ["python", "rebound_to_jolt.py"], cwd: "C:/workspace", display: "python rebound_to_jolt.py --mode tcp --port 7777" },
    { kind: "jolt", argv: ["JoltConsumer.exe"], cwd: "C:/workspace", display: "JoltConsumer.exe --rails solar.trk" },
    { kind: "ephemeris", argv: ["python", "scripts/create_solar_system_from_spice.py"], cwd: "C:/workspace", display: "python scripts/create_solar_system_from_spice.py" },
    { kind: "gmat.batch", argv: ["python", "scripts/run_gmat_batch.py"], cwd: "C:/workspace", display: "python scripts/run_gmat_batch.py --jobs 4" },
  ];
}

function backendConfig(): OperatorConfig {
  const config = cloneConfig(EMPTY_CONFIG);
  // The Python API is allowed to serialize numeric editor values as numbers.
  (config.runtime as unknown as Record<string, unknown>).timeScale = 2;
  (config.runtime as unknown as Record<string, unknown>).outputFps = 24;
  (config.dashboard as unknown as Record<string, unknown>).webPort = 9099;
  config.dashboard.replayPath = "C:/fixtures/original.jsonl";
  config.gmat.batchWorkers = "4";
  return config;
}

async function installOperatorMock(page: Page): Promise<MockOperator> {
  const state: MockOperator = {
    actions: [], authFrames: [], bootstrapCalls: 0, previewCalls: 0, saveCalls: 0,
    sendEvent: () => undefined,
    updateServerTimeScale: () => undefined,
    rejectNextAction: () => undefined,
  };
  let revision = 7;
  let eventSeq = 11;
  let config = backendConfig();
  let nextActionError: Record<string, unknown> | null = null;
  state.rejectNextAction = (payload) => { nextActionError = payload; };
  const processes = {
    dashboard: { key: "dashboard", state: "running", runId: "dash-run-1", pid: 4100, activeConfigRevision: 7 },
    streamer: { key: "streamer", state: "stopped" },
    jolt: { key: "jolt", state: "stopped" },
    jolt_build: { key: "jolt_build", state: "running", runId: "build-run-1", pid: 4200 },
    ephemeris: { key: "ephemeris", state: "stopped" },
    gmat: { key: "gmat", state: "stopped" },
  };
  const previews = () => ({ commands: commands(), previewHash: `preview-${revision}`, issues: [] });

  await page.routeWebSocket(/\/api\/operator\/v1\/events$/, (socket) => {
    state.sendEvent = (event) => {
      eventSeq = Math.max(eventSeq, Number(event.seq || 0));
      socket.send(JSON.stringify(event));
    };
    state.updateServerTimeScale = (value) => {
      const next = cloneConfig(config);
      next.runtime.timeScale = value;
      config = next;
      revision += 1;
    };
    socket.onMessage((raw) => {
      const frame = JSON.parse(typeof raw === "string" ? raw : raw.toString("utf8")) as Record<string, unknown>;
      state.authFrames.push(frame);
      if (frame.type === "auth") {
        state.sendEvent({ type: "log", seq: 12, payload: { seq: 12, slot: "dashboard", line: "event stream online" } });
      }
    });
  });

  await page.route(/\/api\/operator\/v1\//, async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const token = request.headers()["x-cde2-operator-token"];
    if (token !== "playwright-token") {
      await route.fulfill({ status: 401, json: { error: "missing auth token" } });
      return;
    }
    if (path.endsWith("/bootstrap")) {
      state.bootstrapCalls += 1;
      await route.fulfill({ json: { schemaVersion: 1, revision, config, previews: previews(), processes, eventSeq, dashboardUrl: "http://127.0.0.1:9099", authHeader: "X-CDE2-Operator-Token" } });
      return;
    }
    if (path.endsWith("/preview")) {
      state.previewCalls += 1;
      const body = request.postDataJSON() as { config: OperatorConfig };
      const issues = body.config.dashboard.listenPort === ""
        ? [{ path: "dashboard.listenPort", code: "required", message: "Port is required" }]
        : body.config.dashboard.webPort === "abc"
          ? [{ path: "dashboard.webPort", code: "integer", message: "Port must be an integer" }]
          : [];
      const normalized = cloneConfig(body.config);
      if (body.config.dashboard.webPort === "abc") normalized.dashboard.webPort = "8788";
      normalized.ephemeris.bspPaths = normalized.ephemeris.bspPaths.filter(Boolean);
      await route.fulfill({ json: { config: normalized, commands: commands(), previewHash: `draft-${state.previewCalls}`, issues } });
      return;
    }
    if (path.endsWith("/config") && request.method() === "PUT") {
      state.saveCalls += 1;
      const body = request.postDataJSON() as { config: OperatorConfig };
      config = body.config;
      revision += 1;
      await route.fulfill({ json: { schemaVersion: 1, revision, config, previews: previews(), processes, eventSeq: 12 } });
      return;
    }
    if (path.endsWith("/actions")) {
      const body = request.postDataJSON() as Record<string, unknown>;
      state.actions.push(body);
      if (nextActionError) {
        const payload = nextActionError;
        nextActionError = null;
        await route.fulfill({ status: 409, json: payload });
        return;
      }
      await route.fulfill({ json: { ok: true, action: body.action, processes, dashboardUrl: "http://127.0.0.1:9099", message: "accepted" } });
      return;
    }
    if (path.endsWith("/files/pick")) {
      await route.fulfill({ json: { cancelled: false, paths: ["C:/fixtures/picked.jsonl"] } });
      return;
    }
    if (path.endsWith("/logs")) {
      await route.fulfill({ json: { entries: [{ seq: 3, timestamp: "2026-07-14T04:00:00Z", slot: "dashboard", runId: "dash-run-1", line: "bootstrap line" }], nextSeq: 3, dropped: 0 } });
      return;
    }
    await route.fulfill({ status: 404, json: { error: `unhandled ${path}` } });
  });
  return state;
}

async function openOperator(page: Page): Promise<MockOperator> {
  const mock = await installOperatorMock(page);
  await page.goto("/static/operator.html#token=playwright-token");
  await expect(page.getByTestId("operator-run-page")).toBeVisible();
  await expect.poll(() => mock.authFrames.length).toBeGreaterThan(0);
  return mock;
}

test("hydrates backend values, previews once per edit, picks files, and preserves stop runId", async ({ page }, testInfo) => {
  const mock = await openOperator(page);
  await expect(page.getByLabel("Time scale", { exact: true })).toHaveValue("2");
  await expect(page.locator(".op-process").filter({ hasText: "Dashboard" })).toContainText("PID 4100");
  await page.waitForTimeout(700);
  expect(mock.previewCalls).toBe(0);

  await page.getByLabel("Time scale", { exact: true }).fill("4");
  await expect(page.locator(".op-notice--warning")).toBeVisible();
  await expect.poll(() => mock.previewCalls).toBe(1);
  await expect(page.getByTestId("operator-preview")).toContainText("python dashboard.py");
  await page.waitForTimeout(800);
  expect(mock.previewCalls).toBe(1);
  await page.screenshot({ path: testInfo.outputPath("operator-run.png"), fullPage: false });

  await page.getByRole("button", { name: "组件", exact: true }).click();
  await expect(page.getByTestId("operator-components-page")).toBeVisible();
  await expect(page.getByLabel("Web port", { exact: true })).toHaveValue("9099");
  await page.getByRole("button", { name: "回放 JSONL", exact: true }).click();
  const replay = page.getByLabel("Replay JSONL", { exact: true });
  await replay.locator("xpath=..").getByRole("button", { name: "浏览", exact: true }).click();
  await expect(replay).toHaveValue("C:/fixtures/picked.jsonl");

  const savesBeforeStop = mock.saveCalls;
  await page.getByRole("button", { name: "停止 Dashboard", exact: true }).click();
  await expect.poll(() => mock.actions.some((action) => action.action === "process.stopDashboard")).toBe(true);
  const stop = mock.actions.find((action) => action.action === "process.stopDashboard");
  expect(stop?.runId).toBe("dash-run-1");
  expect(mock.saveCalls).toBe(savesBeforeStop);

  await page.getByRole("button", { name: "Jolt", exact: true }).click();
  await page.getByRole("button", { name: "停止构建", exact: true }).click();
  await expect.poll(() => mock.actions.some((action) => action.action === "process.stopJoltBuild")).toBe(true);
  expect(mock.actions.find((action) => action.action === "process.stopJoltBuild")?.runId).toBe("build-run-1");

  await page.getByRole("button", { name: /^日志/ }).click();
  const drawer = page.getByTestId("operator-log-drawer");
  await expect(drawer).toContainText("bootstrap line");
  await expect(drawer).toContainText("event stream online");
  await expect(drawer).toContainText("dashboard");
});

test("component fields follow source, output, and future backend modes", async ({ page }) => {
  await openOperator(page);
  await page.getByRole("button", { name: "组件", exact: true }).click();
  const source = page.getByLabel("Source", { exact: true });
  await source.selectOption("rails");
  await expect(page.getByLabel("Dynamic backend", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Integrator", { exact: true })).toHaveCount(0);

  await page.getByLabel("Output mode", { exact: true }).selectOption("file");
  await expect(page.getByLabel("JSONL output", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Output host", { exact: true })).toHaveCount(0);

  await source.selectOption("rebound");
  await page.getByRole("button", { name: /Future trail prediction/ }).click();
  await page.getByLabel("Future backend", { exact: true }).selectOption("gmat");
  await expect(page.getByLabel("GMAT central body", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Eligible metadata groups", { exact: true })).toBeVisible();
});

test("preview validation preserves invalid text and intentionally blank path rows", async ({ page }) => {
  const mock = await openOperator(page);
  await page.getByRole("button", { name: "组件", exact: true }).click();
  const webPort = page.getByLabel("Web port", { exact: true });
  await webPort.fill("abc");
  await expect.poll(() => mock.previewCalls).toBe(1);
  await page.waitForTimeout(500);
  await expect(webPort).toHaveValue("abc");
  await expect(page.getByText("Port must be an integer", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "启动 Dashboard", exact: true })).toBeDisabled();

  await page.getByRole("button", { name: "星历", exact: true }).click();
  const bspField = page.locator(".op-field").filter({ hasText: "BSP / SPK files" });
  const rowsBefore = await bspField.locator(".op-path-item").count();
  await bspField.getByRole("button", { name: "手工添加", exact: true }).click();
  await expect(bspField.locator(".op-path-item")).toHaveCount(rowsBefore + 1);
  await page.waitForTimeout(700);
  await expect(bspField.locator(".op-path-item")).toHaveCount(rowsBefore + 1);
});

test("changing the GMAT root keeps executable paths coherent", async ({ page }) => {
  await openOperator(page);
  await page.getByRole("button", { name: "GMAT", exact: true }).click();
  await page.getByLabel("GMAT root", { exact: true }).fill("D:\\GMAT\\R2027a");
  await expect(page.getByLabel("GMAT.exe", { exact: true })).toHaveValue("D:\\GMAT\\R2027a\\bin\\GMAT.exe");
  await expect(page.getByLabel("GmatConsole.exe", { exact: true })).toHaveValue("D:\\GMAT\\R2027a\\bin\\GmatConsole.exe");
});

test("action conflicts retain actionable backend details", async ({ page }) => {
  const mock = await openOperator(page);
  await page.getByRole("button", { name: "组件", exact: true }).click();
  mock.rejectNextAction({ code: "port_in_use", message: "127.0.0.1:7777 is already in use", path: "streamer.port", suggestedPort: 7778 });
  await page.getByRole("button", { name: "启动 Streamer", exact: true }).click();
  await expect(page.locator(".op-header__message--error")).toContainText("7778");
  await expect(page.locator(".op-header__message--error")).toContainText("streamer.port");
});

test("snapshot recovery syncs clean state without erasing a dirty draft", async ({ page }) => {
  const mock = await openOperator(page);
  const timeScale = page.getByLabel("Time scale", { exact: true });

  mock.updateServerTimeScale("5");
  mock.sendEvent({ type: "snapshot", seq: 13, payload: { processes: {} } });
  await expect.poll(() => mock.bootstrapCalls).toBe(2);
  await expect(timeScale).toHaveValue("5");

  await timeScale.fill("4");
  await expect.poll(() => mock.previewCalls).toBe(1);
  mock.updateServerTimeScale("6");
  mock.sendEvent({ type: "snapshot", seq: 14, payload: { processes: {} } });
  await expect.poll(() => mock.bootstrapCalls).toBe(3);
  await expect(timeScale).toHaveValue("4");
  await expect(page.locator(".op-header__message--error")).toContainText("草稿已保留");
});

test("responsive DPR matrix never creates page-level horizontal overflow", async ({ browser }: { browser: Browser }) => {
  test.setTimeout(90_000);
  const cases = [
    { width: 1920, height: 1080, dpr: 1 }, { width: 1366, height: 768, dpr: 1.25 },
    { width: 980, height: 720, dpr: 1.75 }, { width: 620, height: 420, dpr: 1.75 },
    { width: 1024, height: 768, dpr: 2 }, { width: 768, height: 1024, dpr: 2 },
    { width: 342, height: 192, dpr: 4 },
  ];
  for (const item of cases) {
    const context = await browser.newContext({ viewport: { width: item.width, height: item.height }, deviceScaleFactor: item.dpr, reducedMotion: "reduce" });
    const page = await context.newPage();
    await openOperator(page);
    const metrics = await page.evaluate(() => ({
      dpr: window.devicePixelRatio,
      documentWidth: document.documentElement.scrollWidth,
      viewportWidth: document.documentElement.clientWidth,
      shellWidth: document.querySelector<HTMLElement>(".op-shell")?.getBoundingClientRect().width || 0,
      mainHeight: document.querySelector<HTMLElement>(".op-main")?.getBoundingClientRect().height || 0,
    }));
    expect(metrics.dpr).toBe(item.dpr);
    expect(metrics.documentWidth).toBe(metrics.viewportWidth);
    expect(metrics.shellWidth).toBeLessThanOrEqual(metrics.viewportWidth);
    expect(metrics.mainHeight).toBeGreaterThan(20);
    await context.close();
  }
});
