# AS.08A — Auditoría, correcciones y preparación

## Alcance y resultado

AS.08A se realizó en `feat/agent-studio-mvp`, desde el SHA revisado `3536a8e7bc242905f68132e59c394f3945ddc0bb`. `main` permanece en `57e76faac39aa8a558fd037e9de107f8f814c421`. La fase no inició sesiones ni turnos Codex reales. AS.08B y AS.09 no se iniciaron.

La revisión se centró en el contrato instalado de Codex, el adaptador y el supervisor existentes, autorización y cuotas, ownership/recuperación, permisos, validación Git, API/WebSocket, resultados exportados y sus pruebas. Se reutilizó el flujo de ejecución existente; la API live general sigue bloqueada.

## Defectos corregidos

1. **AS07.1: árbol de pruebas del checkpoint.** El exportador solo comparaba el tree SHA de una prueba con `milestone.tree_sha`. Tras el checkpoint ese campo puede estar ausente o representar otro estado; por eso una prueba del tree validado se exportaba como `unbound`. Ahora resuelve la relación mediante el SHA y tree SHA validados del hito o una intención de checkpoint exacta y única. La relación queda como `validated_checkpoint` o `validated_tree`, nunca como árbol actual si el árbol vigente difiere. Se añadieron regresiones para ambos casos.
2. **Selección del runtime por entorno.** `CODEX_APP_SERVER_COMMAND` podía sustituir el ejecutable Codex instalado mediante una variable ambiental, eludiendo el chequeo normal de versión/identidad del protocolo. Producción usa ahora el comando fijo del runtime instalado; las pruebas inyectan explícitamente sus procesos simulados en el constructor. Se añadió una regresión.
3. **Aislamiento de Playwright.** El E2E usaba el puerto 5174 de la aplicación activa y podía bloquear su caché Vite o capturar datos del diagnóstico real. El servidor E2E ahora usa puerto configurable validado, API temporal 8001 y caché Vite propia. El origen adicional se permite solo en el módulo de API de pruebas. El fixture de captura apunta al entorno simulado. No se alteró la política CORS de producción ni el proceso activo.

## Runtime, roles y razonamiento

La versión instalada observada es Codex CLI/App Server `0.175.0`; los supuestos se contrastan con los esquemas locales generados para esa versión. JSON-RPC opera por stdio mediante un proceso iniciado por Agent Studio, y las solicitudes del supervisor usan el adaptador `CodexRoleExecutor`. `thread/start`, `thread/read`, `turn/start` con `outputSchema`, eventos terminales, cancelación y reconciliación se ejercitan mediante el App Server simulado. La lectura de `thread/read` permite inspeccionar hilos recuperables según el contrato, pero no demuestra que un hilo sobreviva a cualquier reinicio o política de retención.

El mismo supervisor determina una sesión independiente por rol, tarea e hito. Orchestrator propone una tarea acotada; Implementer escribe dentro del ámbito autorizado; Validator recibe la especificación/criterios originales, árbol y resultados objetivos, no la conversación privada del Implementer. Python valida identidad, cambios, checks y referencias. El veredicto no se fabrica en Python. Los ciclos de corrección tienen un límite autorizado y el supervisor es quien decide las transiciones.

El modelo solicitado es `gpt-6-luna`, tier estándar y esfuerzo explícito por turno. El runtime no expone confirmación verificable del esfuerzo efectivo; se conserva como desconocido salvo que el protocolo lo confirme. La disponibilidad de Luna y esfuerzos es metadato de lectura, no una prueba de inferencia.

La petición de desactivar herramientas nativas multiagente se configura según el contrato, pero el App Server no devuelve confirmación efectiva por hilo. No se afirma que la política haya sido aplicada efectivamente por cada proceso.

## Seguridad, permisos y recuperación

