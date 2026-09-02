import { expect, test, type Browser, type Page } from "../../src/frontend/test-support/playwright";
import {
  cloneConfig,
  EMPTY_CONFIG,
  normalizeConfig,
  type GmatBridgeStatus,
  type OperatorCapabilities,
  type OperatorConfig,
  type OperatorPlatform,
  type OperatorServices,
} from "../../src/frontend/src/operator/types";

test("normalizes the bridge-only schema-v2 DTO without dropping fields", () => {
  const normalized = normalizeConfig(backendConfig());
  expect(normalized.runtimeProfile).toBe("wsl");
  expect(normalized.jolt.binary).toBe("/workspace/bin/JoltConsumer");
  expect(normalized.gmat).toEqual({
    mode: "bridge",
    bridgeUrl: "http://127.0.0.1:8791",
    tokenFile: "/home/codexdev/.config/cde2/gmat-bridge.token",
    healthTimeoutS: "2",
    futureTimeoutS: "120",
    finiteBurnTimeoutS: "180",
    futureFallback: "native",
    expectedVersion: "R2026a",
  });
});

test("portable defaults follow the installation, examples, data, and resource layout", () => {
  expect(EMPTY_CONFIG.dashboard.replayPath).toBe("examples/replays/dashboard_sample.jsonl");
  expect(EMPTY_CONFIG.streamer).toMatchObject({
    inputPath: "examples/inputs/many_body_100.bin",
    railsPath: "data/rails/solar_system_de440.trk",
    outputPath: "temp/ephemeris/outputs/rebound_jolt.jsonl",
  });
  expect(EMPTY_CONFIG.jolt).toMatchObject({
    binary: "bin/JoltConsumer",
    railsPath: "data/rails/solar_system_de440.trk",
  });
  expect(EMPTY_CONFIG.ephemeris).toMatchObject({
    tlsPath: "third_party/ephemeris/kernels/naif0012.tls",
    bodyConfigPath: "resources/ephemeris/body_constants.json",
    snapshotJsonPath: "temp/ephemeris/outputs/solar_system_de440.json",
    reboundOutputPath: "temp/ephemeris/outputs/solar_system_de440.bin",
    railsOutputPath: "temp/ephemeris/rails/solar_system_de440.trk",
  });
});

interface MockOperator {
  actions: Array<Record<string, unknown>>;
  authFrames: Array<Record<string, unknown>>;
  bootstrapCalls: number;
  filePickCalls: number;
  previewCalls: number;
  saveCalls: number;
  serviceCalls: number;
  sendEvent: (event: Record<string, unknown>) => void;
  setGmatBridge: (status: GmatBridgeStatus) => void;
  stageSaveEnvironment: (status: GmatBridgeStatus, validateAvailable: boolean) => void;
  updateServerTimeScale: (value: string) => void;
  rejectNextAction: (payload: Record<string, unknown>) => void;
}

const platform: OperatorPlatform = {
  os: "linux",
  environment: "wsl",
  pathStyle: "posix",
  executableSuffix: "",
};

const capabilities: OperatorCapabilities = {
  filePicker: { available: false, reason: "WSL Operator 不提供 Tk 文件选择器，请输入 POSIX 路径。" },
  openExternal: { available: false, reason: "网页由当前 Windows 浏览器打开。" },
  actions: {
    "gmat.download": { available: false, reason: "GMAT bridge v1 不管理 Windows 安装。" },
    "gmat.startGui": { available: false, reason: "GMAT bridge v1 不启动 GUI。" },
    "gmat.startConsole": { available: false, reason: "GMAT bridge v1 不暴露交互式任务。" },
    "gmat.startBatch": { available: false, reason: "GMAT bridge v1 不暴露脚本批处理。" },
    "gmat.stop": { available: false, reason: "GMAT bridge v1 任务由 worker 管理。" },
    "gmat.openFolder": { available: false, reason: "WSL Operator 不打开 Windows 目录。" },
    "gmat.openBatchOutput": { available: false, reason: "请从 Windows 侧查看 bridge 输出。" },
  },
};

