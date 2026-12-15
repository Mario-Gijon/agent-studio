# Registro de decisiones de implementación

Este registro conserva las decisiones de AS.01 sin reescribir la planificación aprobada.

## AS01-D01 — Runtime y dependencias aisladas

- Backend: Python `3.14.10`, FastAPI y `uv`, con `backend/pyproject.toml` y `backend/uv.lock`; el entorno vive en `backend/.venv/`.
- Frontend: React, TypeScript y Vite, con `frontend/package-lock.json`.
- Python 3.14.10 se comprobó directamente; las dependencias se instalaron y usaron en esa versión. No se cambió Python global ni se instalaron dependencias globales.
- El entorno indicado por la planificación usa Node `22.22.3`. La sesión de implementación tenía Node `26.15.0` y npm `11.21.3`; Vite, typecheck y build funcionaron. Es una desviación registrada, no una actualización del plan.

## AS01-D02 — Contrato Codex fijado a 0.175.0

- La aplicación inicia su propio `codex app-server --listen stdio://`, valida que el CLI sea `0.175.0`, completa `initialize`/`initialized` y cierra únicamente el proceso que creó.
- El transporte admite la forma real del App Server observado: mensajes con `id`/`method`/`params` y sin campo `jsonrpc`. Si dicho campo aparece, valida que sea `2.0`. No se añade el campo por cuenta propia.
- Las solicitudes se correlacionan por id; el lector continuo separa respuestas, notificaciones y solicitudes entrantes. `stderr` se drena aparte y los payloads crudos no se registran.
- Se usaron los esquemas generados localmente por Codex CLI 0.175.0 en `/tmp/agent-studio-codex-0.175.0`; no se copiaron al repositorio. La regeneración documentada es `codex app-server generate-json-schema --experimental --out <directorio-temporal>`.

## AS01-D03 — Autenticación, API local y diagnóstico

- Se reutiliza la sesión ChatGPT local de Codex; no hay API keys, proveedores externos ni modificación de configuración global.
- FastAPI escucha en `127.0.0.1`; permite hosts locales conocidos y la UI accede al backend mediante el proxy de Vite.
- Los endpoints de cuenta, catálogo y cuotas solo llaman `account/read`, `model/list` y `account/rateLimits/read`. No inician turnos. Las respuestas reducen autenticación a estado/proveedor/plan, catálogo a GPT-6 Luna y cuotas a las dos ventanas requeridas y sus reinicios.
- Esfuerzos que expone Agent Studio: `low`, `medium`, `high`, `xhigh`. La salida filtra valores superiores que aparezcan en el catálogo, como `max`/`ultra`.
- El panel es solo diagnóstico. El navegador no tiene endpoint de ejecución arbitraria de turnos.

## AS01-D04 — Política explícita de sesión

- El adaptador selecciona `gpt-6-luna`, envía `allowProviderModelFallback: false` solo al iniciar el hilo (el contrato de `thread/resume` 0.175.0 no tiene ese parámetro), selecciona tier estándar al iniciar/reanudar, solicita `serviceTierForTurn: "default"` por turno y valida modelo, aprobación y sandbox en la respuesta del hilo.
- La escritura de la prueba se limitó a un repositorio efímero con `sandbox: "workspace-write"` y `approvalPolicy: "never"`. No se concedió acceso fuera de ese directorio.
- Una creación efímera sin turno confirmó en la respuesta modelo Luna, tier `default`, `approvalPolicy: "never"` y sandbox `workspaceWrite`. Las pruebas de inferencia confirmaron el modelo/aprobación del hilo. El contrato de `turn/start` devuelve el turno, pero no confirma de forma independiente el esfuerzo efectivo ni el tier; el informe distingue solicitud de confirmación.
- La política nativa por hilo configura multi-agent v2, modelo hijo Luna, esfuerzo hijo `low`, concurrencia máxima configurada en `2`, oculta overrides de modelo/esfuerzo y define un perfil `implementer` acotado. La prueba no confirmó que Codex crease un hilo hijo ni que aplicase esos valores a un subagente.

## AS01-D05 — Límite de profundidad y decisión de orquestación

- En el contrato 0.175.0, `agents.max_depth` corresponde a v1 y se ignora en v2. Por eso no se incluye como si fuera un control efectivo. La descripción del perfil y las instrucciones al modelo no son una garantía técnica de profundidad.
- La configuración v2 permite fijar límites de concurrencia por sesión; no establece aquí un límite de profundidad verificable. `multiAgentMode` está deprecado/ignorado y no se usa como método de habilitación.
- **Recomendación: híbrida y supervisada.** Mantener App Server/Codex como runtime y usar el backend como frontera de supervisión para los hilos hijos: validar modelo/esfuerzo/permisos, identificar cada hilo y poder cancelarlo explícitamente. Esta es la alternativa mínima descrita por `ARCHITECTURE.md`; AS.01 no implementa ese motor ni habilita autonomía.
- Referencias fijadas a la versión instalada: [configuración de agentes 0.175.0](https://github.com/openai/codex/blob/rust-v0.175.0/codex-rs/config/src/config_toml.rs) y [configuración de funciones 0.175.0](https://github.com/openai/codex/blob/rust-v0.175.0/codex-rs/features/src/feature_configs.rs).

## AS01-D06 — Verificación visual sin dependencia nueva

- Playwright se ejecutó temporalmente mediante `npm exec` con el Chromium existente en `/usr/bin/chromium`. No se añadió Playwright al lockfile ni al runtime.
- El primer arranque señaló que el navegador incluido con la versión temporal de Playwright no estaba instalado; se resolvió usando Chromium del sistema. Se añadió el icono SVG explícito al HTML al detectar una solicitud implícita de `/favicon.ico` durante la revisión.
