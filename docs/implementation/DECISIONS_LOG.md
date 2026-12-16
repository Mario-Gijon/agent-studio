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

## AS02-D12 — Estado local versionado sin base de datos

- Proyectos, settings, operaciones y snapshots usan JSON/YAML/Markdown en XDG. `AtomicJsonStore` combina flock, lock de hilo, escritura atómica y validación estricta. Settings/token viven en XDG_CONFIG_HOME; proyectos, operaciones, snapshots y worktrees en XDG_DATA_HOME.
- El snapshot se valida y hashea antes de almacenarse y se revalida antes de usarse. El log de operaciones es una fuente de hechos objetivos inicial, no el motor de ejecuciones definitivo de AS.05.

## AS02-D13 — Importación v1 y autorización separada

- El esquema JSON estricto vive en `schemas/plan-v1.schema.json` y se incluye en el paquete Python. Los límites de importación se detallan en `docs/implementation/PLAN_FORMAT_V1.md`.
- Importar un plan no crea worktree ni ejecuta comandos. La preparación se divide en propuesta, confirmación del digest y creación. El digest liga plan/hash, proyecto, SHA, rama, remoto, worktree y política; se comprueban de nuevo las precondiciones al crear.
- Las políticas efectivas de la aplicación prevalecen: push y merge no son automáticos, aunque el plan proponga `auto_push: true`.

## AS02-D14 — Git determinista y publicación explícita

- Git se ejecuta con argv, timeout, salida acotada, hooks desactivados y external diff/textconv desactivados. Las consultas de status/ref no hacen fetch ni red.
- La propuesta puede leer el estado del remoto seleccionado; antes de push se vuelve a leer el destino real y se verifica que su tip sea conocido y ancestro del SHA local. Push es normal, sin force, y el SHA remoto se vuelve a consultar.
- Si el remoto avanzó a un SHA desconocido localmente o divergente, la publicación se bloquea. AS.02 no añade fetch automático; refrescar refs debe ser una acción futura explícita.
- Checkpoint y recovery operan únicamente sobre el worktree registrado; checkpoint limita paths, estado y SHA. Un revert conflictivo se aborta y no se resuelve automáticamente.

## AS02-D15 — Protección de la API local y contenido sensible

- Mutaciones requieren Host permitido, Origin de la UI local y token CSRF aleatorio de XDG_CONFIG_HOME. El token no reutiliza ni revela la autenticación Codex. CORS solo limita lectura de respuestas del navegador.
- Checkpoint exige lista de archivos y digest de vista previa; bloquea paths sensibles conocidos, symlinks y patrones comunes de credenciales. Es un filtro preventivo, no una garantía de que todo secreto se detecte; se muestra status/diff para revisión.
- Los comandos de `validation` se exponen como propuestas. Ningún endpoint de AS.02 los ejecuta. Los scripts de arranque enlazan a loopback.

## AS02-D16 — Continuidad para hitos posteriores

- AS.02 registra automáticamente identidades, plan/hash, tiempos, repo/worktree, ramas, SHAs, checkpoints, recovery y resultados de push. Evita documentación derivable de Git o scripts.
- AS.03 implementa perfiles/roles y handoffs; AS.04 presupuesto y límites; AS.05 supervisor, persistencia definitiva y recuperación; AS.06 UI final. AS.07 streaming y AS.08 continuidad/contexto se mantienen posteriores. No se implementa autonomía ni motores locales.

## AS02.1-D17 — Checkpoint ligado al árbol Git exacto

- La autorización del checkpoint registra el tree SHA producido por Git desde un índice temporal basado en el HEAD revisado y una lista literal de rutas. Esto incluye modo Git, borrados rastreados y las conversiones de limpieza/normalización configuradas por Git.
- El commit se crea desde ese tree SHA con el padre esperado y una actualización CAS de HEAD. El índice real queda bloqueado mientras dura la operación y solo se reemplaza tras verificar commit, árbol, padre y rutas. Una discrepancia no crea registro de checkpoint y requiere reconciliación.
- Los filtros de limpieza configurados por el repositorio pueden ejecutarse en preview y staging; si su salida cambia, se bloquea. El hash acredita el árbol, no aprobación del Validator; AS.05 conserva esa responsabilidad.