function commands() {
  return [
    { kind: "workflow.dashboard", argv: ["python", "-m", "cde2.dashboard"], cwd: "/workspace", display: "python -m cde2.dashboard --listen 127.0.0.1:7777" },
    { kind: "workflow.streamer", argv: ["python", "-m", "cde2.streams.rebound"], cwd: "/workspace", display: "python -m cde2.streams.rebound --mode tcp --port 7777" },
    { kind: "workflow.demo.jolt", argv: ["/workspace/bin/JoltConsumer"], cwd: "/workspace", display: "/workspace/bin/JoltConsumer --port 7780" },
    { kind: "workflow.demo.joltStreamer", argv: ["python", "-m", "cde2.streams.binary"], cwd: "/workspace", display: "python -m cde2.streams.binary --mode tcp --port 7780 --control-port 7779" },
    { kind: "workflow.demo.dashboard", argv: ["python", "-m", "cde2.dashboard"], cwd: "/workspace", display: "python -m cde2.dashboard --listen 127.0.0.1:7777 --port 8788" },
    { kind: "workflow.demo.streamer", argv: ["python", "-m", "cde2.streams.rebound"], cwd: "/workspace", display: "python -m cde2.streams.rebound --mode tcp --port 7777 --control-port 7778" },
    { kind: "dashboard", argv: ["python", "-m", "cde2.dashboard"], cwd: "/workspace", display: "python -m cde2.dashboard --listen 127.0.0.1:7777" },
    { kind: "streamer", argv: ["python", "-m", "cde2.streams.rebound"], cwd: "/workspace", display: "python -m cde2.streams.rebound --mode tcp --port 7777" },
    { kind: "jolt", argv: ["/workspace/bin/JoltConsumer"], cwd: "/workspace", display: "/workspace/bin/JoltConsumer --rails data/rails/solar_system_de440.trk" },
    { kind: "ephemeris", argv: ["python", "tools/ephemeris/create_solar_system_from_spice.py"], cwd: "/workspace", display: "python tools/ephemeris/create_solar_system_from_spice.py" },
  ];
}

function backendConfig(): OperatorConfig {
  const config = cloneConfig(EMPTY_CONFIG);
  // The Python API is allowed to serialize numeric editor values as numbers.
  (config.runtime as unknown as Record<string, unknown>).timeScale = 2;
  (config.runtime as unknown as Record<string, unknown>).outputFps = 24;
  (config.dashboard as unknown as Record<string, unknown>).webPort = 9099;
  config.dashboard.replayPath = "/workspace/fixtures/original.jsonl";
  config.jolt.binary = "/workspace/bin/JoltConsumer";
  config.gmat.bridgeUrl = "http://127.0.0.1:8791";
  config.gmat.tokenFile = "/home/codexdev/.config/cde2/gmat-bridge.token";
  (config.gmat as unknown as Record<string, unknown>).healthTimeoutS = 2;
  (config.gmat as unknown as Record<string, unknown>).futureTimeoutS = 120;
  (config.gmat as unknown as Record<string, unknown>).finiteBurnTimeoutS = 180;
  return config;
}

