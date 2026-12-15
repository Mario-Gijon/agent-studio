# AS.03 — Agentes, skills y hooks

**Estado:** implementado en la rama autorizada; revisión externa pendiente. AS.01 y AS.02 quedan aceptados según el SHA revisado `1959eab00fdd1c7d362b6f59a24a4ab422bcbc74`. No habilita autonomía ni inicia AS.04.

## Configuración de roles

- `backend/src/agent_studio/agents/data/profiles-v1.json` fija Luna, tier `default`, las skills permitidas y los perfiles: Orchestrator `read-only`; Implementer y Validator `workspace-write`; todos con `approvalPolicy=never`. Las políticas de usuario solo pueden restringir este perfil. Full access, red y raíces adicionales están deshabilitados.
- Las instrucciones breves de cada rol están en `agents/data/roles/`. Las tareas estructuradas distinguen una propuesta de la autorización efectiva que debe validar el backend.
- `resolve_live_profile()` consulta el catálogo del App Server y resuelve los overrides del hito sobre los valores por defecto. Solo admite esfuerzos `low`, `medium`, `high`, `xhigh` que estén disponibles. El adaptador envía el esfuerzo explícito y la escalada requiere motivo y se limita a una por rol, hito y ejecución mientras viva el proceso. La API no expone el esfuerzo efectivo; nunca se etiqueta como confirmado. AS.05 debe persistir el límite entre reinicios.
- `create_agent_session()` revalida identidad, instrucciones, skills, esfuerzo y permisos del perfil antes de consultar hooks o crear el hilo, y registra `sessionId`, `threadId`, rol, tarea, workspace y perfil. Las sesiones nuevas y sus reanudaciones solicitan `gpt-6-luna`, tier estándar, sin fallback en `thread/start`, sandbox explícito y desactivación de herramientas multiagente. La respuesta del servidor confirma modelo, tier, workspace y sandbox; no confirma instrucciones, esfuerzo efectivo ni configuración de multi-agent por hilo.
- Si `thread/start` devuelve workspace/escrituras extra o una política distinta, el hilo queda registrado con política no confirmada, sin turnos, y no se puede reanudar. El esquema local 0.175.0 no ofrece un método `thread/close`; un hilo persistente que el servidor haya creado con política incorrecta podría seguir en el historial de Codex aunque el proceso App Server propio se cierre. Esta rama de fallo está simulada, no se ha provocado con una sesión real.

## Delegación, permisos y hooks

Para Codex 0.175.0, el esquema local de App Server admite `config` en `thread/start` y `thread/resume`, y el código etiquetado de Codex describe `features.multi_agent_v2.disable_native_tools` como ocultar herramientas nativas multiagente. Agent Studio combina ese valor con `features.multi_agent_v2.enabled=false`, `agents.enabled=false` y los flags de proceso `--disable multi_agent_v2 --disable multi_agent`. La evidencia anterior de AS.01.1 confirmó que `codex features list` veía ambas funciones desactivadas; la respuesta del hilo no devuelve su estado y no se hizo una nueva prueba de comportamiento. Por ello, estos valores son **solicitados**, no confirmación efectiva del hilo.

El adaptador bloquea el turno al detectar un `thread/started` hijo no registrado y conserva ese bloqueo después de reconciliar. La creación de una sesión de rol falla antes de crear el hilo si al proceso App Server propio le faltan los dos flags de desactivación. El sandbox `workspace-write` confirma sin red y limita las raíces escribibles según la respuesta del servidor, pero permite ejecutar procesos. No hay allowlist de herramientas en el contrato usado que impida que un proceso dentro de la sesión intente lanzar otro CLI; ese proceso no necesariamente produciría un evento del App Server propio. Un worktree tampoco es un sandbox. **La delegación externa no supervisada no está técnicamente descartada y sigue bloqueando la autonomía y AS.05.** No se hizo una prueba de inferencia para intentar provocarla.

Los esquemas 0.175.0 incluyen `hooks/list`, `hook/started`, `hook/completed` y eventos como `preToolUse`, `preCompact`, `sessionStart`, `subagentStart`, `subagentStop`, `stop` e `interrupt`. El adaptador lista hooks para el workspace antes de iniciar una sesión de rol y vuelve a comprobarlos antes de reanudar o iniciar cada turno. Una respuesta incompleta, un error, una advertencia, un hook habilitado o cualquiera de los eventos `hook/started`/`hook/completed` bloquean el rol; el bloqueo es persistente durante la vida de la sesión. No instala ni activa hooks, ni modifica configuración global. La comprobación previa reduce el riesgo de ejecutar hooks de usuario/proyecto, pero no bloquea cambios concurrentes de configuración entre inventario y arranque.

La referencia de Codex a `SKILL.md` admite skills y el App Server ofrece `skills/list`, pero no hay selector de skill por hilo/turno. Agent Studio carga solamente las skills permitidas y elegidas por tags de tarea, valida su frontmatter, les calcula SHA-256 y añade su contenido a `developerInstructions`. Esto confirma el contenido **solicitado** en el JSON enviado, no que Codex exponga esas skills como herramientas nativas. Las trece skills versionadas viven en `backend/src/agent_studio/agents/data/skills/`; cada una tiene disparadores, procedimiento, restricciones y salida.

No se implementan hooks propios: los eventos nativos ya cubren observación de ciclo de vida y los controles deterministas no necesitan ejecuciones extra. Para impedir ejecución externa haría falta un control compatible y verificable; no se sustituye por una instrucción textual.

## Contratos, continuidad y herramientas