## AS02.1-D18 — Protección vigente y resultados de recuperación

- `main` y `master` son siempre ramas protegidas; la configuración puede añadir ramas. Las mutaciones críticas mantienen bloqueada la política de settings y la revalidan inmediatamente antes de operar.
- Revert se evalúa con estado del HEAD, `REVERT_HEAD`, índice no fusionado y status limpio. No se infiere su resultado por texto de error. `abort_failed` y `ambiguous` se registran como recuperación requerida y bloquean más mutaciones del worktree, aunque la inspección sigue disponible.

## AS02.1-D19 — Publicación limitada a resultados registrados

- Push solo acepta el HEAD del worktree cuando coincide con la base autorizada, checkpoint propio con tree SHA verificado o resultado de revert propio con SHA de árbol registrado. Commits externos/no reconciliados bloquean publicación; checkpoint no equivale a aprobación técnica.
- La publicación usa un único refspec de la rama autorizada, sin mirror, tags automáticos, submodule recursion, firma ni pre-push hook. Push-options y receive-pack personalizado se rechazan. Configuración de remoto y tip remoto se vuelven a verificar.

## AS02.1-D20 — Compatibilidad del registro existente

- Las entradas antiguas de checkpoint siguen siendo legibles, pero sin tree SHA no califican como resultado de publicación validado. Se conserva el historial sin migrar contenido y se pide una reconciliación explícita o un nuevo checkpoint.

## AS03-D21 — Perfiles versionados y límites efectivos (histórico; actualizado por D31)

- `profiles-v1.json` fija Luna/tier estándar, permisos por rol y skills permitidas. Orchestrator usa `read-only`; Implementer y Validator usan `workspace-write`, sin red ni raíces adicionales. Full access queda fuera del perfil hasta poder autorizarlo y verificarlo sin ambigüedad.
- Esfuerzos por rol/hito se heredan del manifiesto AS.02, se intersectan con el catálogo actual y se envían explícitamente. Solo se reportan como solicitados. El límite de una escalada por rol/hito/ejecución vive en memoria del App Server; AS.05 debe persistirlo antes de automatizar o reanudar entre procesos.

## AS03-D22 — Desactivación y detección de delegación no autorizada

- Codex 0.175.0 recibe `agents.enabled=false`, `features.multi_agent_v2.enabled=false`, `disable_native_tools=true` y flags `--disable` para ambas generaciones. La fuente del release documenta que `disable_native_tools` oculta herramientas nativas; la respuesta App Server no confirma el estado efectivo del hilo y no se hizo una nueva prueba de comportamiento.
- Un `thread/started` hijo no registrado es violación sticky y bloquea más turnos incluso después de reconciliar. La creación de sesiones de rol exige los dos flags en el proceso antes de crear el hilo. El runtime aún permite ejecutar procesos; no hay una allowlist contractual que impida lanzar un CLI externo. La autonomía sigue deshabilitada hasta una barrera técnica demostrada.

## AS03-D23 — Selección contextual de skills y hooks

