#!/usr/bin/env node
import { createHash } from "node:crypto";
import { mkdir, open, realpath, stat, unlink } from "node:fs/promises";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { chromium } from "@playwright/test";

const MAX_SECONDS = 20;
const MAX_JSON_BYTES = 256 * 1024;
const MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024;
const MAX_EVENTS = 100;
const ALLOWED_VIEWPORTS = new Map([["1920x1080", { width: 1920, height: 1080 }], ["1366x768", { width: 1366, height: 768 }], ["390x844", { width: 390, height: 844 }]]);

function args(argv) {
  const values = {};
  for (let index = 2; index < argv.length; index += 1) {
    const key = argv[index];
    if (!key.startsWith("--")) throw new Error("Argument names must start with --");
    if (key === "--visible") { values.visible = true; continue; }
    if (values[key] !== undefined || !argv[index + 1] || argv[index + 1].startsWith("--")) throw new Error(`Missing or duplicate value for ${key}`);
    values[key] = argv[++index];
  }
  return values;
}

function validateUrl(raw, authorizedOrigin, authorizedApiOrigins = "") {
  const target = new URL(raw);
  if (target.protocol !== "http:" || !["127.0.0.1", "localhost", "[::1]", "::1"].includes(target.hostname) || target.username || target.password) {
    throw new Error("Only credential-free local HTTP development URLs are allowed");
  }
  const auth = new URL(authorizedOrigin);
  if (auth.origin !== authorizedOrigin || auth.origin !== target.origin || auth.protocol !== "http:" || !["127.0.0.1", "localhost", "[::1]", "::1"].includes(auth.hostname)) {
    throw new Error("URL origin must exactly match the explicitly authorized loopback origin");
  }
  const allowedOrigins = [auth.origin, ...authorizedApiOrigins.split(",").filter(Boolean).map((value) => {
    const api = new URL(value);
    if (api.origin !== value || api.protocol !== "http:" || !["127.0.0.1", "localhost", "[::1]", "::1"].includes(api.hostname)) throw new Error("Authorized API origins must be exact loopback HTTP origins");
    return api.origin;
  })];
  if (new Set(allowedOrigins).size !== allowedOrigins.length || allowedOrigins.length > 4) throw new Error("Authorized origin list is invalid");
  return { target, origin: auth.origin, allowedOrigins };
}

async function safeDirectory(outputDirectory, allowedRoot) {
  if (!path.isAbsolute(outputDirectory) || !path.isAbsolute(allowedRoot)) throw new Error("Output paths must be absolute");
  await mkdir(allowedRoot, { recursive: true, mode: 0o700 });
  await mkdir(outputDirectory, { recursive: true, mode: 0o700 });
  const root = await realpath(allowedRoot);
  const output = await realpath(outputDirectory);
  if (output !== root && !output.startsWith(`${root}${path.sep}`)) throw new Error("Output directory is outside the authorized root");
  const info = await stat(output);
  if (!info.isDirectory()) throw new Error("Output path is not a directory");
  return output;
}

function scrub(value) {
  return String(value).replace(/(?:sk|sk-proj)-[A-Za-z0-9_-]{20,}/gi, "[REDACTED]").replace(/gh[pousr]_[A-Za-z0-9]{20,}/g, "[REDACTED]").replace(/AKIA[0-9A-Z]{16}/g, "[REDACTED]").slice(0, 2048);
}

function safeUrl(value) {
  try {
    const url = new URL(value);
    url.username = "";
    url.password = "";
    url.search = "";
    url.hash = "";
    return url.href;
  } catch {
    return "[URL no disponible]";
  }
}

