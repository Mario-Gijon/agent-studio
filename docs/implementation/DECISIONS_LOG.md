# Registro de decisiones de implementación

Este registro conserva las decisiones de AS.01 sin reescribir la planificación aprobada.

Las decisiones D07–D10 documentan la continuación AS.01.1 y sustituyen donde se indique las decisiones iniciales de AS.01.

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
- En la primera implementación se configuró multi-agent v2 y defaults de hijos; la revisión no confirmó un hilo hijo ni valores efectivos. AS.01.1 sustituyó esa configuración por la desactivación solicitada en flags de proceso y config de hilo (D08).

## AS01-D05 — Límite de profundidad y decisión de orquestación

- En el contrato 0.175.0, `agents.max_depth` corresponde a v1 y se ignora en v2. Por eso no se incluye como si fuera un control efectivo. La descripción del perfil y las instrucciones al modelo no son una garantía técnica de profundidad.
- La configuración v2 permite fijar límites de concurrencia por sesión; no establece aquí un límite de profundidad verificable. `multiAgentMode` está deprecado/ignorado y no se usa como método de habilitación.
- La recomendación inicial era supervisar hilos hijos. AS.01.1 la concreta como sesiones independientes creadas por Agent Studio, sin depender de delegación nativa; ver D07. No implementa motor autónomo.
- Referencias fijadas a la versión instalada: [configuración de agentes 0.175.0](https://github.com/openai/codex/blob/rust-v0.175.0/codex-rs/config/src/config_toml.rs) y [configuración de funciones 0.175.0](https://github.com/openai/codex/blob/rust-v0.175.0/codex-rs/features/src/feature_configs.rs).

## AS01-D06 — Verificación visual sin dependencia nueva

- Playwright se ejecutó temporalmente mediante `npm exec` con el Chromium existente en `/usr/bin/chromium`. No se añadió Playwright al lockfile ni al runtime.
- El primer arranque señaló que el navegador incluido con la versión temporal de Playwright no estaba instalado; se resolvió usando Chromium del sistema. Se añadió el icono SVG explícito al HTML al detectar una solicitud implícita de `/favicon.ico` durante la revisión.

## AS01.1-D07 — Sesiones independientes supervisadas

- Codex App Server permanece como runtime. Agent Studio crea hilos separados por agente/rol, cada uno con identidad local, `threadId`, workspace, modelo, esfuerzo y permisos explícitos. El backend controla concurrencia por hilo y un máximo global inicial de dos turnos, además de atribución, cancelación y reconciliación; Python se reserva las operaciones deterministas.
- Esta alternativa deja fuera el motor autónomo y la comunicación final Orchestrator-Implementer-Validator. Cada proceso solo actúa sobre hilos registrados por él; resume/interrupt/read/suscripción de IDs ajenos se rechazan.

## AS01.1-D08 — Desactivación nativa y bloqueo de autonomía

- El App Server propio recibe `--disable multi_agent_v2 --disable multi_agent`; `thread/start` solicita `features.multi_agent_v2.enabled=false`. Con las mismas flags, `codex features list` mostró ambas funciones desactivadas. No se toca configuración global.
- Codex no devuelve la configuración efectiva del hilo y no se probó el comportamiento del modelo. La evidencia distingue solicitud, evaluación del CLI y comportamiento no probado. No habilitar autonomía hasta confirmar que no puede iniciarse trabajo nativo fuera del registro supervisado.
- `allowProviderModelFallback=false` se solicita en `thread/start`; `thread/resume` no expone ese parámetro. El modelo se vuelve a seleccionar y validar en resume; el fallback efectivo no se confirma por separado.

## AS01.1-D09 — Integridad y reconciliación

- Las colas conservan límites de memoria. El overflow invalida de forma observable el stream/transporte afectado y bloquea la continuidad hasta reconciliar con estado Codex; nunca descarta silenciosamente el evento más antiguo.
- Solicitudes entrantes tienen concurrencia y timeout acotados, fallan de forma segura sin manejador y no bloquean el lector. Eventos globales de cuenta/cuota no se mezclan con eventos de hilo.
- Codex 0.175.0 rechaza `thread/read(includeTurns=true)` en hilos efímeros. Para ellos se usa evento terminal con `turnId` exacto y estado de hilo (`idle`) como confirmación de no actividad; para timeout sin evento/ID reconciliable se bloquea, nunca se repite automáticamente el turno.

## AS01.1-D10 — Continuidad y trazabilidad

- El estado de ejecución debe ser independiente del contexto del modelo; fallos de contexto son incidentes recuperables cuando sea posible. Aprovechar compactación nativa compatible, reanudar con continuidad si es seguro y crear otra sesión con contexto relevante si no lo es. La desaparición de una sesión no completa un hito.
- El backend debe registrar hechos objetivos de eventos, estados, respuestas de herramientas, Git y scripts. Los agentes registran solo decisiones, problemas, soluciones y contexto técnico no derivable. Evitar informes duplicados y llamadas de inferencia para status/documentación determinista.
- Relación: AS.03 implementa roles y handoffs; AS.04 presupuesto, persistencia y recuperación de interrupciones; AS.05 supervisor; AS.07 UI/streaming; AS.08 continuidad, compactación y recuperación. El esquema local 0.175.0 expone `thread/tokenUsage/updated` y items `context_compaction`; AS.01.1 solo registra esta capacidad futura.

## AS01.1-D11 — Plaza de concurrencia ligada a una operación

- Cada plaza del semáforo pertenece a un token único de `turn/start`, transferido al registro del turno cuando se conoce su `turnId`. Solo ese token puede liberar la plaza; historiales, eventos terminales antiguos/duplicados y consultas sobre otros turnos no liberan plazas posteriores.
- La cancelación local durante `turn/start` se trata como resultado ambiguo: conserva el token, reconcilia el estado con el contrato Codex y bloquea nuevos turnos si no puede identificar el resultado. Una cancelación no libera la plaza por sí sola.
- La regresión simulada cubre historial/reconciliación con un turno histórico completado mientras otro sigue activo, evento terminal antiguo duplicado, interrupción del turno histórico y cancelación de coroutine durante inicio.