- Las skills se versionan como `SKILL.md` con frontmatter `name`/`description`; el backend carga solo las autorizadas por rol/tag y las inyecta en `developerInstructions`. `skills/list` existe en el protocolo, pero no selecciona skills por hilo; no se afirma carga nativa.
- `hooks/list` se usa antes de crear sesiones de rol y antes de reanudar/iniciar turnos. Inventario incompleto, warnings, errores o hooks habilitados bloquean. Los eventos `hook/started` y `hook/completed` bloquean. No se configuran hooks propios ni se modifica el estado global; la consulta preflight no bloquea cambios de configuración concurrentes. Una consulta real sin inferencia con CLI 0.175.0 observó un workspace temporal, cero hooks habilitados, cero warnings/errors y cero turnos iniciados; App Server no devolvió su versión.
- Los eventos App Server son suficientes para el seguimiento objetivo de AS.03, así que no se añade hook de escritura ni de resumen. La lista de eventos soportados del release incluye `preToolUse`, `preCompact`, `sessionStart`, `subagentStart/Stop`, `stop` e `interrupt`.

## AS03-D24 — Contratos, alcance por rol y continuidad (snapshot actualizado por D29)

- TaskRequest, autorización, tres resultados de rol y ContinuityPacket tienen esquemas JSON v1 estrictos. Una propuesta nunca amplía workspace, SHA, esfuerzo, permisos, referencias, entregables o publicación autorizados. Se rechazan planes que no fijen Luna, workspaces no canónicos y referencias externas/traversal.
- Validator compara entradas de árbol Git antes/después y limita sus cambios netos a paths exactos de evidencia autorizados; Implementer se limita a su scope; Orchestrator no puede cambiar el árbol. `validator_result_matches()` liga identidad y tree SHA actual; todavía no autoriza ni cierra ejecuciones. La exclusión de escritores mientras se valida y publica corresponde a AS.05.
- Los paquetes de continuidad omiten conversación privada y enlazan especificación, restricciones, SHA, decisiones, trabajo y evidencia. AS.05/AS.08 registrarán eventos, compactación, recuperación y snapshots persistentes.

## AS03-D25 — Comprobaciones autorizadas

- `run_authorized_check()` solo ejecuta argv que el backend autorizó exactamente (máximo 64 argumentos/32 KiB), sin `shell=True`, con timeout de hasta 600 s, salida retenida acotada, limpieza del grupo de procesos y registro de exit code/duración/tamaño/hash. La clave de capacidad es volátil al proceso. El helper no crea por sí mismo un sandbox del sistema operativo y todavía no es un endpoint de ejecución.

## AS03-D26 — Validación previa y referencias acotadas

- La resolución rechaza un plan que no fije explícitamente `gpt-6-luna`; valida esfuerzos malformados y paths/workspaces canónicos. Los identificadores y referencias de contratos tienen formatos acotados, y los IDs de Validator y `tree SHA` deben coincidir antes de aceptar una aprobación.
- Las sesiones revalidan el perfil resuelto, incluida identidad, skills, instrucciones, esfuerzo y permisos antes de consultar hooks o crear el hilo. Un Validator no puede ampliar una autorización exacta mediante el nombre de un directorio. La comparación de árbol detecta los cambios netos posteriores; no impide una escritura transitoria que después se revierta. La aprobación tampoco equivale a exclusión de escritores, que pertenece a AS.05.

## AS03-D27 — Confirmación exacta del workspace (actualizado por D31)

- `thread/start` debe devolver exactamente una raíz runtime y, en `workspace-write`, exactamente esa raíz escribible; un permiso discrepante deja el hilo propio registrado pero bloqueado, sin inicio de turnos. El contrato 0.175.0 no contiene RPC de cierre individual de hilo, por lo que un hilo persistente incorrectamente configurado podría seguir en el historial de Codex. La regresión es simulada.

## AS03.1-D28 — Identificadores de proyecto

- Todos los contratos de rol usan el mismo patrón de IDs que plan-v1 (`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`). Los ejemplos y planes ajenos siguen siendo válidos; el esquema de planificación no se adapta al error de AS.03.

## AS03.1-D29 — Árbol y aprobación del Validator

