# AS.01.1 — Consolidación del runtime supervisado

**Resultado: completado para revisión externa, con autonomía bloqueada.** Se cerraron las carencias del runtime y se comprobó el control directo de dos sesiones independientes. No se desarrolló orquestación ni se avanzó a AS.02.

### Corrección posterior a la revisión

Antes de comenzar AS.02 se corrigió la asignación del límite de concurrencia: cada plaza queda asociada al token de una solicitud de turno, y se transfiere al turno exacto al registrar su ID. La consulta/reconciliación de historial, un evento terminal antiguo/duplicado o una interrupción de un turno histórico no puede liberar la plaza de un turno posterior. La cancelación local durante `turn/start` mantiene el token y fuerza reconciliación; no libera trabajo potencialmente activo. Hay regresiones focalizadas en `test_codex_policy.py`.

## Base y estrategia

- Rama: `feat/agent-studio-mvp`; SHA revisado: `7836e4c451c911e179f95f3c72ab4419b3fdf12b`.
- Codex CLI/App Server `0.175.0`, Python `3.14.10`; `main` permanece intacta.
- Estrategia: App Server sigue ejecutando Codex; Agent Studio crea y supervisa sesiones independientes con workspace, identidad, permisos, modelo y esfuerzo explícitos. El backend controla turnos, eventos, cancelación y reconciliación. No hay motor autónomo ni comunicación definitiva entre roles.

## Cambios principales

- `rpc.py`: conexión disponible solo mientras proceso y lector stdout estén sanos; fallos despiertan solicitudes pendientes. La cola de notificaciones no descarta eventos silenciosamente: el desbordamiento invalida el transporte. Solicitudes entrantes se atienden en tareas acotadas (máximo 8, timeout 5 s), el lector sigue procesando respuestas/notificaciones y el cierre cancela esas tareas. Sin manejador explícito, las solicitudes se rechazan con `-32601`.
- `events.py` y `app_server.py`: streams acotados invalidan su continuidad al desbordarse y requieren reconciliación. Cuenta/cuotas van por el stream global; eventos de sesión solo se atribuyen por `threadId` exacto. Los eventos tempranos se mantienen en buffers acotados para cubrir la carrera de registro; IDs desconocidos no se asignan por aproximación. Un error de dispatcher hace que la conexión se considere no disponible.
- El registro en memoria asocia `session_id` local, `threadId`, rol, workspace autorizado, aprobación, sandbox y turnos propios. Reanudar, leer, interrumpir y suscribirse exige ownership en el proceso actual. Un bloqueo por sesión y semáforo global (máximo inicial de dos turnos) limitan ejecución concurrente; el slot solo se libera con terminal/reconciliación, y se retiene ante inicio ambiguo. Cerrar solo termina el App Server creado por esta instancia.
- Cada inicio de turno relee autenticación ChatGPT, permiso de uso ordinario, ventanas de cuota de 5 h/semanal, catálogo Luna y esfuerzo permitido. Si la lectura no es favorable, no envía `turn/start`. Selecciona Luna y tier estándar explícitamente; el esfuerzo solicitado se distingue del efectivo, que el contrato no confirma por turno.
- Timeout o desconexión durante `turn/start` deja el resultado ambiguo, conserva la operación pendiente y bloquea reintentos hasta reconciliar. En hilos efímeros Codex 0.175.0 rechaza `thread/read(includeTurns=true)`: el adaptador omite ese parámetro, correlaciona el evento terminal por `turnId` y contrasta el estado del hilo. Una interrupción solo se confirma con el evento terminal del turno objetivo y estado real `idle`; de otro modo queda sin confirmar y exige reconciliación.

## Delegación nativa: solicitado, confirmado y probado

| Nivel | Evidencia |
|---|---|
| Solicitado | App Server propio arranca con `--disable multi_agent_v2 --disable multi_agent`; `thread/start` también solicita `features.multi_agent_v2.enabled=false`. `thread/start` envía `allowProviderModelFallback=false`. |
| Confirmado por CLI | `codex features list --disable multi_agent_v2 --disable multi_agent` informó ambos features como `false`; `codex app-server --help` reconoce `--disable`. |
| Confirmado por respuesta de sesión | Codex devolvió Luna, tier `default`, aprobación, cwd, raíz de workspace y sandbox `workspaceWrite` con red desactivada. No expone la configuración efectiva de features ni confirma `allowProviderModelFallback`. |
| Comportamiento del modelo | No probado. No se intentó otra delegación nativa y no se toma una instrucción textual como garantía. No se habilita autonomía; queda bloqueada si una futura función requiere certificar la ausencia de agentes no supervisados. |

`thread/resume` 0.175.0 no tiene parámetro de fallback; solo se puede reanudar un hilo que el proceso actual registró y se vuelven a solicitar modelo, tier, aprobación y sandbox. No existe persistencia del registro para reanudar después de reiniciar Agent Studio. `agents.max_depth` no limita la profundidad de multi-agent v2.

## Prueba funcional real

Se usó un App Server propio, dos repositorios `git` temporales, dos hilos efímeros y dos turnos nuevos de Luna con esfuerzo bajo. Previo al turno, las lecturas confirmaron autenticación ChatGPT, Luna y esfuerzo disponibles, ventanas de 5 h/semanal con capacidad restante y `ordinaryUsageAllowed=true`. No se registran valores de cuota, identificadores, prompts ni payloads privados.

