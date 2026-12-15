# AS.05 — Supervisor de ejecuciones

**Estado:** supervisor y simulación de integración implementados; revisión externa pendiente. AS.05 no habilita ejecución autónoma real. Turnos experimentales nuevos: **0**.

## Flujo y persistencia

`ExecutionService` selecciona hitos en el orden topológico validado por el plan, exige dependencias completadas y ejecuta un solo hito/tarea a la vez. La propuesta queda separada de la autorización local protegida. Su digest vincula proyecto/repositorio, snapshot/hash, preparación, rama/base, worktree, remoto, perfiles, permisos, comandos autorizados, publicación y autorización de presupuesto.

La máquina persistida de ejecución distingue `PENDING_AUTHORIZATION`, `READY`, `RUNNING`, `STOPPING`, `PAUSED`, `INTERRUPTION_UNCONFIRMED`, `RECOVERY_REQUIRED`, `BLOCKED`, `FAILED`, `PUBLICATION_PENDING` y `COMPLETED`. Hitos y tareas conservan estados separados, transiciones permitidas, intentos, correcciones acotadas (máximo dos), sesiones identificadas y hallazgos. Una tarea pausada o ambigua no se declara terminada; exige reconciliación. El ledger persistente de esfuerzo por rol/hito registra esfuerzo inicial/vigente/máximo, reserva, resultado y motivo; continuar con el nivel vigente no consume una reserva. Una escalada ambigua queda reservada tras reiniciar. Este ledger está probado de forma simulada, sin iniciar turnos reales.

`ExecutionStore` usa `XDG_DATA_HOME/agent-studio/executions/<id>/` con `state.json`, `events.jsonl`, `plan/`, `results/` y `logs/`. Escrituras JSON atómicas, secuencia de eventos y un lock exclusivo de proceso/thread evitan supervisión duplicada. Tras reinicio, un registro que parecía activo pasa a `RECOVERY_REQUIRED`; no se reanuda automáticamente. Un fallo de escritura al pausar cierra admisión en memoria e intenta detener el seguimiento presupuestario. Una pausa con tarea activa conserva esa tarea como pausada y no puede reanudarse sin reconciliación.

Los paquetes `ContinuityPacket` se guardan en transiciones de hito y handoffs, con especificación, restricciones, SHA, referencias, trabajo pendiente y evidencia objetiva. No contienen la conversación privada del agente. El simulador vuelve a revisar plan, autorización, presupuesto, workspace, rama, HEAD y árbol antes de pasos críticos.

## Validación y Git

Orchestrator, Implementer y Validator tienen registros independientes por hito; los identificadores de sesión del simulador son sintéticos. Orchestrator no puede cambiar el árbol; Implementer se limita al scope autorizado; Validator compara el árbol Git completo y solo puede modificar rutas de evidencia explícitamente autorizadas. Sus resultados se validan con contratos AS.03, veredicto, criterios originales, referencias existentes, pruebas ejecutadas y tree SHA exacto. Los checks autorizados se ejecutan sin `shell=True`, con timeout y evidencia objetiva.

Checkpoint exige igualdad entre el tree SHA revisado y el árbol que prepara el servicio Git de AS.02.1. Se persiste la intención antes del efecto Git. Push solo sigue la referencia autorizada, exige autorización explícita y verifica el SHA remoto; divergencia y resultados ambiguos se conservan para reconciliación, sin repetir commit/push a ciegas. El commit de un checkpoint no sustituye la aprobación del Validator.

AS.04.1 permanece integrado en los preflight y la pausa: cuota y autorización deben seguir vigentes; una parada cierra admisión antes de los recursos en vuelo. No hay un modo live alternativo en `ExecutionService`: `start_live()` falla cerrado. El endpoint protegido `/api/v1/executions/{id}/start` devuelve 423 y no contacta el App Server. El método de simulación recibe únicamente resultados de prueba y usa repositorios temporales en la suite.

## Protocolo y contexto

El contrato local Codex 0.175.0 admite `turn/start.outputSchema`; se añadió validación estricta del esquema para preparar resultados estructurados. No se conectó este mecanismo a roles reales ni se hizo una llamada de inferencia. Las lecturas `thread/read` exponen estado/turnos y `thread/compact/start` es una operación distinta; eventos de contexto/compactación y `contextWindowExceeded` están disponibles en el protocolo local. AS.05 no inicia compactación ni afirma recuperar contexto real. Los paquetes de continuidad deterministas quedan preparados; integración de compactación y recuperación real corresponde a AS.08.

La barrera de ejecución live sigue cerrada. La configuración de herramientas nativas no está confirmada efectivamente por hilo; no está demostrada la ausencia de procesos de inferencia externos, y un worktree no es un sandbox. La terminal model-facing puede iniciar procesos bajo los límites del sandbox; full access equivale a los permisos del usuario local. La autorización de desarrollar AS.05 no acepta este riesgo. Se necesita decisión humana posterior o controles compatibles verificados antes de habilitar ejecución real.

## Evidencia y criterios originales

- **AS05-AC01 — Parcial, integración simulada:** tres hitos dependientes se completan sin intervención en la simulación con Orchestrator nuevo e identidad Validator independiente por hito. El supervisor, contratos, persistencia, comprobaciones Git y remoto bare son reales; las respuestas y sesiones de roles son fixtures de datos y no sesiones Codex. No demuestra interacción real entre roles.
- **AS05-AC02 — Cubierto por simulación:** corrección acotada, ciclos agotados, resultados inválidos, hallazgos, cambios fuera de alcance y pruebas obligatorias fallidas bloquean el checkpoint/publicación.
- **AS05-AC03 — Parcial, preflight simulado:** autorización, cuota, presupuesto, perfil solicitado y parada se vuelven a verificar en el flujo simulado; la pausa impide continuar y la persistencia fallida bloquea admisión. No se ha iniciado un turno real ni se confirma esfuerzo efectivo por turno.
- **AS05-AC04 — Cubierto por simulación y Git temporal:** el commit se ata al tree SHA aprobado; se cubren cambios posteriores, divergencia remota y recuperación después de efectos parciales de commit/push sin duplicarlos. No se publica a un remoto real de usuario.
- **AS05-AC05 — Parcial:** estado, eventos e intenciones se persisten; tras restart se bloquea para reconciliación y no duplica operaciones Git conocidas. Reanudación solo ocurre desde pausa confirmada y worktree limpio; una tarea activa pausada, sesiones perdidas o ownership ambiguo requieren recuperación. No está implementada la recuperación de sesiones Codex entre procesos.
- **AS05-AC06 — Cubierto por pruebas automatizadas simuladas:** suite con repositorios y remoto bare temporales, mocks de cuota y resultados de rol controlados. La suite integral reporta los comandos y cantidad exacta de pruebas en `STATUS.md`. No se repitió inferencia real.

## Continuidad

AS.06 añade interfaz final; AS.07 streaming, navegador y evidencia/exportación; AS.08 valida recuperación integral de contexto/compactación. Antes de activar ejecución real aún hacen falta decisión humana sobre el riesgo cooperativo de AS.03.1, reconciliación durable de ownership/sesiones y comprobación integral de permisos, esfuerzos y presupuesto con el runtime live. No avanzar a AS.06 ni habilitar autonomía hasta revisión externa.
