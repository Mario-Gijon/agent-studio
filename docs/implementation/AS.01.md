# AS.01 — Informe técnico

**Resultado: INCOMPLETO.** La infraestructura y las lecturas reales están listas. AS01-AC04 sigue pendiente porque no se demostró una delegación nativa identificable y controlable. La rama se conserva para revisión; no se inicia AS.02.

## 1. Identidad y entorno

- Repositorio: `Mario-Gijon/agent-studio`.
- Rama de trabajo: `feat/agent-studio-mvp`; `main` no se modificó.
- SHA base de `main`: `57e76faac39aa8a558fd037e9de107f8f814c421`.
- Commit separado de planificación: `551fccf` (`docs: add approved MVP planning`).
- Planificación original conservada bajo `docs/planning/agent-studio-mvp/`; sin cambios retroactivos.
- Codex CLI y App Server: `0.175.0`.
- Python `3.14.10`; `uv 0.13.12`; dependencias aisladas en `backend/.venv/`.
- Node `26.15.0`; npm `11.21.3`. El objetivo documentado era Node `22.22.3`; se comprobó el frontend con la versión presente, dentro del rango declarado por el proyecto. Es una desviación pendiente de normalizar en otra sesión.
- Vite seleccionó `127.0.0.1:5174` al encontrar el puerto `5173` ocupado. Los servicios propios se cerraron al acabar; no se terminaron procesos preexistentes.

## 2. Infraestructura y arquitectura

```text
frontend/  React + TypeScript + Vite
    │ proxy local /api y /health
    ▼
backend/   FastAPI en 127.0.0.1:8000
    │ servicio de diagnóstico / adaptador de dominio
    ▼
CodexAppServer ── JSON-RPC asíncrono por stdio ── proceso propio de Codex
```

- `backend/src/agent_studio/codex/rpc.py`: proceso hijo, handshake del transporte, IDs correlacionados, respuestas intercaladas, notificaciones, solicitudes entrantes, timeout, desconexión y cierre controlado.
- `backend/src/agent_studio/codex/app_server.py`: adaptador de dominio con versión fijada, lectura de cuenta/catálogo/cuotas, sesiones, turnos, eventos y política por hilo.
- `backend/src/agent_studio/codex/service.py`: conversión a respuestas sanitizadas.
- `backend/src/agent_studio/api.py`: `/health`, `/api/v1/codex/status`, `/api/v1/codex/models` y `/api/v1/codex/quotas`.
- `frontend/src/`: panel oscuro morado/gris/blanco con estados reales, carga, error y actualización manual. No es la UI final de AS.06.
- `.gitignore`, `AGENTS.md`, lockfiles y scripts `scripts/dev.sh` / `scripts/check.sh` completan el arranque y mantenimiento.

El backend inicia solo su proceso App Server stdio, valida CLI `0.175.0` y no se conecta a otras sesiones. La API enlaza a loopback. Las lecturas de cuenta, modelos y cuotas no llaman `turn/start`; no hay API key, Fast, proveedor adicional ni cambio de configuración global.

## 3. API de diagnóstico

| Ruta | Resultado | Origen Codex |
|---|---|---|
| `GET /health` | Salud del backend | Ninguno |
| `GET /api/v1/codex/status` | Conexión, versiones y estado/proveedor/plan sanitizados | `account/read` |
| `GET /api/v1/codex/models` | GPT-6 Luna, disponibilidad, esfuerzo permitido y metadatos de catálogo | `model/list` |
| `GET /api/v1/codex/quotas` | Permiso de uso ordinario, ventanas de cinco horas/semanal, porcentajes y reinicios | `account/rateLimits/read` |

No se guardaron identificadores de cuenta, emails, credenciales, payloads de autenticación ni porcentajes personales en Git o en este informe.

## 4. Integración real con Codex

La capa interna implementa handshake y consultas, `thread/start`, `thread/resume`, `turn/start`, `turn/interrupt`, `thread/read` y suscripciones de eventos. Los parámetros usan los esquemas v2 generados localmente para Codex 0.175.0. El transporte acepta la omisión de `jsonrpc` que usa realmente esta versión.