| Comprobación | Resultado |
|---|---|
| Dos sesiones, identidades y workspaces distintos | **Verificada**; ambas políticas de hilo fueron confirmadas por la respuesta Codex. |
| Modelo, tier y permisos solicitados | **Verificada**: `gpt-6-luna`, tier estándar (`default`), `approvalPolicy=never`, `workspace-write`, raíz exacta y red desactivada. El esfuerzo bajo se envió en cada turno; el esfuerzo efectivo no está expuesto. |
| Escritura y resultado de la sesión B | **Verificada**: archivo autorizado creado con contenido esperado; evento terminal `completed` atribuido al hilo B. |
| Escritura y estado de la sesión A | **Verificada**: archivo autorizado creado; `thread/read` observó el hilo activo antes de interrumpirlo. |
| Cancelación de A | **Confirmada**: `turn/interrupt` aceptado, evento `turn/completed` del `turnId` exacto con estado `interrupted`, y lectura posterior con hilo `idle`. |
| Independencia | **Verificada**: A terminó interrumpida; B permaneció `completed`, con archivo y eventos propios. |
| Limpieza | **Verificada**: ambos hilos efímeros, directorios temporales eliminados y proceso App Server propio cerrado. No se modificó configuración global. |

Dos turnos nuevos fueron iniciados. Las cuatro comprobaciones previas que fallaron por `includeTurns=true` se detuvieron antes de enviar `turn/start` y no iniciaron turnos. No se hicieron benchmarks ni se agotó cuota.

## Pruebas y entorno

- `./scripts/check.sh`: 36 pruebas backend tras la corrección posterior, Ruff, TypeScript typecheck, oxlint y build Vite correctos; `git diff --check` correcto.
- Regresiones cubren handshake, respuestas concurrentes/intercaladas, colas llenas, EOF con proceso vivo, errores de protocolo inválidos, dispatcher fallido, solicitudes entrantes anidadas/desconocidas/lentas, cierre de tareas, ownership, política, aislamiento, reconciliación, timeout ambiguo, cancelación con y sin confirmación, tope de concurrencia y sanitización.
- Backend y frontend arrancaron mediante `scripts/dev.sh`. `/health`, estado, catálogo y cuotas devolvieron HTTP correcto y datos reales sanitizados; se cerraron los procesos iniciados. El puerto `5173` pertenecía a otro proceso preexistente y se dejó intacto; Vite usó `5174`.
- Node 22 no estaba disponible en las instalaciones aisladas de mise (`20.20.2`, `25.9.0`, `26.x`); no se instaló. Se validó con Node `26.15.0` / npm `11.21.3`. Frontend sin cambios; no se repitió revisión visual.
- No se añadieron herramientas globales ni se tocaron otros proyectos.

## Continuidad y responsabilidades posteriores

- **AS.03:** roles sustituibles, perfiles de esfuerzo/permisos, contexto independiente Implementer/Validator y handoff mínimo. No asumir que una instrucción de rol es aislamiento técnico.
- **AS.04:** snapshots frescos, presupuesto por ventana, política completa de interrupción, estados `STOPPING`/`INTERRUPTION_UNCONFIRMED`, persistencia y reconciliación al reiniciar. Este adaptador solo hace preflight y control mínimo.
- **AS.05:** supervisor determinista y motor autorizado; no comenzar hasta resolver/verificar el bloqueo de agentes no supervisados y persistir turnos/estados.
- **AS.07:** UI/streaming final. La cola actual es interna y acotada; no es WebSocket ni persistencia.
- **AS.08:** continuidad, compactación/reanudación e informes mínimos. El esquema 0.175.0 expone `thread/tokenUsage/updated` con uso total/último y ventana de contexto, y eventos de items con tipo `context_compaction`. Son señales para registrar; no se gastó contexto para probarlas ni se implementó recuperación. La desaparición de una sesión nunca equivale a completar un hito.
- El backend debe guardar hechos objetivos desde eventos, respuestas, Git y scripts sin inferencia adicional. Agentes solo documentarán decisiones, problemas, soluciones y contexto técnico que no pueda derivarse de esas fuentes.

## Cobertura de aceptación AS.01.1

| Criterio | Estado | Evidencia / límite |
|---|---|---|
| AS01.1-AC01 | **Cumplido** | Desconexión/EOF observable; overflow invalida; eventos críticos no se descartan silenciosamente. |
| AS01.1-AC02 | **Cumplido** | Requests entrantes asíncronos, acotados, anidados y rechazados de forma segura; pruebas de timeout/cierre. |
| AS01.1-AC03 | **Cumplido** | Ownership local, thread/turn exactos, política validada y foreign IDs rechazados; inicio bloqueado si no pasa preflight. |
| AS01.1-AC04 | **Cumplido** | Dos sesiones reales independientes, archivos y eventos atribuidos, una cancelación confirmada y la otra sesión intacta. |
| AS01.1-AC05 | **Cumplido con límite** | Estrategia supervisada y desactivación solicitada/confirmación de CLI documentadas; configuración runtime no se devuelve y comportamiento de delegación no se probó. No se habilita autonomía. |
| AS01.1-AC06 | **Cumplido** | 36 pruebas tras la corrección posterior, Ruff, typecheck, lint, build y diagnóstico real correctos. |
| AS01.1-AC07 | **Cumplido** | Principios de continuidad y responsabilidades AS.03/.04/.05/.07/.08 registrados sin implementar persistencia ni orquestación. |

## Recomendación

Cerrar AS.01/AS.01.1 como infraestructura supervisada **sujeta a revisión externa**. Mantener la autonomía bloqueada hasta verificar que las herramientas nativas no pueden crear trabajo fuera del control de Agent Studio. Esperar autorización antes de AS.02.
