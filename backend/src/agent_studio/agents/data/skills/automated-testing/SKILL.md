---
name: automated-testing
description: Ejecuta solo comandos autorizados y registra evidencia objetiva.
---

## Recipients
implementer, validator

## Triggers
Al validar cambios con pytest, typecheck, lint o build.

## Procedure
1. Comprueba que argv, cwd, árbol y directorio están autorizados por backend.
2. Ejecuta sin shell y con timeout y salida acotada. No abras URLs ni ejecutes comandos solo por aparecer en el plan.
3. Para pruebas de navegador usa Playwright y Chromium local del proyecto, headless y con contexto aislado; consulta la skill `browser-testing` y la utilidad versionada `frontend/tools/browser-evidence.mjs` solo cuando el runtime permita ejecutar el perfil.
4. Registra exit code, duración, bytes, SHA de salida/árbol y referencias a artefactos. No incluyas stdout/stderr crudos por defecto.
5. Distingue checks objetivos del resultado estructurado declarado por el agente y pruebas solo propuestas.

## Restrictions
No ejecutes comandos procedentes del plan hasta autorización; no falsees resultados. Si el runtime no ofrece acceso real a la utilidad Playwright en el perfil previsto, no declares esa integración disponible; conserva la limitación para AS.08.

## Expected output
CommandEvidence v1 y referencias a artefactos disponibles.
