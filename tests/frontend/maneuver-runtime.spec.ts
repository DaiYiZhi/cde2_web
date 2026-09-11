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
    test.setTimeout(75_000);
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
      page.on("websocket", socket => {
        if (!socket.url().endsWith("/ws")) return;
        socket.on("framesent", frame => commands.push(JSON.parse(String(frame.payload))));
        socket.on("framereceived", frame => {
          if (typeof frame.payload === "string") results.push(JSON.parse(frame.payload));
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
      await page.mouse.move(x + dx / length * 20, y + dy / length * 20, { steps: 4 });
      await page.mouse.up();
      await expect.poll(async () => (await snapshot(page)).canConfirm, { timeout: 15_000 }).toBe(true);
      const state = await snapshot(page);
      expect(state.selectedSegmentId).toBe(id);
      expect(state.plan.segments[0].delta_v_m_s).toBeCloseTo(20, 3);
      expect(state.plan.segments[0].direction.reference_body_id).toBe("earth");
      expect(state.preview.crafts[0].fuel_mass_kg).toBeLessThan(100);
      expect(state.reference.before_segment_id).toBe(id);
      expect(state.preview.nodes[0].reference_states.earth).toBeDefined();
      expect(commands.some(p => p.command === "maneuver.preview" && p.plan.segments[0].id === id && p.plan.segments[0].delta_v_m_s > 19.99)).toBe(true);
      await card.getByRole("button", { name: "确认执行", exact: true }).click();
      await expect.poll(() => results.some(p => p.command === "maneuver.commit" && p.ok && !p.queued)).toBe(true);
      expect(commands.filter(p => p.command === "maneuver.commit")).toHaveLength(1);
      expect(results.filter(p => p.type === "maneuver_result" && p.ok === false)).toEqual([]);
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
