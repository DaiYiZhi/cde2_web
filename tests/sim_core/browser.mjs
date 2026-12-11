import assert from "node:assert/strict";
import { createRequire } from "node:module";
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
  let binary = 0, catalogs = 0, lastTick = 0;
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
} finally {
  await browser.close();
}
