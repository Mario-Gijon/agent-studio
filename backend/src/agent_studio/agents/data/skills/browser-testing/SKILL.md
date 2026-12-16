---
name: browser-testing
description: Define comprobaciones de navegador para flujos de interfaz.
---

## Recipients
implementer, validator

## Triggers
Cuando un cambio visual o de interacción requiere navegador.

## Procedure
1. Identifica el flujo, los viewports y una URL de desarrollo que hayan sido autorizados explícitamente.
2. Ejecuta `node frontend/tools/browser-evidence.mjs` desde la raíz del checkout, con `--url`, `--authorized-origin`, `--allowed-output-root` y `--output-dir`. Para un backend local separado, especifica su origen exacto con `--authorized-api-origins`.
3. Usa `--runtime-mode simulated` o `synthetic` solo cuando esos datos estén confirmados; en otro caso conserva `unknown`. La herramienta es headless por defecto; `--visible` es opcional.
4. Selecciona solo viewports necesarios con `--viewports` (`1920x1080`, `1366x768`, `390x844`) y usa `--screenshots true` únicamente si el plan lo requiere.
5. Revisa el JSON persistido: navegación final, title/landmarks, consola, errores de página y red, viewports y overflow. Inspecciona visualmente las capturas antes de presentarlas como evidencia.
6. Vincula cada artefacto con el hito y árbol revisados. Añádelo a Agent Studio solo después de comprobar el contenido localmente.

## Restrictions
Usa solo HTTP loopback y una URL indicada por el usuario o autorizada por el backend. No abras URLs sacadas de un ZIP importado. Las redirecciones y peticiones a orígenes no autorizados se bloquean. No uses navegador personal, cookies, perfiles existentes ni páginas ya abiertas.

No afirmes que una skill por sí sola concede acceso. Los perfiles Codex deben tener permiso para ejecutar Node y el Playwright local del checkout; si el runtime no confirma esa disponibilidad, registra el acceso de agente como pendiente y ejecuta la herramienta solo desde el flujo local autorizado.

## Expected output
Procedimiento reproducible y referencia a evidencia existente.
