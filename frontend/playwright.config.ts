import { defineConfig, devices } from "@playwright/test";

const root = new URL("../", import.meta.url).pathname;
const rawUiPort = process.env.AGENT_STUDIO_E2E_UI_PORT ?? "5174";
if (!/^\d{1,5}$/.test(rawUiPort) || Number(rawUiPort) < 1024 || Number(rawUiPort) > 65535) {
  throw new Error("AGENT_STUDIO_E2E_UI_PORT must be an unprivileged TCP port");
}
const uiPort = Number(rawUiPort);
const baseURL = `http://127.0.0.1:${uiPort}`;

export default defineConfig({
  testDir: "./e2e",
  timeout: 180_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  use: {
    ...devices["Desktop Chrome"],
    baseURL,
    headless: true,
    trace: "retain-on-failure",
  },
  webServer: [
    {
      command: `AGENT_STUDIO_E2E_UI_PORT=${uiPort} uv run --project "${root}/backend" --directory "${root}/backend" uvicorn tests.ui_test_app:app --app-dir . --host 127.0.0.1 --port 8001`,
      cwd: `${root}/backend`,
      url: "http://127.0.0.1:8001/api/v1/test/environment",
      reuseExistingServer: false,
      timeout: 30_000,
      stdout: "pipe",
      stderr: "pipe",
    },
    {
      command: `AGENT_STUDIO_E2E_VITE_CACHE_DIR=/tmp/agent-studio-as08a-vite-cache VITE_API_BASE_URL=http://127.0.0.1:8001 npm run dev -- --host 127.0.0.1 --port ${uiPort} --strictPort --bypass-lock`,
      cwd: new URL("./", import.meta.url).pathname,
      url: baseURL,
      reuseExistingServer: false,
      timeout: 30_000,
      stdout: "pipe",
      stderr: "pipe",
    },
  ],
});