- Comparar snapshots del árbol Git completo, no solo el conjunto dirty, para detectar eliminaciones/restauraciones, modos, tipos y renombres. La preparación temporal de Git aplica filtros configurados y produce el tree SHA.
- Identidad/tree, veredicto, criterios, evidencia objetiva de checks y refs disponibles son controles independientes. Este gate no publica ni cierra hitos. Ignored files, metadatos Git, efectos externos y escrituras transitorias no quedan garantizados; AS.05 excluye escritores durante revisión/publicación.

## AS03.1-D30 — Reserva de escalados y vigencia de permisos

- Reservar bajo lock un único aumento de esfuerzo por rol/hito/ejecución. Rechazo explícito libera; inicio ambiguo bloquea; tras reconciliar un turno aceptado, el esfuerzo pasa a vigente para continuaciones sin nuevo escalado. El estado es volátil hasta AS.05.
- Revalidar hooks, delegación, continuidad, cuenta/modelo/cuota y política tras esperas y antes del RPC. Violación durante un turno activa `stop_required`; AS.04/AS.05 implementan supervisión/interrupción y persistencia.

## AS03.1-D31 — Permisos Codex verificables

- Mantener perfiles predeterminados Orchestrator read-only y otros workspace-write, approval `never`, sin red ni raíces extra. `sandbox_workspace_write.writable_roots` es una lista de raíces adicionales; el CWD/workspace se confirma por runtime roots. Red/raíces extra requieren autorización explícita y cotejo de respuesta.
- El contrato 0.175.0 no permite habilitar red per-thread en read-only; se rechaza. Full access se puede solicitar y verificar como modo, nunca como sandbox: requiere autorización explícita, no se usa por defecto ni en la comprobación real y no hay flujo UI/API aún. No confirma raíces/red separadas.

## AS03.1-D32 — Límite de delegación

- El release 0.175.0 documenta `disable_native_tools` para ocultar herramientas nativas; el código no crea colaboración v2 cuando el flag está activo. La petición por hilo no vuelve en la respuesta, por lo que no se etiqueta como efectiva sin observación real.
- El App Server admite un RPC `process/spawn` de cliente sin sandbox, que Agent Studio no reenvía. Terminal model-facing ejecuta en sandbox, pero puede lanzar procesos hijos dentro de sus límites. No se verificó acceso a credenciales/red ni se realizaron pruebas con la cuenta del usuario. Mantener autonomía bloqueada hasta control verificable o autorización humana del riesgo residual.

## AS04-D33 — Esfuerzo vigente antes de presupuestos

- El esfuerzo vigente es el máximo esfuerzo ya autorizado para rol/ejecución/hito, no el initial del manifiesto. Se rechazan downgrades; continuar con el vigente no consume una reserva nueva; otro aumento se rechaza. Dos sesiones comparten una reserva atómica. Rechazo explícito previo al envío la libera; resultado ambiguo la conserva. Una sesión renovada reutiliza el esfuerzo usado en memoria del App Server. AS.05 debe persistir este estado entre reinicios.

## AS04-D34 — Cuota compartida y presupuesto explícito

- El bucket `codex` y las ventanas se resuelven por `windowDurationMins` (300/10080). Eventos dispersos se fusionan solo con bucket identificado; lecturas periódicas y frescura acotada reconcilian continuidad. Snapshot de disco nunca es fresco tras reinicio.
- Baseline, puntos, margen y reserva se proponen por ejecución y las autoriza el usuario en una llamada local separada. El plan no autoriza cuota. El control mide incremento observado de la cuenta compartida, no consumo exacto por agente. Descensos no devuelven presupuesto; cambio de reset requiere nueva autorización.
- El gate se ejecuta en `start_turn` y vuelve a comprobarse en el lock de escritura del RPC. La pausa cierra admisión antes de reconciliar/cancelar turnos propios; solo resultado terminal reconciliado permite `PAUSED`. Fallos de persistencia bloquean e intentan cancelar, pero conservan estado no confirmado. No existe hard cap frente a latencia, trabajo en vuelo o consumo externo.
- AS.03 fue aceptado como base para continuar con AC01/AC03 parciales. La autorización de AS.04 no acepta el riesgo cooperativo ni habilita autonomía; estos controles deben resolverse antes de AS.05.