- La barrera de ejecución live sigue cerrada: `POST /api/v1/executions/{id}/start` devuelve 423 y `ExecutionService.start_live()` falla de forma dura. No se añadió endpoint, variable, script ni vía interna de bypass.
- Los perfiles conservan sandbox Codex existente; permisos de red y raíces adicionales requieren autorización explícita y están desactivados en la propuesta de demo. `danger-full-access` no es aislamiento y no se propone.
- Un worktree limita el árbol Git administrado, pero no equivale a un sandbox de procesos. No se puede observar completamente el trabajo de procesos descendientes ni impedir toda invocación cooperativa de otro cliente Codex con los controles del MVP. No se probaron credenciales personales ni se leyó configuración de autenticación.
- No se modificó configuración global, otros proyectos ni sesiones ajenas. El comando de runtime no pasa por shell. La API y WebSocket conservan loopback, Host/Origin, token local y protección de mutaciones.
- Las intenciones de sesión/turno y Git persisten; la recuperación reconcilia estados propios y deja ambiguos bloqueados. No adopta sesiones ajenas, no infiere finalización por desaparición, no reanuda automáticamente y no cancela procesos desconocidos. La lease del supervisor excluye instancias concurrentes que compartan el almacenamiento.
- El esfuerzo se reserva en el ledger antes del turno efectivo y el gate de cuota ocurre en la ruta real de `turn/start`; hay reautorización manual y no renovación automática. Las lecturas son compartidas por cuenta: no atribuyen consumo exacto por rol y no son un hard cap ante latencia, trabajo en curso o consumo externo.
- La compactación/renovación de contexto está limitada por operaciones del contrato y evidencia persistida. Su correlación integral con turnos reales, eventos terminales y recuperación continúa pendiente de AS.08B; la simulación no acredita el comportamiento real.

## Validación Git y exportación

Las pruebas existentes ejercitan identidad del worktree, árbol aprobado, intents de checkpoint/publicación y reconciliación exacta; no se relajaron. La corrección residual de AS.07.1 usa únicamente relaciones persistidas y verificables. Una coincidencia de tree SHA sin identidad suficiente no se presenta como checkpoint inequívoco.

La API normal de inicio no permite inferencia. Las pruebas E2E se ejecutan en procesos y puertos propios con cuotas sintéticas, repositorio temporal y App Server simulado; cuatro pruebas Playwright pasaron. No se capturó la UI de diagnóstico real ni se guardaron datos de cuenta.

## Repositorio de demostración

El fixture versionado está en `tests/fixtures/as08-demo/`. `scripts/prepare-as08-demo.sh` genera en `/tmp` un repositorio local descartable, remoto bare local, rama dedicada y ZIP del plan. En la preparación de esta fase:

- Rama: `feat/as08-demo-task-list`
- SHA base: `c537bac5340275b5ec61ae95ebdf9c23828036af`
- Plan v1: dos hitos dependientes; ZIP pasó `unzip -t`.
- El proyecto solo contiene README y pruebas de aceptación estándar; `task_core.py`, `task_store.py` y `task_cli.py` están ausentes para que se implementen durante una autorización posterior.
- Los comandos de aceptación son tests del plan, no comandos ejecutados al importar. No usan red ni dependencias externas.

La configuración propuesta está en [AS.08-TEST-PLAN.md](AS.08-TEST-PLAN.md). Es una propuesta, no una autorización. El flujo live de Agent Studio sigue bloqueado y la ruta experimental no puede iniciarse en esta fase.

## Cuota observada y propuesta

Se consultaron únicamente metadatos de lectura, sin iniciar inferencia. La última observación fue de 2026-12-16 22:04 UTC, fresca al consultarse y con uso ordinario permitido; el balance de cinco horas no tenía margen para la reserva propuesta. Los valores del estado de cuenta no se guardan en este documento ni en el repositorio. La ventana corta debe volver a consultarse después de su reset y justo antes de cualquier autorización humana.

