# AS.03 — Agentes, skills y hooks

**Estado:** infraestructura implementada y ajustada en AS.03.1; revisión externa pendiente. AS.01 y AS.02 quedan aceptados. No habilita autonomía ni inicia AS.04.

## Configuración de roles

- `backend/src/agent_studio/agents/data/profiles-v1.json` fija Luna, tier `default`, las skills permitidas y los perfiles predeterminados: Orchestrator `read-only`; Implementer y Validator `workspace-write`; todos con `approvalPolicy=never`. Red y raíces extra requieren autorización explícita. Full access solo se puede solicitar con autorización explícita y no es el predeterminado; no existe todavía un flujo UI de autorización para usarlo.
- Las instrucciones breves de cada rol están en `agents/data/roles/`. Las tareas estructuradas distinguen una propuesta de la autorización efectiva que debe validar el backend.
- `resolve_live_profile()` consulta el catálogo del App Server y resuelve los overrides del hito sobre los valores por defecto. Solo admite esfuerzos `low`, `medium`, `high`, `xhigh` que estén disponibles. El adaptador envía el esfuerzo explícito y la escalada requiere motivo y se limita a una por rol, hito y ejecución mientras viva el proceso. La API no expone el esfuerzo efectivo; nunca se etiqueta como confirmado. AS.05 debe persistir el límite entre reinicios.
- `create_agent_session()` revalida identidad, instrucciones, skills, esfuerzo y permisos antes de consultar hooks o crear el hilo; registra `sessionId`, `threadId`, rol, tarea, workspace y perfil. Las sesiones nuevas y reanudaciones solicitan Luna, tier estándar, sin fallback, permisos explícitos y desactivación de herramientas multiagente. La respuesta confirma modelo, tier, workspace, aprobación y sandbox; no confirma instrucciones, esfuerzo efectivo ni configuración multiagente por hilo.
- Si `thread/start` devuelve workspace/escrituras extra o una política distinta, el hilo queda registrado con política no confirmada, sin turnos, y no se puede reanudar. El esquema local 0.175.0 no ofrece un método `thread/close`; un hilo persistente que el servidor haya creado con política incorrecta podría seguir en el historial de Codex aunque el proceso App Server propio se cierre. Esta rama de fallo está simulada, no se ha provocado con una sesión real.

## Delegación, permisos y hooks

Para Codex 0.175.0, el esquema local de App Server admite `config` en `thread/start` y `thread/resume`, y el código etiquetado de Codex describe `features.multi_agent_v2.disable_native_tools` como ocultar herramientas nativas multiagente. Agent Studio combina ese valor con `features.multi_agent_v2.enabled=false`, `agents.enabled=false` y los flags de proceso `--disable multi_agent_v2 --disable multi_agent`. La evidencia anterior de AS.01.1 confirmó que `codex features list` veía ambas funciones desactivadas; la respuesta del hilo no devuelve su estado y no se hizo una nueva prueba de comportamiento. Por ello, estos valores son **solicitados**, no confirmación efectiva del hilo.

El adaptador bloquea el turno al detectar un `thread/started` hijo no registrado y conserva ese bloqueo tras reconciliar. La creación de sesión exige flags de desactivación en el proceso propio. `workspace-write` confirma sin red y con las raíces solicitadas, pero permite ejecutar procesos. No hay allowlist contractual que impida que una herramienta de terminal lance otro CLI; no se verificó si ese proceso podría acceder a autenticación o inferencia desde cada perfil. Un worktree tampoco es un sandbox. **La delegación externa no supervisada no está técnicamente descartada y sigue bloqueando la autonomía.** No se hicieron turnos para intentar provocarla.

Los esquemas 0.175.0 incluyen `hooks/list`, `hook/started`, `hook/completed` y eventos como `preToolUse`, `preCompact`, `sessionStart`, `subagentStart`, `subagentStop`, `stop` e `interrupt`. El adaptador lista hooks para el workspace antes de iniciar una sesión de rol y vuelve a comprobarlos antes de reanudar o iniciar cada turno. Una respuesta incompleta, un error, una advertencia, un hook habilitado o cualquiera de los eventos `hook/started`/`hook/completed` bloquean el rol; el bloqueo es persistente durante la vida de la sesión. No instala ni activa hooks, ni modifica configuración global. La comprobación previa reduce el riesgo de ejecutar hooks de usuario/proyecto, pero no bloquea cambios concurrentes de configuración entre inventario y arranque.

La referencia de Codex a `SKILL.md` admite skills y el App Server ofrece `skills/list`, pero no hay selector de skill por hilo/turno. Agent Studio carga solamente las skills permitidas y elegidas por tags de tarea, valida su frontmatter, les calcula SHA-256 y añade su contenido a `developerInstructions`. Esto confirma el contenido **solicitado** en el JSON enviado, no que Codex exponga esas skills como herramientas nativas. Las trece skills versionadas viven en `backend/src/agent_studio/agents/data/skills/`; cada una tiene disparadores, procedimiento, restricciones y salida.