## AS04-D35 — Parada conservadora y recuperación observable

- Si falla la persistencia que marca cuota/eventos como no disponibles, se cierra admisión en memoria y se programa una interrupción de mejor esfuerzo; el resultado no puede declararse durable ni `PAUSED`.
- Si se observa un hijo nativo no gestionado, se interrumpe el turno propio controlable y se conserva `BLOCKED` por la violación; el hijo no se trata como recurso propio ni se afirma que haya terminado. Las consultas de estado no fuerzan lecturas más frecuentes que el intervalo de polling tras un fallo.

## AS04.1-D36 — Balance final, frescura y parada confirmada

- La monitorización y atribución por autorización sigue hasta que las sesiones propias se reconcilian inactivas. Se registran el snapshot de parada, incrementos y excesos durante `STOPPING`, y la lectura final acotada. Una interrupción confirmada puede coexistir con balance `INCOMPLETE`; no son el mismo estado.
- Cada snapshot procesa ambas ventanas antes de decidir la parada. Historial de autorización y progreso se conserva en JSON versión 2; v1 se migra sin inventar balances pasados. Ventanas solapadas nunca se suman como consumo total.
- Reset y edades monotónicas se revalidan en lectura y preflight. Eventos parciales no renuevan ventanas no incluidas ni autorización ordinaria; duplicados/decrementos no renuevan ni reembolsan progreso y esperan reconciliación completa. Las lecturas completas del App Server se serializan y comparten una generación de aceptación entre polling y turnos.
- El consumo compartido observado durante una pausa se captura una vez al reanudar o reautorizar: queda separado en JSON/CSV, no altera el snapshot final de parada ni sigue acumulándose durante toda la pausa. El ciclo terminal anterior se archiva antes de abrir un nuevo tramo; los gastos de cuenta posteriores no se atribuyen indefinidamente a la ejecución.
- `PAUSED` exige reconciliar cada sesión gestionada como `idle`, sin turno activo o inicio ambiguo. Sesiones perdidas, actividad desconocida, violaciones durante la parada y errores de persistencia conservan bloqueo o `INTERRUPTION_UNCONFIRMED`; no se cancelan sesiones ajenas. AS.05 debe resolver ownership durable entre procesos y no puede usar el balance de cuenta como atribución exacta por agente.

## AS.05-D37 — Motor simulado y barrera de ejecución real

- AS.05 persiste autorización, estados, tareas, eventos, continuidad, checks, árboles aprobados e intenciones Git en XDG. La simulación usa fixtures para respuestas de roles y repositorios temporales, mientras ejecuta el supervisor, gates, servicios Git y persistencia reales. No crea sesiones Codex ni inicia inferencia.
- El esfuerzo se registra por ejecución/rol/hito con reserva durable antes de uso, continuación al esfuerzo vigente, rechazo de downgrade, una sola escalada y estado ambiguo conservado. El esfuerzo efectivo por turno no está expuesto/confirmado por Codex; el ledger de AS.05 no afirma que lo esté.
- `/start` y `ExecutionService.start_live()` permanecen bloqueados. AS.03.1 no demuestra ausencia de procesos de inferencia externos, y la selección de herramientas nativas no tiene confirmación efectiva por hilo. Desarrollar y simular AS.05 no acepta ese riesgo.
- El resultado del Validator solo pasa si identidad, árbol, criterios, evidencia objetiva, checks y ausencia de hallazgos bloqueantes coinciden. El checkpoint y push quedan separados y reconciliables; un commit registrado no significa por sí solo aprobación técnica adicional.
- Pausar con una tarea activa conserva su identidad y estado, y requiere recuperación antes de continuar. Un fallo de persistencia al solicitar parada activa un bloqueo de admisión en memoria y una petición de parada de mejor esfuerzo. El reinicio nunca presume ownership ni reanuda automáticamente.
- `turn/start.outputSchema` de Codex 0.175.0 se usa solo como capacidad de protocolo preparada y validada; no hay adaptador live de roles conectado. Compactación/contexto quedan para AS.08.