async function main() {
  const options = args(process.argv);
  if (!options["--url"] || !options["--authorized-origin"] || !options["--output-dir"] || !options["--allowed-output-root"]) {
    throw new Error("Use --url --authorized-origin --output-dir and --allowed-output-root");
  }
  const { target, origin, allowedOrigins } = validateUrl(options["--url"], options["--authorized-origin"], options["--authorized-api-origins"] ?? "");
  const runtimeMode = options["--runtime-mode"] ?? "unknown";
  if (!["unknown", "synthetic", "simulated", "real"].includes(runtimeMode)) {
    throw new Error("Runtime mode must be unknown, synthetic, simulated, or real");
  }
  const output = await safeDirectory(options["--output-dir"], options["--allowed-output-root"]);
  const viewportNames = (options["--viewports"] ?? "1366x768").split(",");
  if (viewportNames.length > 3 || viewportNames.some((name) => !ALLOWED_VIEWPORTS.has(name))) throw new Error("Viewport selection is outside the supported allowlist");
  const timeoutMs = Math.min(MAX_SECONDS, Math.max(1, Number(options["--timeout"] ?? 12))) * 1000;
  const started = Date.now();
  const report = {
    schema_version: 1,
    source: "local_browser_test",
    runtime_mode: runtimeMode,
    simulated: ["synthetic", "simulated"].includes(runtimeMode),
    requested_url: safeUrl(target.href),
    final_url: null,
    authorized_origins: allowedOrigins,
    navigations: [],
    started_at: new Date(started).toISOString(),
    duration_ms: 0,
    viewport_results: [],
    page_checks: null,
    console_errors: [],
    page_errors: [],
    network_failures: [],
    blocked_origins: [],
    screenshots: [],
    overflow: null,
    status: "running",
  };
  let browser;
  let context;
  try {
    browser = await chromium.launch({ headless: !options.visible });
    context = await browser.newContext({ viewport: ALLOWED_VIEWPORTS.get(viewportNames[0]), acceptDownloads: false, serviceWorkers: "block" });
    const page = await context.newPage();
    page.setDefaultTimeout(timeoutMs);
    page.on("framenavigated", (frame) => {
      if (frame === page.mainFrame() && report.navigations.length < 20) {
        report.navigations.push(safeUrl(frame.url()));
      }
    });
    page.on("console", (message) => { if (message.type() === "error" && report.console_errors.length < MAX_EVENTS) report.console_errors.push(scrub(message.text())); });
    page.on("pageerror", (error) => { if (report.page_errors.length < MAX_EVENTS) report.page_errors.push(scrub(error.message)); });
    page.on("requestfailed", (request) => { if (report.network_failures.length < MAX_EVENTS) report.network_failures.push({ url: safeUrl(request.url()), error: scrub(request.failure()?.errorText ?? "request failed") }); });
    page.on("response", (response) => {
      const missingFavicon = response.status() === 404 && new URL(response.url()).pathname.endsWith("/favicon.ico");
      if (response.status() >= 400 && !missingFavicon && report.network_failures.length < MAX_EVENTS) {
        report.network_failures.push({ url: safeUrl(response.url()), status: response.status() });
      }
    });
    await page.route("**/*", async (route) => {
      const url = route.request().url();
      if (url.startsWith("data:") || url.startsWith("blob:")) return route.continue();
      try {
        if (!allowedOrigins.includes(new URL(url).origin)) {
          if (report.blocked_origins.length < MAX_EVENTS) {
            report.blocked_origins.push(safeUrl(new URL(url).origin));
          }
          return route.abort("blockedbyclient");
        }
      } catch { return route.abort("blockedbyclient"); }
      return route.continue();
    });
    const response = await page.goto(target.href, { waitUntil: "domcontentloaded", timeout: timeoutMs });
    report.final_url = safeUrl(page.url());
    if (new URL(page.url()).origin !== origin) throw new Error("Navigation escaped the authorized loopback origin");
    report.page_checks = await page.evaluate(() => ({
      title: document.title.slice(0, 160),
      ready_state: document.readyState,
      main_landmarks: document.querySelectorAll("main, [role=main]").length,
      heading_count: document.querySelectorAll("h1").length,
      document_language: document.documentElement.lang.slice(0, 16),
    }));
    for (const viewportName of viewportNames) {
      const viewport = ALLOWED_VIEWPORTS.get(viewportName);
      await page.setViewportSize(viewport);
      await page.waitForTimeout(100);
      const overflow = await page.evaluate(() => ({ viewport_width: document.documentElement.clientWidth, document_width: document.documentElement.scrollWidth, horizontal: document.documentElement.scrollWidth > document.documentElement.clientWidth }));
      report.viewport_results.push({ name: viewportName, ...overflow });
      report.overflow ??= overflow.horizontal;
      if (options["--screenshots"] === "true") {
        const name = `browser-${viewportName}.png`;
        const destination = path.join(output, name);
        const bytes = await page.screenshot({ fullPage: false, type: "png", timeout: timeoutMs });
        if (bytes.byteLength < 24 || bytes.byteLength > MAX_SCREENSHOT_BYTES || !Buffer.from(bytes.subarray(0, 8)).equals(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]))) {
          throw new Error("Screenshot is empty, invalid, or exceeds the per-file output limit");
        }
        const file = await open(destination, "wx", 0o600);
        try { await file.writeFile(bytes); } catch (error) { await unlink(destination).catch(() => undefined); throw error; } finally { await file.close(); }
        report.screenshots.push({ path: name, size: bytes.byteLength, sha256: createHash("sha256").update(bytes).digest("hex"), viewport: viewportName });
      }
    }
    report.http_status = response?.status() ?? null;
    report.status = response
      && response.status() < 400
      && !report.console_errors.length
      && !report.page_errors.length
      && !report.network_failures.length
      && !report.blocked_origins.length
      && !report.overflow
      ? "completed"
      : "issues_found";
  } catch (error) {
    report.status = "failed";
    report.error = scrub(error instanceof Error ? error.message : "Browser evidence failed");
  } finally {
    if (context) await context.close().catch(() => undefined);
    if (browser) await browser.close().catch(() => undefined);
    report.duration_ms = Date.now() - started;
  }
  const json = Buffer.from(`${JSON.stringify(report, null, 2)}\n`);
  if (json.byteLength > MAX_JSON_BYTES) throw new Error("Browser report exceeds the output size limit");
  const resultPath = path.join(output, "browser-evidence.json");
  const result = await open(resultPath, "wx", 0o600);
  try { await result.writeFile(json); } catch (error) { await unlink(resultPath).catch(() => undefined); throw error; } finally { await result.close(); }
  process.stdout.write(json.toString("utf8"));
  if (report.status === "failed") process.exitCode = 1;
}

main().catch((error) => {
  process.stderr.write(`${scrub(error instanceof Error ? error.message : "Browser evidence failed")}\n`);
  process.exitCode = 2;
});