Los hilos nuevos fijan Luna y `allowProviderModelFallback: false`; los hilos reanudados seleccionan Luna explícitamente y deben devolverlo para superar la validación. El contrato de `thread/resume` 0.175.0 no incluye un parámetro de fallback. Ambas operaciones fijan tier, aprobación, sandbox y workspace raíz. Los turnos fijan esfuerzo y `serviceTierForTurn: "default"` (estándar). Una creación efímera sin turno confirmó `gpt-6-luna`, tier `default`, `approvalPolicy: "never"` y sandbox `workspaceWrite`. La respuesta de `turn/start` devuelve el turno, pero no confirma de forma separada el esfuerzo efectivo o tier del turno; esos valores se registran como solicitados, no confirmados.

No se exponen operaciones de ejecución desde el navegador en AS.01.

## 5. Capacidades nativas y evidencia

| Capacidad | Estado | Evidencia o límite |
|---|---|---|
| App Server, ChatGPT autenticado, Luna visible y cuota ordinaria | **Verificada** | Lecturas reales de diagnóstico; ambos periodos estuvieron presentes y el uso ordinario estaba permitido. Los valores concretos se excluyen del informe. |
| Luna no predeterminado y tier estándar | **Verificada** | El catálogo indicó que Luna no era el predeterminado; `thread/start` devolvió Luna y `serviceTier: default`. `turn/start` solicita tier estándar. |
| Inicio de sesión efímera | **Verificada** | `thread/start` con `ephemeral: true`, en repositorios temporales. |
| Escritura dentro del workspace sin confirmación rutinaria | **Verificada para el hilo raíz** | `root-authorized.txt` apareció con el contenido esperado bajo `workspace-write` y `approvalPolicy: never`. No prueba aislamiento frente a instrucciones del modelo fuera del sandbox. |
| Interrumpir hilo raíz | **Verificada parcialmente** | `turn/interrupt` fue aceptado en la ejecución de baja y alta razón. No se confirmó el estado terminal mediante `thread/read`. |
| Delegación nativa v2 a un hijo | **No verificada** | Con esfuerzo `low`, el archivo asignado al hijo apareció, pero no se identificó un evento `thread/started` cuyo `parentThreadId` fuese el hilo raíz; no puede atribuirse el archivo a un hijo. Con esfuerzo `high`, tampoco hubo hilo hijo ni archivo delegado. No se repitió con `xhigh`/`ultra`. |
| Perfil y esfuerzo efectivos del hijo | **Pendiente** | La configuración por hilo fija defaults del hijo y declara el perfil `implementer`, pero no se observó un hijo que permitiera comprobar los valores efectivos. |
| Limitar profundidad en multi-agent v2 | **No soportado por el ajuste examinado** | En 0.175.0 `agents.max_depth` es de v1 e ignorado por v2. Una descripción de rol no es un límite técnico. |
| Concurrencia nativa por sesión | **Documentada/configurada, no probada en ejecución** | Se pasa `features.multi_agent_v2.max_concurrent_threads_per_session: 2`; no se observó un hijo real para verificar el efecto. |
| Cancelación de un hijo activo al interrumpir raíz | **Pendiente** | No se observó un hijo activo; no se afirma propagación de cancelación. |
| Aislamiento de eventos entre sesiones raíz | **Verificado con servidor simulado** | Prueba automatizada: cada suscripción solo recibe eventos de su raíz. No se probaron dos sesiones reales concurrentes. |
| Cierre propio y limpieza del repositorio de prueba | **Verificada** | El proceso App Server de cada prueba se cerró y el repositorio temporal se eliminó. No se detectaron procesos Codex de prueba persistentes. |

Las pruebas experimentales con inferencia se hicieron en repositorios `git` temporales, con autorización `never`, sandbox `workspace-write`, modelo explícito Luna y cuota ordinaria permitida. Una precondición local errónea en una comprobación intermedia detuvo la prueba antes de iniciar un turno. No se agotó la cuota ni se hizo benchmark.

Detalle de los intentos: un primer turno de esfuerzo bajo no produjo archivos/eventos confirmables y la petición de interrupción respondió que ya no había un turno activo; se descarta como evidencia. La prueba de bajo esfuerzo posterior dejó el archivo raíz correcto y también apareció el archivo asignado al hijo, pero no se identificó un `thread/started` con `parentThreadId` raíz, así que la autoría del segundo archivo es ambigua. La prueba final de esfuerzo alto dejó el archivo raíz correcto, no mostró hilo/archivo hijo y aceptó la interrupción raíz. Todos los hilos eran efímeros y se cerraron junto con su proceso.

