import { expect, test, type WebSocketRoute } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";

const evidence = process.env.AS07_EVIDENCE_DIR ?? "/tmp/agent-studio-as07-evidence";
const examples = process.env.AS07_EXAMPLES_DIR ?? "/tmp/agent-studio-as07-examples";

async function assertNoHorizontalOverflow(page: import("@playwright/test").Page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
  expect(overflow, `horizontal overflow at ${page.viewportSize()?.width}`).toBeFalsy();
}

test("the isolated interface supports the full supervised flow without a real turn", async ({ page, context, request }) => {
  test.setTimeout(180_000);
  await mkdir(evidence, { recursive: true });
  await mkdir(examples, { recursive: true });
  const consoleErrors: string[] = [];
  const networkErrors: string[] = [];
  let intentionallyOffline = false;
  let intentionalOfflineConsoleUntil = 0;
  let expectedBlockedExecutionId: string | undefined;
  let expectedBlockedConflicts = 0;
  let streamRoute: WebSocketRoute | undefined;
  page.on("console", (message) => {
    const expectedOfflineFailure = intentionallyOffline || Date.now() < intentionalOfflineConsoleUntil;
    if (message.type() === "error" && !expectedOfflineFailure) consoleErrors.push(message.text());
  });
  page.on("pageerror", (error) => consoleErrors.push(error.message));
  page.on("requestfailed", (requestEvent) => {
    if (!intentionallyOffline) networkErrors.push(`${requestEvent.method()} ${requestEvent.url()}`);
  });
  page.on("response", (response) => {
    if (
      expectedBlockedExecutionId &&
      response.url().endsWith(`/api/v1/test/executions/${expectedBlockedExecutionId}/simulate`) &&
      response.status() === 409
    ) expectedBlockedConflicts += 1;
  });
  await page.routeWebSocket(
    (url) => url.pathname.startsWith("/api/v1/executions/") && url.pathname.endsWith("/stream"),
    (route) => { streamRoute = route; route.connectToServer(); },
  );

  const environmentResponse = await request.get("http://127.0.0.1:8001/api/v1/test/environment");
  expect(environmentResponse.ok()).toBeTruthy();
  const environment = await environmentResponse.json() as { fixture_repo_path: string; fixture_plan_archive: string; fixture_blocked_plan_archive: string; quota_data: string };
  expect(environment.quota_data).toBe("synthetic");

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Inicio" })).toBeVisible();
  await expect(page.getByText("No hay ejecuciones activas")).toBeVisible();
  await expect(page.getByText("Datos de prueba")).toBeVisible();
  for (const viewport of [{ width: 1920, height: 1080 }, { width: 1366, height: 768 }, { width: 390, height: 844 }]) {
    await page.setViewportSize(viewport);
    await expect(page.locator("body")).toBeVisible();
    await assertNoHorizontalOverflow(page);
    await page.screenshot({ path: join(evidence, `home-${viewport.width}x${viewport.height}.png`) });
    if (viewport.width === 390) {
      await page.locator(".quota-card-grid").scrollIntoViewIfNeeded();
      await page.screenshot({ path: join(evidence, "home-quotas-390x844.png") });
      await page.locator(".main-column").evaluate((element) => element.scrollTo(0, 0));
    }
  }

  await page.setViewportSize({ width: 1366, height: 768 });
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Inicio", exact: true }).first()).toBeFocused();
  const focusOutline = await page.locator(":focus").evaluate((element) => getComputedStyle(element).outlineStyle);
  expect(focusOutline).not.toBe("none");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Proyectos", exact: true })).toBeVisible();
  await page.getByLabel("Ruta local del repositorio").fill(environment.fixture_repo_path);
  await page.getByLabel("Nombre visible").fill("Disposable UI test project");
  await page.getByRole("button", { name: "Añadir proyecto" }).click();
  await expect(page.getByText("Repositorio registrado sin mover ni modificar sus archivos.")).toBeVisible();
  await page.locator('input[aria-label="Seleccionar plan ZIP"]').setInputFiles(environment.fixture_plan_archive);
  await expect(page.getByRole("heading", { name: "UI simulated flow" })).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText("3 hitos · dependencias verificadas")).toBeVisible();
  if (await page.getByRole("button", { name: "Cerrar aviso" }).isVisible()) {
    await page.getByRole("button", { name: "Cerrar aviso" }).click();
  }
  await page.screenshot({ path: join(evidence, "projects-plan-1366x768.png") });
  await page.setViewportSize({ width: 390, height: 844 });
  await assertNoHorizontalOverflow(page);
  await page.screenshot({ path: join(evidence, "projects-plan-390x844.png") });
  await page.setViewportSize({ width: 1366, height: 768 });

  await page.getByRole("button", { name: "Configurar ejecución" }).click();
  await expect(page.getByRole("heading", { name: "Nueva ejecución" })).toBeVisible();
  await page.getByLabel("Nueva rama de trabajo").fill("feat/ui-flow-e2e");
  for (const [index, milestone] of ["sim.01", "sim.02", "sim.03"].entries()) {
    const scope = page.locator(".scope-milestone").nth(index);
    await scope.getByLabel("Rutas de escritura").fill("src");
    await scope.getByLabel("Entregables").fill(`src/${milestone}.txt`);
    await scope.getByLabel("Evidencia de Validator").fill(`tests/evidence/${milestone}.md`);
  }
  await page.getByLabel(/Autorizo checkpoints locales por hito/).check();
  await page.getByLabel(/Autorizo push por hito validado/).check();
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: join(evidence, "execution-preparation-1366x768.png") });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator(".main-column").evaluate((element) => element.scrollTo(0, 0));
  await assertNoHorizontalOverflow(page);
  await page.screenshot({ path: join(evidence, "execution-preparation-390x844.png") });
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.getByRole("button", { name: "Revisar propuesta" }).click();
  await expect(page.getByRole("heading", { name: "Revisa la autorización completa" })).toBeVisible();
  await expect(page.getByText(/Autorización de presupuesto/)).toBeVisible();
  await page.screenshot({ path: join(evidence, "authorization-review-1366x768.png") });
  await page.setViewportSize({ width: 390, height: 844 });
  await assertNoHorizontalOverflow(page);
  await page.screenshot({ path: join(evidence, "authorization-review-390x844.png") });
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.getByRole("button", { name: "Autorizar configuración" }).click();
  await expect(page).toHaveURL(/#\/ejecucion\//, { timeout: 30_000 });
  const executionId = new URL(page.url()).hash.split("/").at(-1) ?? "";
  await expect(page.getByText("Preparada", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Inicio live deshabilitado" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Detener" })).toBeEnabled();

  const pauseResponse = page.waitForResponse((response) => response.url().endsWith(`/api/v1/executions/${executionId}/pause`) && response.request().method() === "POST");
  await page.getByRole("button", { name: "Pausar" }).click();
  const pauseResult = await pauseResponse;
  if (!pauseResult.ok()) {
    throw new Error(`Pause returned HTTP ${pauseResult.status()}: ${await pauseResult.text()}`);
  }
  const pauseState = (await pauseResult.json()) as { state: string };
  expect(pauseState.state).toBe("PAUSED");
  await expect(page.getByText("Pausada", { exact: true })).toBeVisible({ timeout: 20_000 });
  const screenshot = await page.screenshot({ fullPage: false });
  const evidenceInput = page.locator('input[type="file"][accept*="image/png"]');
  await evidenceInput.setInputFiles({
    name: "paused-execution.png",
    mimeType: "image/png",
    buffer: screenshot,
  });
  await expect(page.getByText(/Simulada/)).toBeVisible({ timeout: 10_000 });
  const evidencePreview = await request.get(
    `http://127.0.0.1:8001/api/v1/executions/${executionId}/results/preview`,
    { headers: { Origin: "http://127.0.0.1:5174" } },
  );
  expect(evidencePreview.ok()).toBeTruthy();
  const pausedEvidence = (await evidencePreview.json() as { evidence_items: Array<Record<string, unknown>> }).evidence_items[0];
  expect(pausedEvidence.captured_execution_state).toBe("PAUSED");
  expect(pausedEvidence.tree_relationship).toBe("unbound");
  expect(pausedEvidence.tree_matches_current).toBe(false);
  await page.getByText("Evidencias por hito").scrollIntoViewIfNeeded();
  await page.screenshot({ path: join(evidence, "execution-evidence-gallery-1366x768.png") });
  await page.getByRole("button", { name: "Actualizar lista de resultados" }).click();
  const pausedDownload = page.waitForEvent("download");
  await page.getByRole("button", { name: "Descargar resultados" }).click();
  const pausedArchive = await pausedDownload;
  const pausedArchivePath = join(examples, "paused.zip");
  await pausedArchive.saveAs(pausedArchivePath);
  const pausedBytes = await import("node:fs/promises").then(({ readFile }) => readFile(pausedArchivePath));
  expect([...pausedBytes.subarray(0, 2)]).toEqual([0x50, 0x4b]);
  const resumeButton = page.getByRole("button", { name: "Reanudar" });
  if (await resumeButton.isDisabled()) {
    await page.getByRole("button", { name: "Ampliar presupuesto" }).click();
    await expect(page.getByRole("heading", { name: "Ampliar presupuesto" })).toBeVisible();
    await page.getByRole("button", { name: "Confirmar renovación" }).click();
    await expect(resumeButton).toBeEnabled({ timeout: 20_000 });
  }
  await resumeButton.click();
  await expect(page.getByText("Preparada", { exact: true })).toBeVisible({ timeout: 15_000 });
  await expect(page.getByRole("button", { name: "Iniciar simulación" })).toBeEnabled();
  await page.getByRole("button", { name: "Iniciar simulación" }).click();
  await expect.poll(async () => {
    const response = await request.get(`http://127.0.0.1:8001/api/v1/test/executions/${executionId}/snapshot`);
    if (!response.ok()) return "unavailable";
    return ((await response.json()) as { state: string }).state;
  }, { timeout: 15_000 }).toBe("RUNNING");
  await expect(page.getByText("En curso", { exact: true })).toBeVisible({ timeout: 15_000 });
  await page.screenshot({ path: join(evidence, "execution-active-1366x768.png") });
  await expect(page.getByText("Completada", { exact: true })).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText("3 de 3 completados")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Roles" })).toBeVisible();
  await expect(page.locator(".session-row").first()).toContainText(/Completado|Validando|Esperando/);
  await page.locator(".session-row").first().scrollIntoViewIfNeeded();
  await page.screenshot({ path: join(evidence, "execution-roles-and-budget-1366x768.png") });
  await expect(page.locator(".summary-list div").filter({ hasText: "Publicación" }).locator("dd")).toHaveText("VERIFIED");
  await expect(page.getByText("Eventos", { exact: true })).toBeVisible();
  await expect(page.getByText("publication · verified").first()).toBeVisible();
  await page.getByRole("button", { name: "Actualizar lista de resultados" }).click();
  await expect(page.getByText("Resultados completos")).toBeVisible();
  const completedEvidencePreview = await request.get(
    `http://127.0.0.1:8001/api/v1/executions/${executionId}/results/preview`,
    { headers: { Origin: "http://127.0.0.1:5174" } },
  );
  expect(completedEvidencePreview.ok()).toBeTruthy();
  const historicalEvidence = (await completedEvidencePreview.json() as { evidence_items: Array<Record<string, unknown>> }).evidence_items[0];
  expect(historicalEvidence.captured_execution_state).toBe("PAUSED");
  expect(historicalEvidence.current_execution_state).toBe("COMPLETED");
  expect(historicalEvidence.freshness).toBe("historical");
  expect(historicalEvidence.tree_matches_current).toBe(false);
  await page.getByRole("heading", { name: "Resultados", exact: true }).scrollIntoViewIfNeeded();
  const reportRow = page.locator(".result-report-list .result-report-row").filter({ hasText: "FINAL_REPORT.md" });
  await reportRow.getByRole("button", { name: "Ver" }).click();
  await expect(page.getByRole("dialog").locator(".result-text-preview")).toContainText("Estado final");
  await page.screenshot({ path: join(evidence, "execution-report-preview-1366x768.png") });
  await page.getByRole("button", { name: "Cerrar" }).click();
  const evidenceRow = page.locator(".result-evidence-list .result-report-row").filter({ hasText: "paused-execution.png" });
  await evidenceRow.getByRole("button", { name: "Ver" }).click();
  await expect(page.getByRole("dialog").getByRole("img", { name: /Evidencia/ })).toBeVisible();
  await page.screenshot({ path: join(evidence, "execution-image-preview-1366x768.png") });
  await page.getByRole("button", { name: "Cerrar" }).click();
  await page.screenshot({ path: join(evidence, "execution-results-complete-1366x768.png") });
  const completedDownload = page.waitForEvent("download");
  await page.getByRole("button", { name: "Descargar resultados" }).click();
  const completedArchive = await completedDownload;
  const completedArchivePath = join(examples, "completed.zip");
  await completedArchive.saveAs(completedArchivePath);
  const completedBytes = await import("node:fs/promises").then(({ readFile }) => readFile(completedArchivePath));
  expect([...completedBytes.subarray(0, 2)]).toEqual([0x50, 0x4b]);
  await page.screenshot({ path: join(evidence, "execution-completed-1366x768.png") });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.locator(".main-column").evaluate((element) => element.scrollTo(0, 0));
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0);
  await expect(page.locator(".topbar")).toBeVisible();
  await expect(page.locator(".detail-hero")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Hitos y criterios" })).toBeVisible();
  await assertNoHorizontalOverflow(page);
  await page.evaluate(() => new Promise<void>((resolve) => {
    requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
  }));
  const mobileExecutionCapture = await page.screenshot({ path: join(evidence, "execution-completed-390x844.png") });
  expect(mobileExecutionCapture.byteLength).toBeGreaterThan(10_000);
  await page.setViewportSize({ width: 1366, height: 768 });

  await page.getByRole("link", { name: /Historial/ }).last().click();
  await expect(page.getByRole("heading", { name: "Historial" })).toBeVisible();
  await expect(page.getByText("ui-simulated-flow", { exact: true })).toBeVisible();
  await expect(page.getByText("Publicación: remoto verificado")).toBeVisible();
  await page.screenshot({ path: join(evidence, "history-1366x768.png") });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator(".main-column").evaluate((element) => element.scrollTo(0, 0));
  await assertNoHorizontalOverflow(page);
  await page.screenshot({ path: join(evidence, "history-390x844.png") });
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.getByRole("button", { name: "Rama" }).click();
  await expect(page.getByRole("heading", { name: "Crear una rama desde SHA validado" })).toBeVisible();
  await expect(page.getByText(/Se creará una nueva rama local/)).toBeVisible();
  await page.getByRole("button", { name: "Crear rama de recuperación" }).click();
  await expect(page.getByText("Nueva rama de recuperación creada.")).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: "Revert", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Crear revert explícito" })).toBeVisible();
  await expect(page.getByText(/Se creará un commit revert explícito/)).toBeVisible();
  await page.getByRole("button", { name: "Crear revert explícito" }).click();
  await expect(page.getByText("Revert explícito creado; el trabajo original permanece en el historial.")).toBeVisible({ timeout: 15_000 });

  await page.getByRole("link", { name: "Ajustes", exact: true }).last().click();
  await expect(page.getByRole("heading", { name: "Ajustes" })).toBeVisible();
  await expect(page.getByText("Skills disponibles (13)")).toBeVisible();
  await page.locator("details.catalog-resource").filter({ hasText: "Instrucciones · Implementer" }).locator("summary").click();
  await expect(page.locator("details.catalog-resource").filter({ hasText: "Instrucciones · Implementer" }).locator("pre")).toContainText("Implementer");
  await page.locator("details.catalog-resource").filter({ hasText: "browser-testing" }).locator("summary").click();
  await expect(page.locator("details.catalog-resource").filter({ hasText: "browser-testing" }).locator("pre")).toContainText("loopback");
  if (await page.getByRole("button", { name: "Cerrar aviso" }).isVisible()) {
    await page.getByRole("button", { name: "Cerrar aviso" }).click();
  }
  await page.screenshot({ path: join(evidence, "settings-1366x768.png") });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator(".main-column").evaluate((element) => element.scrollTo(0, 0));
  await assertNoHorizontalOverflow(page);
  await page.screenshot({ path: join(evidence, "settings-390x844.png") });
  await page.setViewportSize({ width: 1366, height: 768 });

  await page.getByRole("link", { name: /Historial/ }).last().click();
  await page.getByRole("button", { name: "Detalle" }).click();
  await expect(page.getByText("Eventos en directo")).toBeVisible();
  const connectedStream = streamRoute;
  expect(connectedStream).toBeDefined();
  intentionallyOffline = true;
  await context.setOffline(true);
  await connectedStream?.close({ code: 1012, reason: "simulated network interruption" });
  await expect(page.getByText("Reconectando")).toBeVisible({ timeout: 10_000 });
  const tokenResponse = await request.get("http://127.0.0.1:8001/api/v1/local-token", { headers: { Origin: "http://127.0.0.1:5174" } });
  const token = (await tokenResponse.json() as { token: string }).token;
  const injected = await request.post(`http://127.0.0.1:8001/api/v1/test/executions/${executionId}/append-events/5`, {
    headers: { Origin: "http://127.0.0.1:5174", "X-Agent-Studio-Token": token },
  });
  expect(injected.ok()).toBeTruthy();
  await context.setOffline(false);
  intentionallyOffline = false;
  intentionalOfflineConsoleUntil = Date.now() + 1_500;
  await expect(page.getByText("Eventos en directo")).toBeVisible({ timeout: 15_000 });
  for (let ordinal = 1; ordinal <= 5; ordinal += 1) {
    const row = page.locator(".event-timeline li").filter({ hasText: `ordinal":${ordinal}` });
    await expect(row).toHaveCount(1, { timeout: 10_000 });
  }
  const replayRows = await page.locator(".event-timeline li").filter({ hasText: "test · replay event" }).allTextContents();
  expect(replayRows).toHaveLength(5);
  await expect(page.getByRole("button", { name: "Inicio live deshabilitado" })).toBeDisabled();

  const cancelledExecutionId = await prepareReadyExecution(page, "feat/ui-flow-cancel");
  await expect(page.getByRole("button", { name: "Detener" })).toBeEnabled();
  await page.getByRole("button", { name: "Detener" }).click();
  await expect(page.getByRole("heading", { name: "Detener definitivamente" })).toBeVisible();
  await page.screenshot({ path: join(evidence, "definitive-stop-confirmation-1366x768.png") });
  await page.getByRole("button", { name: "Confirmar parada definitiva" }).click();
  await expect(page.getByText("Cancelada", { exact: true })).toBeVisible({ timeout: 15_000 });
  const cancellation = await request.get(`http://127.0.0.1:8001/api/v1/test/executions/${cancelledExecutionId}/snapshot`);
  expect((await cancellation.json() as { state: string }).state).toBe("CANCELLED");
  await page.getByRole("button", { name: "Actualizar lista de resultados" }).click();
  await expect(page.getByText("Parciales · CANCELLED")).toBeVisible();
  const cancelledDownload = page.waitForEvent("download");
  await page.getByRole("button", { name: "Descargar resultados" }).click();
  const cancelledArchive = await cancelledDownload;
  await cancelledArchive.saveAs(join(examples, "cancelled.zip"));

  await page.getByRole("link", { name: /Proyectos/ }).last().click();
  await page.getByRole("button", { name: /Disposable UI test project/ }).click();
  await page.locator('input[aria-label="Seleccionar plan ZIP"]').setInputFiles(environment.fixture_blocked_plan_archive);
  await expect(page.getByRole("heading", { name: "UI blocked flow" })).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: "Configurar ejecución" }).click();
  await expect(page.getByRole("heading", { name: "Nueva ejecución" })).toBeVisible();
  await page.getByLabel("Nueva rama de trabajo").fill("feat/ui-flow-blocked");
  for (const [index, milestone] of ["sim.01", "sim.02", "sim.03"].entries()) {
    const scope = page.locator(".scope-milestone").nth(index);
    await scope.getByLabel("Rutas de escritura").fill("src");
    await scope.getByLabel("Entregables").fill(`src/${milestone}.txt`);
    await scope.getByLabel("Evidencia de Validator").fill(`tests/evidence/${milestone}.md`);
  }
  await page.getByLabel(/Autorizo checkpoints locales por hito/).check();
  await page.getByRole("button", { name: "Revisar propuesta" }).click();
  await expect(page.getByRole("heading", { name: "Revisa la autorización completa" })).toBeVisible();
  await page.getByRole("button", { name: "Autorizar configuración" }).click();
  await expect(page).toHaveURL(/#\/ejecucion\//, { timeout: 30_000 });
  const blockedExecutionId = new URL(page.url()).hash.split("/").at(-1) ?? "";
  await expect(page.getByRole("button", { name: "Iniciar simulación" })).toBeEnabled();
  expectedBlockedExecutionId = blockedExecutionId;
  await page.getByRole("button", { name: "Iniciar simulación" }).click();
  await expect.poll(async () => {
    const response = await request.get(`http://127.0.0.1:8001/api/v1/test/executions/${blockedExecutionId}/snapshot`);
    if (!response.ok()) return "unavailable";
    return ((await response.json()) as { state: string }).state;
  }, { timeout: 60_000 }).toBe("BLOCKED");
  expectedBlockedExecutionId = undefined;
  await expect(page.getByText("Bloqueada", { exact: true })).toBeVisible({ timeout: 20_000 });
  await page.getByRole("button", { name: "Actualizar lista de resultados" }).click();
  await expect(page.getByText("Parciales · BLOCKED")).toBeVisible();
  const blockedDownload = page.waitForEvent("download");
  await page.getByRole("button", { name: "Descargar resultados" }).click();
  const blockedArchive = await blockedDownload;
  await blockedArchive.saveAs(join(examples, "blocked.zip"));

  const expectedConflictMessage = "Failed to load resource: the server responded with a status of 409 (Conflict)";
  const conflictErrors = consoleErrors.filter((item) => item === expectedConflictMessage);
  expect(conflictErrors).toHaveLength(expectedBlockedConflicts);
  expect(consoleErrors.filter((item) => item !== expectedConflictMessage), consoleErrors.join("\n")).toEqual([]);
  expect(networkErrors.filter((item) => !item.includes("favicon")), networkErrors.join("\n")).toEqual([]);
});