- Los esquemas JSON v1 describen perfiles, autorización de tarea, TaskRequest, resultados Implementer/Validator/Orchestrator y ContinuityPacket. Los modelos Python rechazan campos desconocidos, roles no admitidos, recursión, modelo/esfuerzo/permisos incompatibles, referencias fuera de autorización y publicación.
- Handoffs contienen únicamente objetivo, criterios, restricciones, SHA/workspace y referencias; no aceptan la conversación privada como campo. Implementer y Validator usan hilos independientes; el Validator recibe criterios originales y hallazgos concretos, no el razonamiento del Implementer.
- Validator ofrece `APPROVED`, `CHANGES_REQUIRED`, `BLOCKED` e `INCOMPLETE`. Los hallazgos incluyen criterio, severidad, pasos, esperado/observado y evidencia. `snapshot_worktree()` usa el árbol Git efectivo —incluidos modos y filtros—; `compare_role_scope()` bloquea cambios netos fuera del alcance. Orchestrator no puede cambiar el árbol; Implementer queda limitado a sus rutas autorizadas; Validator solo a rutas exactas de evidencia autorizadas. `validator_result_matches()` comprueba identidad y `tree SHA` actual antes de considerar vigente un resultado; el supervisor aún no consume estos contratos ni cierra hitos. La exclusión de escritores mientras corre la comprobación corresponde a AS.05.
- `run_authorized_check()` solo ejecuta argv exacto emitido por el autorizador backend, sin shell, con timeout, salida acotada, limpieza del grupo de procesos y hashes de salida; no persiste stdout/stderr. La autorización es un token HMAC de vida de proceso y no es una política del sistema operativo. `check_deliverables()` rechaza traversal y symlinks.
- La captura automática persistente de eventos, uso de contexto, compactación y estado de recuperación corresponde a AS.05/AS.08. El protocolo local expone `thread/tokenUsage/updated` y elementos `contextCompaction` que podrán alimentar esa continuidad sin pedir resúmenes derivados al modelo.

## Verificación y límites

La evidencia nueva de perfiles, límites, hooks activos, eventos de hijos/hooks, contratos, aislamiento de sesiones, árbol Git y utilidades es **simulada**. Se hizo una única consulta real sin inferencia: con CLI `0.175.0`, `hooks/list` devolvió una entrada correspondiente al workspace temporal solicitado, cero hooks habilitados, cero warnings/errors y no se inició ningún turno. El App Server no devolvió versión propia en esa respuesta. No se guardó ni publica la ruta del workspace. Se reutiliza como evidencia **real previa** de AS.01/AS.01.1 la autenticación ChatGPT, Luna, tier estándar solicitado/confirmado por sesión, dos sesiones independientes, eventos atribuidos y cancelación; no se repitieron turnos. En AS.03 se iniciaron **cero turnos reales** y no se realizó inferencia.

| Criterio | Resultado | Evidencia |
| --- | --- | --- |
| AS03-AC01 | **Parcial** | Los tres perfiles, la consulta del catálogo y los límites se prueban con simulador; AS.01 aporta evidencia real previa de Luna y sesiones genéricas. AS.03 no abrió una sesión de rol real ni el protocolo confirma el esfuerzo efectivo; persiste el riesgo de proceso externo. |
| AS03-AC02 | **Cumplido** | Sesiones/contextos separados y handoff mínimo tipado; perfil y asociación de tarea probados con App Server simulado, junto a evidencia real previa de sesiones independientes. |
| AS03-AC03 | **Parcial** | `read-only` y `workspace-write`, sin elevación automática; la respuesta del servidor confirma sandbox. No se ofrece full access/red/raíces y no se ha probado una sesión real de rol con `read-only`. Validator write scope se detecta después, no se aísla a nivel del sistema operativo. |
| AS03-AC04 | **Cumplido** | Trece skills validadas, selección contextual, scripts de comprobación probados y políticas de hook con regresiones; no se instala hook ni se implementan aún herramientas Playwright de AS.07. |
| AS03-AC05 | **Cumplido** | Cuatro veredictos, hallazgos reproducibles y comparación Git por tree SHA; regresión temporal confirma rechazo de modificaciones no autorizadas. |
| AS03-AC06 | **Cumplido** | Suite completa, Ruff, frontend, build y diff checks; sin cambios globales ni inferencia real. |

**Recomendación:** mantener AS.03 bajo revisión y autonomía bloqueada. Antes de AS.05 hay que demostrar un control técnico para procesos/agentes externos o conservar una alternativa supervisada que impida iniciar la autonomía; persistir escaladas, exclusión de escritores y resultados corresponde a AS.05.

## Reproducir

```bash
uv run --project backend --extra dev python backend/scripts/export_agent_schemas.py
uv run --project backend --extra dev pytest -c backend/pyproject.toml backend/tests
uv run --project backend --extra dev ruff check backend/src backend/tests
uv build --project backend --wheel --out-dir /tmp/agent-studio-wheel
./scripts/check.sh
git diff --check
git diff --cached --check
```

Contratos locales examinados con `codex app-server generate-json-schema --experimental --out <directorio-temporal>` bajo CLI 0.175.0. Fuentes oficiales de esa etiqueta: [configuración de agentes/features](https://github.com/openai/codex/blob/rust-v0.175.0/codex-rs/config/src/config_toml.rs), [resolución de herramientas multiagente](https://github.com/openai/codex/blob/rust-v0.175.0/codex-rs/core/src/spec_plan.rs), [configuración de hooks](https://github.com/openai/codex/blob/rust-v0.175.0/codex-rs/config/src/hook_config.rs). La consulta real focalizada de `hooks/list` no implica uso de inferencia; su resultado está resumido arriba.
