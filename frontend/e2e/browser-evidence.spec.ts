import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { access, mkdir, mkdtemp, readFile } from "node:fs/promises";
import { join } from "node:path";

const root = new URL("../../", import.meta.url).pathname;
const tool = new URL("../tools/browser-evidence.mjs", import.meta.url).pathname;
const evidenceRoot = process.env.AS07_EVIDENCE_DIR ?? "/tmp/agent-studio-as07-evidence";

test("reusable browser evidence tool checks authorized loopback origins and captures requested viewports", async () => {
  await mkdir(evidenceRoot, { recursive: true });
  const output = await mkdtemp(join(evidenceRoot, "reusable-browser-tool-"));
  const stdout = execFileSync(process.execPath, [
    tool,
    "--url", "http://127.0.0.1:5174/",
    "--authorized-origin", "http://127.0.0.1:5174",
    "--authorized-api-origins", "http://127.0.0.1:8001",
    "--runtime-mode", "simulated",
    "--output-dir", output,
    "--allowed-output-root", evidenceRoot,
    "--viewports", "1920x1080,1366x768,390x844",
    "--screenshots", "true",
    "--timeout", "18",
  ], { cwd: root, encoding: "utf8", timeout: 40_000, maxBuffer: 512 * 1024 });
  const report = JSON.parse(stdout) as {
    status: string;
    runtime_mode: string;
    simulated: boolean;
    viewport_results: Array<{ name: string }>;
    page_checks: { title: string; main_landmarks: number };
    screenshots: Array<{ path: string; sha256: string }>;
    authorized_origins: string[];
    navigations: string[];
  };
  expect(report.status).toBe("completed");
  expect(report.runtime_mode).toBe("simulated");
  expect(report.simulated).toBeTruthy();
  expect(report.page_checks.title).toBe("Agent Studio");
  expect(report.page_checks.main_landmarks).toBeGreaterThan(0);
  expect(report.viewport_results.map((item) => item.name)).toEqual(["1920x1080", "1366x768", "390x844"]);
  expect(report.screenshots).toHaveLength(3);
  expect(report.authorized_origins).toEqual(["http://127.0.0.1:5174", "http://127.0.0.1:8001"]);
  expect(report.navigations.every((url) => new URL(url).origin === "http://127.0.0.1:5174")).toBeTruthy();
  for (const screenshot of report.screenshots) {
    expect(screenshot.sha256).toMatch(/^[a-f0-9]{64}$/);
    await access(join(output, screenshot.path));
  }
  const persisted = JSON.parse(await readFile(join(output, "browser-evidence.json"), "utf8")) as typeof report;
  expect(persisted).toEqual(report);
});

test("browser evidence rejects a URL outside the explicitly authorized loopback origin", async () => {
  const output = join(evidenceRoot, "rejected-browser-tool");
  await mkdir(output, { recursive: true });
  expect(() => execFileSync(process.execPath, [
    tool,
    "--url", "http://127.0.0.1:5174/",
    "--authorized-origin", "http://127.0.0.1:8001",
    "--output-dir", output,
    "--allowed-output-root", evidenceRoot,
  ], { cwd: root, encoding: "utf8", timeout: 10_000 })).toThrow();
});

test("visible browser evidence uses its own Chromium process when a desktop display exists", async () => {
  test.skip(!process.env.DISPLAY, "headful mode requires a local display");
  await mkdir(evidenceRoot, { recursive: true });
  const output = await mkdtemp(join(evidenceRoot, "visible-browser-tool-"));
  const stdout = execFileSync(process.execPath, [
    tool,
    "--url", "http://127.0.0.1:5174/",
    "--authorized-origin", "http://127.0.0.1:5174",
    "--authorized-api-origins", "http://127.0.0.1:8001",
    "--runtime-mode", "simulated",
    "--output-dir", output,
    "--allowed-output-root", evidenceRoot,
    "--viewports", "1366x768",
    "--screenshots", "false",
    "--timeout", "18",
    "--visible",
  ], { cwd: root, encoding: "utf8", timeout: 40_000, maxBuffer: 512 * 1024 });
  const report = JSON.parse(stdout) as { status: string; page_checks: { title: string } };
  expect(report.status).toBe("completed");
  expect(report.page_checks.title).toBe("Agent Studio");
});