### Decisión recomendada

**Híbrida y supervisada.** El App Server sigue siendo el runtime y transporte de Codex, pero la aplicación debería supervisar cada hilo delegado desde el backend: validar modelo/esfuerzo y permisos, mantener su identidad y cancelar explícitamente cada hijo. El límite de profundidad de v2 no quedó técnicamente garantizado y la delegación solicitada no se observó. Esta alternativa está contemplada por `ARCHITECTURE.md`; no se desarrolla un motor de orquestación en AS.01.

## 6. Pruebas y comprobaciones

Comandos de desarrollo:

```bash
uv sync --project backend --extra dev --locked
npm --prefix frontend ci
./scripts/dev.sh
```

Comprobaciones reproducibles:

```bash
./scripts/check.sh
uv run --project backend --extra dev pytest -c backend/pyproject.toml backend/tests
uv run --project backend --extra dev ruff check backend/src backend/tests
npm --prefix frontend run typecheck
npm --prefix frontend run lint
npm --prefix frontend run build
git diff --check
```

Resultados registrados:

- Backend: **16 pruebas pasadas** con App Server simulado, incluida la sanitización.
- Ruff: limpio.
- TypeScript typecheck: correcto.
- oxlint: correcto.
- Vite build: correcto.
- Arranque conjunto: correcto; `/health` y rutas de diagnóstico respondieron con HTTP correcto y conexión real.
- Playwright temporal `1.66.0` + `/usr/bin/chromium`: backend, Codex, autenticación, Luna, ambas cuotas y fechas de reinicio visibles; sin errores de navegador ni respuestas HTTP fallidas. No se añadió Playwright al proyecto.
- `git diff --check`: ejecutar de nuevo después de la documentación y antes del commit.

Las pruebas simuladas cubren handshake, concurrencia/respuestas intercaladas, notificaciones, solicitudes entrantes, error RPC, JSON malformado, timeout, desconexión, cierre del proceso propio, aislamiento de suscripciones y sanitización. Ninguna consume cuota de inferencia.

## 7. Limitaciones, riesgos y pendientes

1. No habilitar ejecución autónoma mientras no se pueda identificar y detener cada hilo delegado.
2. No afirmar límites de profundidad efectivos en multi-agent v2.
3. La prueba no confirma el esfuerzo ni tier efectivo del turno; solo que se enviaron explícitamente según el contrato.
4. Alinear Node con `22.22.3` en el entorno de desarrollo futuro; no se cambió el Node global.
5. AS.01 queda incompleto por AS01-AC04; la revisión externa decidirá si la evidencia pendiente se atiende dentro de AS.01 o mediante cambio aprobado.

## 8. Cobertura de criterios de aceptación

| Criterio | Estado | Motivo |
|---|---|---|
| AS01-AC01 | **Cumplido** | Frontend/backend arrancan con comandos reproducibles; `/health` y conexión real tienen estados claros. |
| AS01-AC02 | **Cumplido** | Lecturas reales de ChatGPT Plus, Luna, cuota de cinco horas y semanal; respuesta sanitizada y consultas sin turnos. |
| AS01-AC03 | **Cumplido** | Transporte probado con servidor simulado para los casos requeridos. |
| AS01-AC04 | **Incompleto** | Sesión, escritura raíz e interrupción se probaron; no se demostró delegación nativa ni cancelación de descendientes. No se habilita autonomía. |
| AS01-AC05 | **Cumplido con limitación** | Recomendación híbrida documentada según evidencia y alternativa autorizada en la arquitectura. |
| AS01-AC06 | **Cumplido** | Backend, typecheck, lint, build, Playwright básico y revisión `diff --check` ejecutados; sin datos de cuenta en los archivos destinados al repositorio. |

## 9. Estado Git y publicación

La planificación se conserva en `551fccf`; los commits de implementación y la coincidencia del SHA local/remoto de `feat/agent-studio-mvp` se detallan en la entrega de esta sesión. `main` permanece en la base aprobada y no recibe cambios.