La propuesta condicional por ventana es: modo `additional`, máximo autorizado observado de **8 puntos porcentuales**, margen preventivo **3 pp**, umbral de parada observado **+5 pp** y reserva mínima restante de **15 pp** (cinco horas) y **70 pp** (semanal). La política actual requiere que el balance inicial exceda reserva más margen; para esos valores, el balance inicial debe ser superior a 18% en cinco horas y 73% semanal. La lectura reciente no satisfacía el requisito de cinco horas. Los porcentajes de cuota de la cuenta no se incluyen en documentación versionada. No proponer `all`, renovación automática ni créditos adicionales de pago.

Propuesta de ejecución: dos hitos dependientes, como máximo un ciclo de corrección por hito, tres perfiles independientes y **12 inicios de turno como máximo nominal** (seis por hito si ambos requieren una corrección). El supervisor limita tareas y correcciones por plan, pero no tiene un contador agregado de inicios que también cubra sustituciones/reanudaciones. Por ello, 12 no es actualmente un límite mecánico: hasta que se disponga de un control verificable, AS.08B no debe iniciar turnos. Cualquier inicio ambiguo, cuota obsoleta/insuficiente, reset durante el hito, parada no confirmada, pérdida de ownership, falta de progreso o necesidad de exceder el límite propuesta exige detener y solicitar decisión humana. El límite presupuestario sigue siendo observacional, no exacto.

## Pruebas y estado de criterios

- `./scripts/check.sh`: exit 0; **275 pytest** (1 warning de deprecación de `starlette.testclient`), Ruff, TypeScript, **2 Vitest**, build Vite y ambos diff checks. Oxlint sin errores; emitió tres warnings no fatales de hooks/fast refresh en `App.tsx`, `AppState.tsx` y `ExecutionDetailView.tsx`, no modificados en AS.08A.
- `npm --prefix frontend run test:e2e` con `AGENT_STUDIO_E2E_UI_PORT=5189`: **4/4 Playwright Chromium** pasaron, incluido flujo supervisado simulado, evidencia browser, rechazo de origen no autorizado y Chromium visible propio. La prueba completó en 1m30s. API/UI de E2E usaron puertos 8001/5189 y se cerraron al acabar.
- Capturas simuladas inspeccionadas en 1920×1080, 1366×768 y 390×844: sin overflow horizontal; quedan en `/tmp/agent-studio-as08a-evidence/`. No se incluyeron en Git.
- Plan ZIP temporal: `unzip -t` correcto. `http://127.0.0.1:8000/health` y `http://127.0.0.1:5174/` respondieron HTTP 200 al finalizar. 5173 permaneció sin tocar.

La prueba E2E completa y las tres comprobaciones de la herramienta de evidencia pasaron contra API/servidor aislados; la desconexión probó el flujo de simulación. La implementación ausente no se considera aprobada ni se ejecutan ahora sus tests de aceptación.

| Criterio original | Evidencia de AS.08A | Estado |
|---|---|---|
| AS08-AC01 | Suite completa y regresiones, sujeto al resultado final del chequeo; auditoría sin debilitar tests. | Parcial en A; el cierre del hito también requiere revisar riesgos pendientes. |
| AS08-AC02 | No hay ejecución real multi-hito. | Pendiente íntegro de AS.08B; simulaciones no cuentan como cumplimiento. |
| AS08-AC03 | Recuperación, cuotas y Git probados mediante suite/simulación; no mediante inferencia real. | Parcial; falta demostración real autorizada. |
| AS08-AC04 | UI Playwright, entorno aislado y exportaciones previas sintéticas trazables. | Parcial; falta artefacto de la ejecución real AS.08B y su revisión. |
| AS08-AC05 | Se preservaron `main`, proyectos personales, configuración y servicios ajenos; demo solo temporal/local. | Evidencia de A; vuelve a evaluarse en B antes de cerrar el criterio. |

**Turnos experimentales reales nuevos: 0.** No se acepta ningún riesgo cooperativo en nombre de Mario. Recomendación: no autorizar todavía AS.08B; revisar el límite agregado de turnos, resolver o aceptar explícitamente los riesgos cooperativos/procesos externos, y obtener una lectura fresca de cuotas después del reset antes de aprobar presupuesto y condiciones.