async function installOperatorMock(page: Page): Promise<MockOperator> {
  const state: MockOperator = {
    actions: [], authFrames: [], bootstrapCalls: 0, filePickCalls: 0, previewCalls: 0, saveCalls: 0, serviceCalls: 0,
    sendEvent: () => undefined,
    setGmatBridge: () => undefined,
    stageSaveEnvironment: () => undefined,
    updateServerTimeScale: () => undefined,
    rejectNextAction: () => undefined,
  };
  let revision = 7;
  let eventSeq = 11;
  let config = backendConfig();
  let currentCapabilities = JSON.parse(JSON.stringify(capabilities)) as OperatorCapabilities;
  let services: OperatorServices = {
    gmatBridge: {
      state: "online",
      ready: true,
      endpoint: "http://127.0.0.1:8791",
      bridgeVersion: "0.1.0",
      runtimeVersion: "R2026a",
      message: "Windows GMAT runtime ready",
      checkedAt: "2026-07-14T04:00:00.000Z",
      sourceCommit: "1234567890abcdef1234567890abcdef12345678",
      localSourceCommit: "1234567890abcdef1234567890abcdef12345678",
      capabilities: ["health", "version", "future_prediction", "finite_burn"],
      queueDepth: 0,
      generation: 3,
    },
  };
  let pendingSaveEnvironment: { services: OperatorServices; capabilities: OperatorCapabilities } | null = null;
  let nextActionError: Record<string, unknown> | null = null;
  state.rejectNextAction = (payload) => { nextActionError = payload; };
  state.setGmatBridge = (status) => {
    eventSeq += 1;
    services = {
      gmatBridge: {
        ...services.gmatBridge,
        ...status,
        checkedAt: status.checkedAt || new Date(Date.UTC(2026, 6, 14, 4, 0, eventSeq)).toISOString(),
      },
    };
    state.sendEvent({ type: "service", seq: eventSeq, payload: { key: "gmatBridge", status: services.gmatBridge } });
  };
  state.stageSaveEnvironment = (status, validateAvailable) => {
    pendingSaveEnvironment = {
      services: { gmatBridge: { ...services.gmatBridge, ...status } },
      capabilities: {
        ...currentCapabilities,
        actions: {
          ...currentCapabilities.actions,
          "gmat.validate": {
            available: validateAvailable,
            ...(validateAvailable ? {} : { reason: "GMAT bridge is disabled after save." }),
          },
        },
      },
    };
  };
  const processes = {
    dashboard: { key: "dashboard", state: "running", runId: "dash-run-1", pid: 4100, activeConfigRevision: 7 },
    streamer: { key: "streamer", state: "stopped" },
    jolt: { key: "jolt", state: "stopped" },
    jolt_streamer: { key: "jolt_streamer", state: "stopped" },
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

  await page.context().route(/\/dashboard-target$/, async (route) => {
    await route.fulfill({ contentType: "text/html", body: "<!doctype html><title>CDE2 Dashboard target</title><h1>Dashboard target</h1>" });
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
      await route.fulfill({ json: { schemaVersion: 2, revision, config, previews: previews(), processes, eventSeq, dashboardUrl: "/dashboard-target", authHeader: "X-CDE2-Operator-Token", platform, capabilities: currentCapabilities, services } });
      return;
    }
    if (path.endsWith("/services/gmat-bridge")) {
      state.serviceCalls += 1;
      await route.fulfill({ json: { capabilities: currentCapabilities, services } });
      return;
    }
    if (path.endsWith("/preview")) {
      state.previewCalls += 1;
      const body = request.postDataJSON() as { config: OperatorConfig };
      const issues = body.config.dashboard.listenPort === ""
        ? [{ path: "dashboard.listenPort", code: "required", message: "Port is required" }]
        : body.config.dashboard.webPort === "abc"
          ? [{ path: "dashboard.webPort", code: "integer", message: "Port must be an integer" }]
          : body.config.gmat.bridgeUrl === ""
            ? [{ path: "gmat.bridgeUrl", code: "required", message: "Bridge URL is required" }]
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
      if (pendingSaveEnvironment) {
        services = pendingSaveEnvironment.services;
        currentCapabilities = pendingSaveEnvironment.capabilities;
        pendingSaveEnvironment = null;
      }
      await route.fulfill({ json: { schemaVersion: 2, revision, config, previews: previews(), processes, eventSeq: 12, platform, capabilities: currentCapabilities, services } });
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
      await route.fulfill({ json: { ok: true, action: body.action, processes, dashboardUrl: "/dashboard-target", message: "accepted", services } });
      return;
    }
    if (path.endsWith("/files/pick")) {
      state.filePickCalls += 1;
      await route.fulfill({ status: 501, json: { code: "file_picker_unavailable", message: "WSL Operator does not provide a native picker" } });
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

test("hydrates WSL values, previews once per edit, accepts manual paths, and preserves stop runId", async ({ page }, testInfo) => {
  const mock = await openOperator(page);
  await expect(page.getByTestId("operator-platform")).toContainText("LINUX · WSL · POSIX");
  await expect(page.getByLabel("Time scale", { exact: true })).toHaveValue("2");
  await expect(page.locator(".op-process").filter({ hasText: "Dashboard" })).toContainText("PID 4100");
  await page.waitForTimeout(700);
  expect(mock.previewCalls).toBe(0);

  await page.getByLabel("Time scale", { exact: true }).fill("4");
  await expect(page.locator(".op-notice--warning")).toBeVisible();
  await expect.poll(() => mock.previewCalls).toBe(1);
  await expect(page.getByTestId("operator-preview")).toContainText("python -m cde2.dashboard");
  await page.waitForTimeout(800);
  expect(mock.previewCalls).toBe(1);
  await page.screenshot({ path: testInfo.outputPath("operator-run.png"), fullPage: false });

  await page.getByRole("button", { name: "组件", exact: true }).click();
  await expect(page.getByTestId("operator-components-page")).toBeVisible();
  await expect(page.getByLabel("Web port", { exact: true })).toHaveValue("9099");
  await page.getByRole("button", { name: "回放 JSONL", exact: true }).click();
  const replay = page.getByLabel("Replay JSONL", { exact: true });
  await expect(page.getByRole("button", { name: "浏览", exact: true })).toHaveCount(0);
  await expect(page.getByText(/WSL Operator 不提供 Tk 文件选择器/).first()).toBeVisible();
  await replay.fill("/workspace/fixtures/picked.jsonl");
  await expect(replay).toHaveValue("/workspace/fixtures/picked.jsonl");
  expect(mock.filePickCalls).toBe(0);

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

test("complete demo action explains the independent Jolt binary chain", async ({ page }) => {
  const mock = await openOperator(page);
  const boundary = page.getByTestId("operator-demo-boundary");
  await expect(boundary).toContainText("两条独立数据链");
  await expect(boundary).toContainText("Jolt 日志");
  await expect(boundary).toContainText("尚未回流 Dashboard");
  await page.getByRole("button", { name: "启动完整演示", exact: true }).click();
  await expect.poll(() => mock.actions.some((action) => action.action === "workflow.startDemo")).toBe(true);
});

test("stop-workload and close controls expose different ownership scopes", async ({ page }) => {
  const mock = await openOperator(page);
  const stopWorkload = page.getByRole("button", { name: "停止运行组件", exact: true });
  await expect(stopWorkload).toHaveAttribute("title", /保留 Operator 和外部 Windows GMAT bridge/);
  await expect(page.getByRole("button", { name: "关闭", exact: true })).toHaveAttribute("title", /关闭本地 Operator/);

  await stopWorkload.click();
  await expect.poll(() => mock.actions.some((action) => action.action === "system.stopAll")).toBe(true);
  expect(mock.actions.some((action) => action.action === "system.shutdown")).toBe(false);
});

test("component fields follow source, output, and future backend modes", async ({ page }) => {
  const mock = await openOperator(page);
  await page.getByRole("button", { name: "组件", exact: true }).click();
  const source = page.getByLabel("Source", { exact: true });
  await source.selectOption("rails");
  await expect(page.getByLabel("标准 Rail 输入（data/rails）", { exact: true })).toHaveValue("data/rails/solar_system_de440.trk");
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
  await expect(page.getByTestId("gmat-future-fallback")).toHaveCount(0);
  mock.setGmatBridge({ state: "offline", ready: false, code: "gmat_bridge_offline", message: "Windows GMAT bridge is not reachable" });
  await expect(page.getByTestId("gmat-future-fallback")).toContainText("Windows GMAT bridge is not reachable");
});

test("rail lifecycle copy distinguishes generated candidates from the canonical input", async ({ page }) => {
  await openOperator(page);
  await page.getByRole("button", { name: "星历", exact: true }).click();
  const rootBoundary = page.getByTestId("ephemeris-root-boundary");
  await expect(rootBoundary).toContainText("third_party/ephemeris/... → EphemerisRoot");
  await expect(rootBoundary).toContainText("temp/ephemeris/... → TempRoot");
  await expect(rootBoundary).toContainText("data/rails/... → DataRoot");
  await expect(rootBoundary).toContainText("build 不会把 raw kernel 复制到 DataRoot");
  await expect(page.getByRole("button", { name: "将 keys 设为转换输入", exact: true })).toBeVisible();
  const bspField = page.locator(".op-field").filter({ hasText: "BSP / SPK files" });
  await expect(bspField).toContainText("推荐使用 third_party/...、temp/...、data/... 等逻辑路径");
  await expect(bspField).toContainText("也接受绝对 WSL POSIX 路径");
  await expect(page.getByText("临时生成输出（temp/ephemeris）", { exact: true })).toBeVisible();
  await expect(page.getByLabel("临时 Rail 候选", { exact: true })).toHaveValue("temp/ephemeris/rails/solar_system_de440.trk");
  await expect(page.getByRole("button", { name: "将临时 REBOUND 设为当前输入", exact: true })).toHaveAttribute("title", "只更新 Streamer 输入路径，不会复制到 DataRoot");
  await expect(page.getByRole("button", { name: "提升生成 Rail 为标准输入", exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Jolt", exact: true }).click();
  await expect(page.getByRole("button", { name: "标准 Rail 直读", exact: true })).toBeVisible();
  await expect(page.getByLabel("标准 Rail 输入（data/rails）", { exact: true })).toHaveValue("data/rails/solar_system_de440.trk");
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

test("WSL capability contract hides native-only GMAT controls and uses Linux Jolt", async ({ page }) => {
  await openOperator(page);

  await page.getByRole("button", { name: "Jolt", exact: true }).click();
  const joltBinary = page.getByLabel("JoltConsumer binary", { exact: true });
  await expect(joltBinary).toHaveValue("/workspace/bin/JoltConsumer");
  expect(await joltBinary.inputValue()).not.toMatch(/\.exe$/i);
  await expect(page.getByTestId("operator-preview")).toContainText("/workspace/bin/JoltConsumer");

  await page.getByRole("button", { name: "GMAT", exact: true }).click();
  await expect(page.getByTestId("gmat-bridge-status")).toContainText("GMAT bridge 在线");
  await expect(page.getByTestId("gmat-bridge-status")).toContainText("R2026a");
  await expect(page.getByTestId("gmat-bridge-status")).toContainText("Source: 1234567890ab");
  await expect(page.getByTestId("gmat-bridge-status")).toContainText("future prediction");
  await expect(page.getByTestId("gmat-bridge-status")).toContainText("finite burn");
  await expect(page.getByLabel("GMAT mode", { exact: true })).toHaveValue("bridge");
  await expect(page.getByLabel("Bridge URL", { exact: true })).toHaveValue("http://127.0.0.1:8791");
  await expect(page.getByLabel("Bridge token file (WSL path)", { exact: true })).toHaveValue("/home/codexdev/.config/cde2/gmat-bridge.token");
  await expect(page.getByLabel("Health timeout (s)", { exact: true })).toHaveValue("2");
  await expect(page.getByLabel("Future timeout (s)", { exact: true })).toHaveValue("120");
  await expect(page.getByLabel("Finite burn timeout (s)", { exact: true })).toHaveValue("180");
  await expect(page.getByLabel("Expected GMAT version", { exact: true })).toHaveValue("R2026a");
  await expect(page.getByLabel("GMAT root", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "下载 / 安装", exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "启动 GMAT GUI", exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "打开 GMAT 目录", exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "打开 Batch 输出", exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "运行 Console", exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "运行并行 Batch", exact: true })).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText("playwright-token");
});

test("degraded bridge status is never executable even with stale ready=true", async ({ page }) => {
  const mock = await openOperator(page);
  await page.getByRole("button", { name: "组件", exact: true }).click();
  await page.getByRole("button", { name: /Future trail prediction/ }).click();
  await page.getByLabel("Future backend", { exact: true }).selectOption("gmat");

  mock.setGmatBridge({
    state: "degraded",
    ready: false,
    code: "engine_unavailable",
    message: "Windows GMAT engine is restarting",
  });
  await expect(page.getByTestId("gmat-future-fallback")).toContainText("Windows GMAT engine is restarting");

  mock.setGmatBridge({
    state: "degraded",
    ready: true,
    code: "source_revision_mismatch",
    message: "Worker source commit differs",
  });
  await expect(page.getByTestId("gmat-future-fallback")).toContainText("Worker source commit differs");

  mock.setGmatBridge({
    state: "online",
    ready: true,
    code: undefined,
    message: "Windows GMAT bridge is ready",
  });
  await expect(page.getByTestId("gmat-future-fallback")).toHaveCount(0);
});

test("GMAT health stays actionable while config is invalid and service events recover without reload", async ({ page }) => {
  const mock = await openOperator(page);
  await page.getByRole("button", { name: "GMAT", exact: true }).click();
  const detect = page.getByRole("button", { name: "重新检测 bridge", exact: true });
  await expect(detect).toBeEnabled();

  mock.setGmatBridge({ state: "offline", ready: false, code: "gmat_bridge_offline", message: "Start the Windows GMAT bridge and retry" });
  await expect(page.getByTestId("gmat-bridge-status")).toContainText("GMAT bridge 离线");
  await expect(page.getByTestId("gmat-bridge-status")).toContainText("Start the Windows GMAT bridge");
  await expect(detect).toBeEnabled();

  await page.getByLabel("Bridge URL", { exact: true }).fill("");
  await expect.poll(() => mock.previewCalls).toBe(1);
  await expect(page.getByText("Bridge URL is required", { exact: true })).toBeVisible();
  await expect(detect).toBeEnabled();
  const savesBeforeHealth = mock.saveCalls;
  await detect.click();
  await expect.poll(() => mock.actions.some((action) => action.action === "gmat.validate")).toBe(true);
  expect(mock.saveCalls).toBe(savesBeforeHealth);

  mock.setGmatBridge({ state: "online", ready: true, code: undefined, message: "Windows GMAT runtime ready" });
  await expect(page.getByTestId("gmat-bridge-status")).toContainText("GMAT bridge 在线");
  await expect(detect).toBeEnabled();
});

test("GMAT page refreshes every ten seconds and stops refreshing after unmount", async ({ page }) => {
  const mock = await openOperator(page);
  await page.clock.install();
  await page.getByRole("button", { name: "GMAT", exact: true }).click();
  await expect.poll(() => mock.serviceCalls).toBe(1);

  await page.clock.fastForward(10_000);
  await expect.poll(() => mock.serviceCalls).toBe(2);

  await page.getByRole("button", { name: "运行", exact: true }).click();
  await expect(page.getByTestId("operator-run-page")).toBeVisible();
  const callsAfterUnmount = mock.serviceCalls;
  await page.clock.fastForward(20_000);
  expect(mock.serviceCalls).toBe(callsAfterUnmount);
});

test("config save applies the refreshed GMAT service and capabilities response", async ({ page }) => {
  const mock = await openOperator(page);
  await page.getByRole("button", { name: "GMAT", exact: true }).click();
  await expect.poll(() => mock.serviceCalls).toBe(1);

  await page.getByLabel("Expected GMAT version", { exact: true }).fill("R2027a");
  await expect.poll(() => mock.previewCalls).toBe(1);
  mock.stageSaveEnvironment({
    state: "offline",
    ready: false,
    code: "disabled",
    message: "GMAT bridge disabled by the saved configuration",
    checkedAt: "2026-08-10T12:34:56Z",
    bridgeVersion: "worker-2",
    runtimeVersion: "R2027a",
    sourceCommit: "fedcba9876543210fedcba9876543210fedcba98",
    localSourceCommit: "fedcba9876543210fedcba9876543210fedcba98",
    capabilities: ["health", "version"],
    queueDepth: 4,
    generation: 8,
  }, false);

  await page.getByRole("button", { name: "保存草稿", exact: true }).click();
  await expect.poll(() => mock.saveCalls).toBe(1);
  await expect(page.getByTestId("gmat-bridge-status")).toContainText("GMAT bridge 离线");
  await expect(page.getByTestId("gmat-bridge-status")).toContainText("disabled by the saved configuration");
  await expect(page.getByTestId("gmat-bridge-status")).toContainText("worker-2");
  await expect(page.getByTestId("gmat-bridge-status")).toContainText("Queue 4 · generation 8");
  await expect(page.getByRole("button", { name: "重新检测 bridge", exact: true })).toHaveCount(0);
});

test("opens Dashboard in the current Windows browser when the WSL server cannot", async ({ page }) => {
  const mock = await openOperator(page);
  const popupPromise = page.waitForEvent("popup");
  await page.getByRole("button", { name: "打开 Dashboard", exact: true }).click();
  const popup = await popupPromise;
  await expect(popup).toHaveURL(/\/dashboard-target$/);
  await expect(popup.getByRole("heading", { name: "Dashboard target" })).toBeVisible();
  await expect.poll(() => mock.actions.some((action) => action.action === "system.openDashboard")).toBe(true);
  await popup.close();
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
