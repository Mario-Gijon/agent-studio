import { expect, test, type WebSocketRoute } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";

const evidence = process.env.AS06_EVIDENCE_DIR ?? "/tmp/agent-studio-as06-evidence";

async function assertNoHorizontalOverflow(page: import("@playwright/test").Page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
  expect(overflow, `horizontal overflow at ${page.viewportSize()?.width}`).toBeFalsy();
}

test("the isolated interface supports the full supervised flow without a real turn", async ({ page, context, request }) => {
  test.setTimeout(120_000);
  await mkdir(evidence, { recursive: true });
  const consoleErrors: string[] = [];
  const networkErrors: string[] = [];
  let intentionallyOffline = false;
  let streamRoute: WebSocketRoute | undefined;
  page.on("console", (message) => { if (message.type() === "error") consoleErrors.push(message.text()); });
  page.on("pageerror", (error) => consoleErrors.push(error.message));
  page.on("requestfailed", (requestEvent) => {
    if (!intentionallyOffline) networkErrors.push(`${requestEvent.method()} ${requestEvent.url()}`);
  });
  await page.routeWebSocket(
    (url) => url.pathname.startsWith("/api/v1/executions/") && url.pathname.endsWith("/stream"),
    (route) => { streamRoute = route; route.connectToServer(); },
  );

  const environmentResponse = await request.get("http://127.0.0.1:8001/api/v1/test/environment");
  expect(environmentResponse.ok()).toBeTruthy();
  const environment = await environmentResponse.json() as { fixture_repo_path: string; fixture_plan_archive: string; quota_data: string };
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
  await expect(page.getByRole("heading", { name: "Proyectos" })).toBeVisible();
  await page.getByLabel("Ruta local del repositorio").fill(environment.fixture_repo_path);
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
  await expect(page.getByText(/Presupuesto autorizado/)).toBeVisible();
  await page.getByRole("button", { name: "Autorizar configuración" }).click();
  await expect(page).toHaveURL(/#\/ejecucion\//, { timeout: 30_000 });
  const executionId = new URL(page.url()).hash.split("/").at(-1) ?? "";
  await expect(page.getByText("Preparada", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Inicio live deshabilitado" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Detener" })).toBeDisabled();
  await expect(page.getByText(/La API actual no ofrece una operación de fin definitivo/)).toBeVisible();

  await page.getByRole("button", { name: "Iniciar simulación" }).click();
  await expect.poll(async () => {
    const response = await request.get(`http://127.0.0.1:8001/api/v1/test/executions/${executionId}/snapshot`);
    if (!response.ok()) return "unavailable";
    return ((await response.json()) as { state: string }).state;
  }, { timeout: 15_000 }).toBe("RUNNING");
  await expect(page.getByText("En curso", { exact: true })).toBeVisible({ timeout: 15_000 });
  await expect(page.locator(".detail-facts > div").nth(1).locator("strong")).not.toHaveText("Sin hito activo", { timeout: 15_000 });
  const pauseResponse = page.waitForResponse((response) => response.url().endsWith(`/api/v1/executions/${executionId}/pause`) && response.request().method() === "POST");
  await page.getByRole("button", { name: "Pausar" }).click();
  const pauseResult = await pauseResponse;
  const pauseState = (await pauseResult.json()) as { state: string };
  expect(["PAUSED", "INTERRUPTION_UNCONFIRMED"]).toContain(pauseState.state);
  await expect(page.getByText(pauseState.state === "PAUSED" ? "Pausada" : "Parada sin confirmar", { exact: true })).toBeVisible({ timeout: 20_000 });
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
  await expect(page.getByText("Completada", { exact: true })).toBeVisible({ timeout: 60_000 });
  await expect(page.getByText("3 de 3 completados")).toBeVisible();
  await expect(page.locator(".summary-list div").filter({ hasText: "Publicación" }).locator("dd")).toHaveText("VERIFIED");
  await expect(page.getByText("Eventos", { exact: true })).toBeVisible();
  await expect(page.getByText("publication · verified").first()).toBeVisible();
  await page.screenshot({ path: join(evidence, "execution-completed-1366x768.png") });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator(".main-column").evaluate((element) => element.scrollTo(0, 0));
  await assertNoHorizontalOverflow(page);
  await page.screenshot({ path: join(evidence, "execution-completed-390x844.png") });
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
  await context.setOffline(false);
  intentionallyOffline = false;
  await expect(page.getByText("Eventos en directo")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByRole("button", { name: "Inicio live deshabilitado" })).toBeDisabled();
  expect(consoleErrors, consoleErrors.join("\n")).toEqual([]);
  expect(networkErrors.filter((item) => !item.includes("favicon")), networkErrors.join("\n")).toEqual([]);
});
