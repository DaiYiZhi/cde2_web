import { defineConfig } from "@playwright/test";
import { fileURLToPath } from "node:url";

const frontendDir = fileURLToPath(new URL("./", import.meta.url));
const frontendTestDir = fileURLToPath(new URL("../../tests/frontend/", import.meta.url));
const reportDir = fileURLToPath(new URL("../../temp/test-output/playwright-report/", import.meta.url));
const artifactDir = fileURLToPath(new URL("../../temp/test-output/playwright-artifacts/", import.meta.url));
const testPort = Number(process.env.CDE2_PLAYWRIGHT_PORT || 15173);
if (!Number.isInteger(testPort) || testPort < 1 || testPort > 65535) {
  throw new Error("CDE2_PLAYWRIGHT_PORT must be an integer in the range 1..65535");
}
const testBaseUrl = `http://127.0.0.1:${testPort}`;
const testReadyUrl = `${testBaseUrl}/static/`;

// The minimal WSL image deliberately keeps Chromium's Linux shared
// libraries in the named Conda environment. Make them visible only to this
// test process and its browser children without mutating the system linker.
if (process.platform === "linux" && process.env.CONDA_PREFIX) {
  const condaLibraryPath = `${process.env.CONDA_PREFIX}/lib`;
  const inherited = process.env.LD_LIBRARY_PATH;
  process.env.LD_LIBRARY_PATH = inherited ? `${condaLibraryPath}:${inherited}` : condaLibraryPath;
  process.env.FONTCONFIG_PATH ||= `${process.env.CONDA_PREFIX}/etc/fonts`;
}

export default defineConfig({
  testDir: frontendTestDir,
  timeout: 30_000,
  expect: { timeout: 5_000 },
  fullyParallel: false,
  forbidOnly: true,
  retries: 0,
  reporter: [["html", { outputFolder: reportDir, open: "never" }], ["list"]],
  outputDir: artifactDir,
  use: {
    baseURL: testBaseUrl,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  webServer: {
    command: `npm run dev -- --port ${testPort} --strictPort`,
    cwd: frontendDir,
    // Vite is configured with base=/static/, so its root intentionally returns
    // 404. Probe the served application route instead of waiting on `/`.
    url: testReadyUrl,
    reuseExistingServer: false,
    stdout: "pipe",
    stderr: "pipe",
  },
});