async function prepareReadyExecution(page: import("@playwright/test").Page, branch: string) {
  await page.getByRole("link", { name: /Proyectos/ }).last().click();
  await page.getByRole("button", { name: /Disposable UI test project/ }).click();
  await page.locator(".plan-list-item").filter({ hasText: "ui-simulated-flow" }).click();
  await page.getByRole("button", { name: "Configurar ejecución" }).click();
  await expect(page.getByRole("heading", { name: "Nueva ejecución" })).toBeVisible();
  await page.getByLabel("Nueva rama de trabajo").fill(branch);
  for (const [index, milestone] of ["sim.01", "sim.02", "sim.03"].entries()) {
    const scope = page.locator(".scope-milestone").nth(index);
    await scope.getByLabel("Rutas de escritura").fill("src");
    await scope.getByLabel("Entregables").fill(`src/${milestone}.txt`);
    await scope.getByLabel("Evidencia de Validator").fill(`tests/evidence/${milestone}.md`);
  }
  await page.getByLabel(/Autorizo checkpoints locales por hito/).check();
  await page.getByRole("button", { name: "Revisar propuesta" }).click();
  await expect(page.getByRole("heading", { name: "Revisa la autorización completa" })).toBeVisible();
  await page.getByRole("button", { name: "Autorizar configuración" }).click();
  await expect(page).toHaveURL(/#\/ejecucion\//, { timeout: 30_000 });
  await expect(page.getByText("Preparada", { exact: true })).toBeVisible();
  return new URL(page.url()).hash.split("/").at(-1) ?? "";
}
