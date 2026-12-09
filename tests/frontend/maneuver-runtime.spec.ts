import { spawn } from "node:child_process";
import { mkdir } from "node:fs/promises";
import { createInterface } from "node:readline";
import { resolve } from "node:path";
import { expect, test, type Page } from "../../src/frontend/test-support/playwright";

const root = resolve(__dirname, "../..");
type Packet = Record<string, any>;

async function snapshot(page: Page): Promise<Packet> {
  return page.evaluate(async () => {
    const path = "/static/src/stores/maneuverInteraction.ts";
    return (await import(path)).useManeuverInteractionStore().port.snapshot();
  });
}

for (const backend of ["rebound", "rails"]) {
  test(`Earth reference supports real Dashboard canvas editing and confirmation (${backend})`, async ({ page, baseURL }, testInfo) => {
    test.setTimeout(100_000);
    const output = testInfo.outputPath("runtime");
    await mkdir(output, { recursive: true });
    const helper = spawn("python", ["-u", "tests/integration/maneuver_browser_runtime.py", baseURL!, output, backend], {
      cwd: root,
      env: { ...process.env, PYTHONPATH: `${root}/src` },
      stdio: ["pipe", "pipe", "pipe"],
    });
    let stderr = "";
    helper.stderr.on("data", data => { stderr = (stderr + data).slice(-8000); });
    const closed = new Promise<void>(resolve => helper.once("close", () => resolve()));
    const lines = createInterface({ input: helper.stdout });
    const ready = new Promise<string>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`Runtime fixture did not start: ${stderr}`)), 25_000);
      helper.once("error", cause => { clearTimeout(timer); reject(cause); });
      helper.once("exit", code => { clearTimeout(timer); reject(new Error(`Runtime fixture exited ${code}: ${stderr}`)); });
      lines.on("line", line => {
        if (line.startsWith('{"url":')) { clearTimeout(timer); resolve(JSON.parse(line).url); }
      });
    });
    try {
      const url = await ready;
      const commands: Packet[] = [], results: Packet[] = [];
      const requestTimes = new Map<string, number>();
      const responseTimes = new Map<string, number>();
      page.on("websocket", socket => {
        if (!socket.url().endsWith("/ws")) return;
        socket.on("framesent", frame => {
          const packet = JSON.parse(String(frame.payload)); commands.push(packet);
          if (packet.request_id) requestTimes.set(packet.request_id, performance.now());
        });
        socket.on("framereceived", frame => {
          if (typeof frame.payload === "string") {
            const packet = JSON.parse(frame.payload); results.push(packet);
            if (packet.preview && !responseTimes.has(packet.request_id)) responseTimes.set(packet.request_id, performance.now());
          }
        });
      });
      await page.setViewportSize({ width: 1600, height: 1100 });
      await page.goto(`${url}/static/`);
      await expect(page.locator("tr.body-row")).toHaveCount(2);
      await page.getByRole("button", { name: "机动编辑", exact: true }).click();
      const card = page.getByTestId("maneuver-node-card");
      await card.getByLabel("节点目标飞船", { exact: true }).selectOption("probe_1");
      await card.getByLabel("节点参考天体", { exact: true }).selectOption("earth");
      await expect.poll(async () => (await snapshot(page)).referenceFresh, { timeout: 15_000 }).toBe(true);
      expect((await snapshot(page)).plan.segments).toHaveLength(0);
      expect(results.some(p => p.command === "maneuver.reference" && p.ok && p.reference?.reference_body_id === "earth")).toBe(true);
      expect(results.filter(p => p.command === "maneuver.reference").every(p => !p.preview_token)).toBe(true);

      const point = await page.getByTestId("maneuver-reference-track").evaluate(e => {
        const path = e as SVGPathElement, p = path.getPointAtLength(path.getTotalLength() * .6);
        const rect = path.ownerSVGElement!.getBoundingClientRect();
        return { x: rect.x + p.x, y: rect.y + p.y };
      });
      await page.mouse.click(point.x, point.y);
      await expect(page.locator(".maneuver-handle")).toHaveCount(6);
      const id = (await snapshot(page)).selectedSegmentId;
      const center = await page.locator(".maneuver-node circle").boundingBox();
      const handle = await page.locator('.maneuver-handle[data-axis="T"][data-sign="1"] rect').boundingBox();
      const x = handle!.x + handle!.width / 2, y = handle!.y + handle!.height / 2;
      const dx = x - (center!.x + center!.width / 2), dy = y - (center!.y + center!.height / 2), length = Math.hypot(dx, dy);
      await page.mouse.move(x, y);
      await page.mouse.down();
      await expect.poll(async () => Boolean((await snapshot(page)).gestureOwner)).toBe(true);
      const visiblePaths = new Set<string>();
      let localPreviewFrames = 0;
      const firstInteractive = commands.length;
      const dragStarted = performance.now();
      // Keep input active longer than the former 250 ms debounce. A successful
      // prediction after mouseup alone does not establish interactive feedback.
      for (let step = 1; step <= 60; step++) {
        const distance = 20 * step / 60;
        await page.mouse.move(x + dx / length * distance, y + dy / length * distance);
        await page.waitForTimeout(84);
        // Sampling must not wait for the first prediction: input must keep
        // arriving while the worker is preparing its initial result.
        const frame = await page.evaluate(async () => {
          const modulePath = "/static/src/stores/maneuverInteraction.ts";
          const { state } = (await import(modulePath)).useManeuverInteractionStore();
          return {
            gestureOwner: state.gestureOwner, canConfirm: state.canConfirm, purpose: state.displayPreview?.purpose,
            path: document.querySelector('[data-testid="maneuver-candidate-track"]')?.getAttribute("d"),
            title: document.querySelector('[data-testid="maneuver-node-card"] .node-card-title')?.textContent,
            coverage: document.querySelector('[data-testid="maneuver-prediction-coverage"]')?.textContent,
          };
        });
        expect(frame.gestureOwner).toBeTruthy();
        expect(frame.canConfirm).toBe(false);
        if (frame.path && frame.purpose === "interactive") visiblePaths.add(frame.path);
        if (frame.title?.includes("局部预览") && frame.coverage?.includes("已预测至 t=")) localPreviewFrames++;
      }
      expect(performance.now() - dragStarted).toBeGreaterThanOrEqual(5000);
      expect(visiblePaths.size, "candidate path must change repeatedly before releasing the handle").toBeGreaterThanOrEqual(3);
      expect(localPreviewFrames, "local coverage must be visible while edits continue").toBeGreaterThanOrEqual(3);
      const interactiveCommands = commands.slice(firstInteractive).filter(p => p.command === "maneuver.preview" && p.purpose === "interactive");
      expect(interactiveCommands.length).toBeGreaterThanOrEqual(3);
      expect(results.filter(p => p.purpose === "interactive").every(p => !p.preview_token)).toBe(true);
      await expect(card.getByTestId("maneuver-prediction-coverage")).toContainText("已预测至 t=");
      // After the last edit, the intentional 250 ms idle preview may already
      // have finished. It still cannot confirm until the gesture is released.
      expect((await snapshot(page)).canConfirm).toBe(false);
      await page.screenshot({ path: testInfo.outputPath("real-maneuver-during-drag.png") });
      const releaseTime = performance.now();
      await page.mouse.up();
      await expect.poll(async () => (await snapshot(page)).canConfirm, { timeout: 15_000 }).toBe(true);
      const completeAfterReleaseMs = performance.now() - releaseTime;
      const state = await snapshot(page);
      expect(state.selectedSegmentId).toBe(id);
      expect(state.plan.segments[0].delta_v_m_s).toBeCloseTo(20, 3);
      expect(state.plan.segments[0].direction.reference_body_id).toBe("earth");
      expect(state.preview.crafts[0].fuel_mass_kg).toBeLessThan(100);
      expect(state.reference.before_segment_id).toBe(id);
      expect(state.preview.nodes[0].reference_states.earth).toBeDefined();
      expect(commands.some(p => p.command === "maneuver.preview" && p.plan.segments[0].id === id && p.plan.segments[0].delta_v_m_s > 19.99)).toBe(true);
      // Exercise a mixed visual plan against both real backends, including the
      // finite burn's analytical fuel cost and prefix after the earlier impulse.
      await card.getByLabel("放置节点类型", { exact: true }).selectOption("burn");
      await card.getByRole("button", { name: "追加燃烧段", exact: true }).click();
      const duration = card.getByLabel("燃烧持续时间 s", { exact: true });
      await duration.fill("30"); await duration.press("Enter");
      const thrust = card.getByLabel("燃烧峰值推力 N", { exact: true });
      await thrust.fill("40"); await thrust.press("Enter");
      await expect.poll(async () => (await snapshot(page)).canConfirm, { timeout: 15_000 }).toBe(true);
      await expect.poll(async () => (await snapshot(page)).referenceFresh, { timeout: 15_000 }).toBe(true);
      const mixed = await snapshot(page);
      expect(mixed.plan.segments.map((s: Packet) => s.kind)).toEqual(["impulse", "burn"]);
      expect(mixed.plan.segments[0].id).toBe(id);
      expect(mixed.reference.before_segment_id).toBe(mixed.plan.segments[1].id);
      expect(state.preview.crafts[0].fuel_mass_kg - mixed.preview.crafts[0].fuel_mass_kg).toBeCloseTo(40 * 30 / (300 * 9.80665), 6);
      await expect(page.getByTestId("maneuver-burn-end")).toBeVisible();
      await expect(page.locator(".maneuver-node")).toHaveCount(2);
      // Re-enter the cutoff gesture after each real preview. Fractional times
      // from picking the orbit must remain valid through every pointer update.
      let previousDuration = mixed.plan.segments[1].duration_s;
      for (const fraction of [.65, .68, .64]) {
        const endpoint = await page.getByTestId("maneuver-burn-end").locator("rect").boundingBox();
        const target = await page.getByTestId("maneuver-candidate-track").evaluate((element, fraction) => {
          const path = element as SVGPathElement, p = path.getPointAtLength(path.getTotalLength() * fraction);
          const rect = path.ownerSVGElement!.getBoundingClientRect();
          return { x: rect.x + p.x, y: rect.y + p.y };
        }, fraction);
        await page.mouse.move(endpoint!.x + endpoint!.width / 2, endpoint!.y + endpoint!.height / 2);
        await page.mouse.down();
        await expect.poll(async () => Boolean((await snapshot(page)).gestureOwner)).toBe(true);
        await page.mouse.move(target.x, target.y, { steps: 8 });
        await page.mouse.up();
        await expect.poll(async () => (await snapshot(page)).canConfirm, { timeout: 15_000 }).toBe(true);
        const resized = await snapshot(page), burn = resized.plan.segments[1];
        expect(resized.error).toBe("");
        expect(burn.id).toBe(mixed.plan.segments[1].id);
        expect(Math.abs(burn.duration_s - previousDuration)).toBeGreaterThan(1);
        for (const keys of [burn.thrust_curve, burn.direction.keys]) {
          expect(keys[0].t_s).toBe(0);
          expect(keys.at(-1).t_s).toBe(burn.duration_s);
        }
        expect(state.preview.crafts[0].fuel_mass_kg - resized.preview.crafts[0].fuel_mass_kg)
          .toBeCloseTo(40 * burn.duration_s / (300 * 9.80665), 6);
        previousDuration = burn.duration_s;
      }
      await card.getByRole("button", { name: "确认执行", exact: true }).click();
      await expect.poll(() => results.some(p => p.command === "maneuver.commit" && p.ok && !p.queued)).toBe(true);
      expect(commands.filter(p => p.command === "maneuver.commit")).toHaveLength(1);
      expect(results.filter(p => p.type === "maneuver_result" && p.ok === false && p.code !== "preview_superseded")).toEqual([]);
      const renderMeasurements = await page.evaluate(() => Object.fromEntries([
        "cde2.maneuver.input-to-render", "cde2.maneuver.prediction-input-to-render",
      ].map(name => [name, performance.getEntriesByName(name).map(entry => entry.duration)])));
      await testInfo.attach("interactive-performance.json", { contentType: "application/json", body: JSON.stringify({
        backend, dragMs: releaseTime - dragStarted, visiblePathVersions: visiblePaths.size, localPreviewFrames,
        interactiveRequests: interactiveCommands.length, completeAfterReleaseMs,
        renderMeasurements,
        interactiveRequestToFirstResultMs: interactiveCommands.filter(p => responseTimes.has(p.request_id))
          .map(p => responseTimes.get(p.request_id)! - requestTimes.get(p.request_id)!),
        predictions: results.filter(p => p.command === "maneuver.preview" && p.ok && !p.queued).map(p => ({
          purpose: p.purpose, editRevision: p.edit_revision, progress: Boolean(p.progress),
          coverageEndS: p.preview?.coverage_end_s, timingsMs: p.timings_ms ?? p.preview?.timings_ms,
        })),
      }, null, 2) });
      await page.screenshot({ path: testInfo.outputPath("real-maneuver-confirmed.png") });
    } finally {
      helper.stdin.end();
      const timeout = setTimeout(() => helper.kill("SIGTERM"), 10_000);
      await closed;
      clearTimeout(timeout);
      lines.close();
    }
  });
}