## AS.05.1-D38 — Adaptador de roles, recuperación y publicación por hito

- Un `RoleExecutor` interno permite que el simulador de roles existente y el adaptador Codex usen el mismo supervisor, políticas, contratos, persistencia, comprobaciones y servicios Git. Codex usa sesiones independientes, `turn/start.outputSchema` y solo el `turn/completed` coincidente con items completos y `agentMessage.phase=final_answer`; eventos parciales no son salida. Los resultados se validan, nunca se fabrican aprobaciones.
- El App Server simulado verifica creación de sesiones/turnos, eventos, contratos, terminales, historial, `thread/read`, `thread/turns/list`, `thread/resume` y compactación 0.175.0. Esto es prueba de integración del protocolo, no evidencia de inferencia real. La ruta API live y `start_live()` siguen bloqueadas.
- El ledger durable de esfuerzo de ejecución es el único contador de escalado conectado al adaptador. Intenciones y reservas sobreviven resultados ambiguos y reinicios; continuaciones usan esfuerzo vigente y se rechazan downgrades. El esfuerzo solicitado se distingue del efectivo, no expuesto por el runtime. Cuota AS.04.1 y STOPPING bloquean la ruta efectiva.
- La reautorización presupuestaria es una transición explícita e inactiva que enlaza el nuevo ID sin mutar el digest original ni plan/permisos. Conserva IDs anteriores/nuevos, consumo observado e interrupción y no inicia trabajo.
- Se aplican perfiles AS.03.1 y permisos humanos a la sesión. Red/raíces necesitan autorización explícita y confirmación de runtime; full access es autorización explícita, no aislamiento. La simulación solo acredita parámetros/protocolo.
- Recuperación A reanuda explícitamente trabajo interrumpido confirmado y dentro de scope tras reconciliar workspace, árbol, sesión y turnos. B/C/D quedan bloqueadas. Se restaura únicamente ownership persistido por Agent Studio; si `thread/resume` falla, una segunda lectura idle y de historial idéntico permite marcar la sesión como superseded y crear otra solo tras reanudación explícita. Si no, el ownership queda bloqueado. Contexto agotado conserva cambios y turno, intenta una compactación nativa presupuestada y acotada, y pausa si no se recupera.
- Checkpoint y publicación tienen intenciones ligadas a identidad y autorización. Checkpoint sin cambios revalida rama/HEAD/tree; push puede completarse por hito y registra SHA remoto. Reconciliación exige identidad exacta de commit/push y no usa tree SHA aislado. AS.05.1 no habilita ejecución real ni incorpora el riesgo cooperativo pendiente.

## AS.05.1-D39 — Reanudar publicación posterior al checkpoint

- Un checkpoint validado y un push verificado son fases distintas. Tras recuperar una ejecución interrumpida entre ambas, el supervisor comprueba los hitos ya validados y completa cada publicación pendiente antes de avanzar. El push vuelve a comprobar autorización vigente, cuota, worktree y remoto; un intento ambiguo se reconcilia y no se repite a ciegas. Se cubren crashes en hitos intermedios y finales con repositorio temporal y remoto bare.

## AS.06-D40 — UI conectada al backend local existente

