import { defineConfig, devices } from "@playwright/test";

const root = new URL("../", import.meta.url).pathname;
const baseURL = "http://127.0.0.1:5174";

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
      command: `uv run --project "${root}/backend" --directory "${root}/backend" uvicorn tests.ui_test_app:app --app-dir . --host 127.0.0.1 --port 8001`,
      cwd: `${root}/backend`,
      url: "http://127.0.0.1:8001/api/v1/test/environment",
      reuseExistingServer: false,
      timeout: 30_000,
      stdout: "pipe",
      stderr: "pipe",
    },
    {
      command: "VITE_API_BASE_URL=http://127.0.0.1:8001 npm run dev -- --host 127.0.0.1 --port 5174 --strictPort",
      cwd: new URL("./", import.meta.url).pathname,
      url: baseURL,
      reuseExistingServer: false,
      timeout: 30_000,
      stdout: "pipe",
      stderr: "pipe",
    },
  ],
});