No se implementan hooks propios: los eventos nativos ya cubren observación de ciclo de vida y los controles deterministas no necesitan ejecuciones extra. Para impedir ejecución externa haría falta un control compatible y verificable; no se sustituye por una instrucción textual.

## Contratos, continuidad y herramientas

- Los esquemas JSON v1 describen perfiles, autorización de tarea, TaskRequest, resultados Implementer/Validator/Orchestrator y ContinuityPacket. Los modelos Python rechazan campos desconocidos, roles no admitidos, recursión, modelo/esfuerzo/permisos incompatibles, referencias fuera de autorización y publicación.
- Handoffs contienen únicamente objetivo, criterios, restricciones, SHA/workspace y referencias; no aceptan la conversación privada como campo. Implementer y Validator usan hilos independientes; el Validator recibe criterios originales y hallazgos concretos, no el razonamiento del Implementer.
- Validator ofrece `APPROVED`, `CHANGES_REQUIRED`, `BLOCKED` e `INCOMPLETE`. `snapshot_worktree()` compara el árbol Git completo, incluidos modo, tipo y ausencias; `compare_role_scope()` verifica cambios netos. `validator_result_matches()` solo comprueba identidad y tree SHA. `assess_validator_approval()` evalúa por separado veredicto, criterios, pruebas registradas por backend, referencias conocidas y hallazgos bloqueantes; no autoriza publicación ni cierra hitos. La exclusión de escritores corresponde a AS.05. Los límites de la instantánea se detallan en AS.03.1.
- `run_authorized_check()` solo ejecuta argv exacto emitido por el autorizador backend, sin shell, con timeout, salida acotada, limpieza del grupo de procesos y hashes de salida; no persiste stdout/stderr. La autorización es un token HMAC de vida de proceso y no es una política del sistema operativo. `check_deliverables()` rechaza traversal y symlinks.
- La captura automática persistente de eventos, uso de contexto, compactación y estado de recuperación corresponde a AS.05/AS.08. El protocolo local expone `thread/tokenUsage/updated` y elementos `contextCompaction` que podrán alimentar esa continuidad sin pedir resúmenes derivados al modelo.

## Verificación y límites

Las regresiones de contrato, snapshots, aprobación, concurrencia de escalado y políticas son **simuladas**. En AS.03.1 se hicieron consultas reales sin inferencia y se crearon tres sesiones efímeras de rol: las respuestas confirmaron identidad, Luna, tier estándar, workspace, `approvalPolicy=never` y sandbox; `hooks/list` devolvió inventario vacío sin avisos/errores. La respuesta no confirma instrucciones, esfuerzo efectivo ni desactivación multiagente. No se publicó información de cuenta/cuota ni rutas/IDs. Se iniciaron **cero turnos reales**. Ver niveles de evidencia y criterios actualizados en [AS.03.1.md](AS.03.1.md).

| Criterio | Resultado | Evidencia |
| --- | --- | --- |
| AS03-AC01 | **Parcial** | Metadatos reales confirman tres sesiones de rol y configuración de Luna/tier; el protocolo no expone esfuerzo efectivo ni configuración multiagente. El backend solicita el esfuerzo explícito y conserva alternativa supervisada, pero no se iniciaron turnos de rol. Persiste el riesgo de proceso externo. |
| AS03-AC02 | **Cumplido con límite** | Identidades/workspaces independientes reales y handoff mínimo tipado con pruebas; no se ejecutó interacción de roles por inferencia. |
| AS03-AC03 | **Parcial** | `read-only` y `workspace-write`, `approvalPolicy=never`, sin red/raíces por defecto; los tres sandbox fueron confirmados por protocolo. Red/raíces explícitas y full access solo son perfiles internos autorizables; no se habilitan por defecto ni se probaron en sesiones reales. El alcance del Validator es post-run, no aislamiento del SO. |
| AS03-AC04 | **Cumplido** | Trece skills validadas, selección contextual, scripts de comprobación probados y políticas de hook con regresiones; no se instala hook ni se implementan aún herramientas Playwright de AS.07. |
| AS03-AC05 | **Cumplido** | Cuatro veredictos, hallazgos reproducibles y comparación Git por tree SHA; regresión temporal confirma rechazo de modificaciones no autorizadas. |
| AS03-AC06 | **Cumplido** | `./scripts/check.sh` y las comprobaciones finales pasaron; detalles en [AS.03.1.md](AS.03.1.md). |

**Recomendación:** revisión externa pendiente; autonomía bloqueada hasta resolver el control de delegación externa o aceptar explícitamente una política supervisada de menor alcance.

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