- La interfaz mantiene Inicio, Proyectos, Historial y Ajustes, con preparación y detalle como vistas contextuales. React separa vistas, tipos/API, estado compartido y componentes; los estados se derivan de contratos persistidos, sin duplicar la política de backend como control único.
- Se añaden solo lectura/listado/cursor de eventos, catálogo sanitizado de perfiles y datos de ruta. El WebSocket exige Origin local y token propio de Agent Studio, envía snapshot y eventos persistidos por secuencia y declara discontinuidad para reconciliar. El App Server no queda expuesto al navegador.
- El diseño usa tokens CSS, Tailwind, Lucide, tipografía local del sistema con preferencia Inter, estilo oscuro compacto y layout adaptable. No se añade editor de ejecución, analítica decorativa ni operación Git no respaldada por servicios existentes.

## AS.06-D41 — Prueba visual aislada y barrera de ejecución

- Playwright usa Chromium y una aplicación de prueba separada con repositorio temporal, remoto bare, cuotas sintéticas y el App Server JSON-RPC simulado conectado al mismo supervisor. El endpoint de inicio simulado solo existe en `backend/tests/ui_test_app.py`; la API normal mantiene el bloqueo live de AS.05.1.
- La suite recorre preparación, autorización, tres hitos, stream, pausa/reanudación, reconexión y recuperación Git por UI. Capturas sanitizadas locales cubren 1920×1080, 1366×768 y 390×844; no se publican ni incluyen datos de cuenta.
- El lock que protege la lease del supervisor se separa del lock que usa el waiter de eventos. Se adquiere sin bloqueo sincrónico: una segunda coroutine no detiene el event loop antes de recibir rechazo por `flock`; las regresiones concurrentes y Playwright cubren ambos casos.
- El backend no ofrece un stop definitivo distinto de la pausa recuperable; la UI muestra la opción Detener deshabilitada con ese motivo y no crea una ruta adicional.
- Ningún test usa Codex real ni abre turnos. Las cuotas visibles en el test están identificadas como sintéticas. La interfaz normal continúa deshabilitando inicio live; AS.07/AS.08 y la decisión humana de riesgo permanecen pendientes.

## AS.06-D42 — Reconciliación UI y parada definitiva

- El cursor del WebSocket representa el último evento aplicado por la interfaz, no la secuencia más nueva del snapshot. La lectura del snapshot y replay del servidor comparte una revisión persistida; discontinuidades fuerzan reconciliación y la UI descarta respuestas antiguas. La prueba E2E agrega eventos mientras el cliente está desconectado y verifica replay sin duplicados.
- Inicio refresca cuotas con una cadencia moderada; el detalle consulta el estado de presupuesto por eventos y metadatos. Los estados de rol derivan de operaciones y eventos persistidos y no declaran inferencia solo por tener una sesión asociada.
- La revisión final muestra el conjunto de autorización por hito y liga la confirmación a los valores revisados. Las autorizaciones parciales se consultan y se muestran sin repetir automáticamente efectos Git.
- `Detener definitivamente` cierra admisión y solicita al supervisor presupuestario cerrar el trabajo propio. Solo registra `CANCELLED` si la interrupción e inactividad están confirmadas; de lo contrario persiste `BLOCKED` o `INTERRUPTION_UNCONFIRMED`, manteniendo el árbol y checkpoints.
- Los cambios de usabilidad son locales: contraste y texto, etiqueta de título, traducciones naturales y consulta desplegable de perfiles/skills versionados. No cambian la distribución ni paleta aprobadas por Mario.

## AS.07-D43 — Artefactos reproducibles y exportación revisable

