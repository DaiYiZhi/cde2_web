import { defineConfig } from "@playwright/test";
import { fileURLToPath } from "node:url";

const rootDir = fileURLToPath(new URL(".", import.meta.url));
const testPort = Number(process.env.CDE2_PLAYWRIGHT_PORT || 14173);
if (!Number.isInteger(testPort) || testPort < 1 || testPort > 65535) {
  throw new Error("CDE2_PLAYWRIGHT_PORT must be an integer in the range 1..65535");
}
const testBaseUrl = `http://127.0.0.1:${testPort}`;

export default defineConfig({
  testDir: "./frontend/tests",
  timeout: 30_000,
  expect: { timeout: 5_000 },
  fullyParallel: false,
  forbidOnly: true,
  retries: 0,
  reporter: [["html", { outputFolder: "temp/test-output/playwright-report", open: "never" }], ["list"]],
  outputDir: "temp/test-output/playwright-artifacts",
  use: {
    baseURL: testBaseUrl,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  webServer: {
    command: `npm run dev -- --port ${testPort} --strictPort`,
    cwd: rootDir,
    url: testBaseUrl,
    reuseExistingServer: false,
    stdout: "pipe",
    stderr: "pipe",
  },
});
