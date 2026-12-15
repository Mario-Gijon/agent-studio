# Estado de implementación

**Hito:** AS.01 — Infraestructura e integración con Codex

**Estado:** incompleto; la infraestructura está lista, pero AS01-AC04 sigue pendiente por falta de evidencia de delegación nativa controlable.

**Rama:** `feat/agent-studio-mvp`

**Base:** `main` en `57e76faac39aa8a558fd037e9de107f8f814c421`

**Plan aprobado:** `docs/planning/agent-studio-mvp/` (sin cambios)

## Hecho

- Estructura inicial, reglas permanentes, README, lockfiles, entorno Python aislado y scripts reproducibles.
- Backend FastAPI local, transporte JSON-RPC asíncrono y adaptador para Codex App Server 0.175.0.
- Diagnóstico real de conexión, autenticación sanitizada, GPT-6 Luna y cuotas de cinco horas y semanal.
- Panel React/TypeScript/Vite con estados de carga y error y datos del backend real.
- Pruebas simuladas de protocolo, política y sanitización.
- Arranque conjunto verificado; comprobación básica con Playwright ejecutada con Chromium del sistema.
- Evidencia experimental de sesión efímera, Luna, tier estándar, `never`, sandbox `workspaceWrite`, escritura autorizada e `interrupt` aceptado.

## Pendiente y criterio de parada

- La prueba real no identificó un hilo hijo mediante `thread/started` con `parentThreadId` igual al hilo raíz. No se demostró una delegación nativa, la configuración efectiva del perfil/esfuerzo hijo ni la cancelación propagada a descendientes.
- AS01-AC04 queda **incompleto** y AS.01 no debe declararse terminado. No iniciar AS.02 hasta completar la revisión externa y recibir autorización.
- La alternativa compatible recomendada está registrada en `DECISIONS_LOG.md`: conservar Codex como runtime de ejecución y añadir, cuando el alcance aprobado lo permita, supervisión directa del backend para cada hilo de trabajo, con modelo, esfuerzo y cancelación explícitos. No construir ahora un motor genérico de agentes.

## Entorno comprobado

- Codex CLI/App Server: `0.175.0`.
- Python: `3.14.10`, aislado en `backend/.venv/`; las dependencias seleccionadas instalaron y pasaron las pruebas.
- Node: `26.15.0`, npm `11.21.3`. El plan indicaba Node `22.22.3`; esta diferencia queda documentada. El frontend declara y comprobó compatibilidad dentro del rango `>=22.12 <27`.
- Vite ocupó `5174` porque `5173` ya estaba en uso. El proceso de Agent Studio se cerró al terminar la comprobación.

## Validación automatizada

`./scripts/check.sh` ejecuta las pruebas backend, Ruff, typecheck, oxlint, build Vite y `git diff --check`. Última ejecución: 16 pruebas backend pasadas; Ruff, typecheck, oxlint y build correctos. Repetir `git diff --cached --check` después de preparar los archivos para commit.

## Continuación segura

1. Leer primero `AGENTS.md`, `docs/planning/agent-studio-mvp/` y `docs/implementation/AS.01.md`.
2. Confirmar que se sigue en `feat/agent-studio-mvp` y que no hay cambios ajenos.
3. Mantener el estado de AS.01 incompleto en el criterio indicado; no habilitar ejecución autónoma.
4. No modificar la planificación aprobada ni comenzar AS.02 antes de la revisión externa.