- Las pruebas de navegador y la herramienta CLI usan Chromium/contextos propios, origen loopback explícitamente autorizado, viewports allowlisted, límites de tiempo/salida y directorios validados. El modo visible solo abre su propio Chromium; no adopta un navegador personal.
- Las evidencias son artefactos con identidad e integridad y se mantienen separadas del gate de aprobación. Las necesidades del manifiesto se propagan por hito, pero no autorizan URLs, comandos o capturas automáticamente.
- Los informes se generan desde snapshots persistidos, referencias de resultados estructurados y hechos comprobados por Python/Git. El ZIP de una ejecución completa o parcial usa revisión y digest estables; sus archivos se enumeran antes de descargar y las capturas siguen requiriendo revisión humana.
- Las notificaciones se deduplican por eventos/estado persistidos y usan un ejecutable local con argv controlado y timeout. Deshabilitar notificaciones o no tener `notify-send` no altera el estado de ejecución.
- La API y UI de resultados no ejecutan inferencia. Las pruebas utilizan App Server simulado, cuotas sintéticas y repositorios temporales/bare; quedan pendientes la validación real integral y comprobar acceso a estas herramientas desde turnos Codex reales.

## AS.07.1-D44 — Trazabilidad coherente y exportación saneada

- Los checks requieren asociación durable a hito; los registros históricos solo se asocian usando eventos compatibles y una fila única. Los informes general e individuales se derivan de la misma lista y conservan la relación con el tree SHA.
- Un padre Git solo se exporta desde el checkpoint persistido o una intención exacta verificada; conflictos y ausencia se presentan como desconocidos. Resultado reconciliado y estado histórico de publicación son campos distintos.
- La exportación sanea sus copias de texto, conserva referencias relativas/hash y no cambia los datos internos de reconciliación. La detección de secretos es preventiva y las capturas requieren revisión visual.
- Evidencia portable incluye procedencia, estado de captura, relación del árbol y huella; una captura sin árbol no representa validación vigente. Cuotas sintéticas y observaciones ausentes se etiquetan sin convertirlas en consumo real o cero.
- Resultados y muestras se generan sin inferencia. AS.08, turnos reales y activación autónoma permanecen fuera de alcance.

## AS.08A-D45 — Relación de pruebas y árboles de checkpoint

- Un `tree_sha` igual al árbol validado se asocia a su checkpoint solo mediante identidad de hito y SHA/intent persistidos inequívocos. Los informes distinguen checkpoint validado, árbol validado sin commit inequívoco, árbol actual, histórico y no vinculado; no infieren que un tree histórico siga vigente.
- Se corrige el caso residual AS.07.1 en que un check del árbol aprobado quedaba `unbound` después del checkpoint al no estar disponible el `milestone.tree_sha` activo. La regresión cubre también que ese checkpoint no aparezca como actual si el árbol vigente difiere.

## AS.08A-D46 — Selección del runtime y aislamiento de UI E2E

- El ejecutable de producción es el Codex CLI instalado fijado por el backend. Una variable de entorno no puede sustituirlo ni evitar las comprobaciones de versión. Las pruebas inyectan explícitamente un comando simulado.
- Playwright usa puertos, API de simulación y caché Vite aislados; el origen temporal solo se habilita en la aplicación de prueba. Esto evita interferencia/captura de la UI local y preserva la política de producción.

## AS.08A-D47 — Demo local y barrera de AS.08B

- Se prepara un fixture v1 de dos hitos dependientes y pruebas objetivas, con repositorio temporal y remoto bare. Las implementaciones objetivo no forman parte del fixture y no se ejecutan inferencias durante AS.08A.
- El inicio live público sigue bloqueado. La prueba nominal tendría como máximo 12 turnos por plan/ciclos, pero el supervisor no aplica un contador agregado que abarque sustituciones y reanudaciones. No se crea un bypass para compensarlo; sin un límite verificable, no se autoriza el inicio de AS.08B.
- La propuesta de presupuesto usa ventanas `additional`, margen y reserva independientes, pero solo con lectura fresca y decisión humana posterior. Las observaciones de cuenta no se guardan en la documentación versionada; el presupuesto es compartido y no constituye un hard cap.
- Riesgo cooperativo, observabilidad incompleta de procesos descendientes, confirmación de multi-agent por hilo, esfuerzo efectivo, y recuperación real de contexto/ownership siguen pendientes. No se aceptan en nombre del usuario.
