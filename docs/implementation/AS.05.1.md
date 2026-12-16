# AS.05.1 — Runtime Codex y recuperación de ejecuciones

**Estado:** implementación funcional y revisión externa pendiente. Base revisada: `28484749a02e37d3b14b4834550c54fcbba0c101`, rama `feat/agent-studio-mvp`. AS.06 no se inicia. Turnos reales nuevos: **0**.

## Runtime de roles

`ExecutionService._run_milestone()` recibe una interfaz interna `RoleExecutor`. `SimulationRoleExecutor` conserva el camino determinista de pruebas y `CodexRoleExecutor` usa el App Server propiedad de Agent Studio. Ambos comparten el supervisor, contratos, ledger, cuota, permisos, eventos, persistencia, comprobaciones y servicios Git; no hay un segundo motor.

El adaptador Codex crea sesiones independientes para Orchestrator, Implementer y Validator con identidad de ejecución/hito/tarea, perfil autorizado, skills, contexto mínimo, modelo, tier y esfuerzo solicitado. Los turnos usan `turn/start.outputSchema`. Solo un `turn/completed` del turno coincidente, con elementos completos y `agentMessage.phase=final_answer`, entrega el resultado; deltas y mensajes parciales no autorizan transición. Los contratos estructurados se validan en Python y un resultado inválido bloquea. Python nunca fabrica `APPROVED`.

Orchestrator ve el contexto y resultados necesarios para proponer/coordinar; sus tareas no autorizan trabajo fuera del scope. Implementer hace cambios con las herramientas del runtime. Validator recibe criterios originales y evidencia del árbol en sesión separada. La prueba del adaptador usa únicamente un proceso JSON-RPC local simulado, que implementa las formas del protocolo 0.175.0. No se conectó un turno de rol al runtime real.

## Esfuerzo, cuota y permisos

El ledger de ejecución es el único contador de escalado. El adaptador pasa por el gate de cuota AS.04.1 y callbacks durables antes de `turn/start`; persiste intención, resultado aceptado/rechazado/ambiguo y estado terminal. La continuación usa esfuerzo vigente; downgrades se rechazan. STOPPING cierra admisión. La reserva ambigua sobrevive al reinicio. Esfuerzo solicitado queda separado de efectivo confirmado: Codex 0.175.0 no expone confirmación efectiva por turno.

Una renovación presupuestaria requiere que la autorización nueva ya exista y una operación explícita sobre ejecución inactiva. Se liga el nuevo ID sin reescribir digest, proyecto, plan, autorización previa, interrupción, historial ni consumo observado. No cambia permisos ni inicia tareas. Una discrepancia posterior vuelve a bloquear el preflight.

Los perfiles AS.03.1 se materializan en la preparación de sesión. El sandbox autorizado existente es el predeterminado; red/raíces necesitan autorización humana explícita y confirmación de las capacidades devueltas por runtime. Full access exige autorización explícita y no es aislamiento. La simulación prueba los parámetros solicitados, no acredita permisos efectivos en un hilo real. No se altera configuración global y no hay activación pública live.

## Recuperación, ownership y contexto

La tarea interrumpida conserva SHA validado, árbol y paths pendientes, hito/tarea/intento, rol, hallazgos, ledger de esfuerzo, pruebas, continuidad y vínculos de sesión/turno. La reconciliación clasifica:

- **A:** interrupción confirmada, sesiones/turnos terminales reconciliados, workspace y cambios dentro del scope. Requiere reanudación explícita desde esos cambios; no descarta trabajo ni crea checkpoint no validado.
- **B:** sesión, inicio, turno o parada ambiguos. Bloquea.
- **C:** cambios ajenos o incompatibles con el scope. Bloquea.
- **D:** workspace o identidad no reconciliable, incluido vínculo de autorización alterado. Bloquea.

La ruta Codex restaura solo identidades persistidas por Agent Studio, verifica `thread/read`, historial completo `thread/turns/list`, perfil, workspace y estados terminales; después `thread/resume` vuelve a confirmar política. Si reanudar falla, sustituye la sesión solo cuando una segunda lectura confirma que el hilo propio sigue idle y que su historial terminal coincide exactamente. Conserva la sesión anterior como superseded, y solo al reanudar explícitamente crea una sesión nueva ligada al mismo rol/tarea/esfuerzo y continuidad. Si cualquier comprobación es ambigua, conserva el bloqueo; no adopta sesiones desconocidas ni cancela turnos ajenos. El simulador persiste hilos entre dos procesos para cubrir reinicio y sustitución.

`ContinuityPacket` determinista se persiste junto a eventos y artefactos, sin conversación privada ni documentación inferida. Se recogen eventos de tokens/contexto y compactación observados, sin estimar ocupación. Ante `contextWindowExceeded`, se reconcilia el turno terminal, conserva el árbol, solicita una compactación nativa con autorización y cuota, limita el intento y retoma la tarea; un segundo agotamiento o ausencia de recuperación confirmada pausa preservando los cambios.

## Git, publicación y trazabilidad

El checkpoint verifica identidad de repositorio, rama, HEAD y árbol aprobado incluso cuando no hay archivos cambiados. Intenciones de checkpoint/publicación incluyen operación, ejecución, hito, preparación, padre, árbol, rama, paths, remoto y autorización. Un crash tras el commit se reconcilia con SHA, padre, tree, mensaje, archivos, rama y trailer de operación; mismo tree SHA no basta. Publicación se permite por hito validado cuando plan y autorización lo permiten. Checkpoint local, publicación pendiente y SHA remoto verificado son estados distintos. Un push obligatorio fallido conserva checkpoint y bloquea la continuación según política; nunca usa force push, merge automático ni reset.

Eventos/estado registran modo sintético o protocolo simulado, rol, sesión/hilo, tarea/intento, turno, modelo, esfuerzo solicitado, tiempos, uso comunicado, resultado, cambios, pruebas, hallazgos, compactación, recuperación, pausa, SHA y publicación. El contrato no confirma esfuerzo efectivo. Los artefactos permanecen recuperables desde el almacén local sin conversación.

## Evidencia y aceptación AS05-AC01–AC06

La integración probada recorre el mismo supervisor con un App Server simulado: tres hitos dependientes, sesiones por rol, corrección disparada por hallazgo del fixture, salida estructurada y eventos/terminales del protocolo. La batería también cubre resultado inválido, gate de cuota/ledger, renovación, permisos, tarea sucia recuperable, reinicio/ownership, sustitución tras historial idle confirmado, A/B/C/D, compactación/agotamiento, checkpoint sin cambios, push por hito y crashes antes/después de efectos Git. Las pruebas usan repositorios temporales y remoto bare. Las cantidades y comandos de la suite final se anotan en `STATUS.md`.

| Criterio | Reevaluación |
| --- | --- |
| AS05-AC01 | Integración de tres hitos mediante protocolo simulado probada. No es una ejecución real de AS.08. |
| AS05-AC02 | Cubierto por validación de contratos, hallazgos y bloqueos/correcciones simulados. |
| AS05-AC03 | Política, cuota, ledger, permisos solicitados y STOPPING están conectados y simulados; esfuerzo efectivo no expuesto. Parcial. |
| AS05-AC04 | Git temporal prueba árbol aprobado, checkpoint/publicación por hito, divergencia y reconciliación inequívoca. |
| AS05-AC05 | Reanudación explícita de clase A y bloqueo B/C/D probados; la validación real de continuidad integral corresponde a AS.08. Parcial. |
| AS05-AC06 | Pruebas automatizadas con App Server JSON-RPC simulado y repositorios/remoto bare temporales. |

**Evidencia real previa:** lecturas de diagnóstico de cuenta, cuota/modelo y sesiones efímeras sin inferencia descritas en AS.03.1/AS.04.1; no prueban turnos, gestión real de permisos por sesión ni recuperación de una ejecución.

**Limitaciones y activación:** esfuerzo efectivo por turno no expuesto; configuración multiagente no confirmada por hilo; procesos externos no completamente observables; worktree no equivale a sandbox; riesgo cooperativo pendiente. `/api/v1/executions/{id}/start` y `start_live()` siguen bloqueados. Solo queda habilitada prueba simulada interna. No se realizó la ejecución integral real de AS.08 ni se avanza a AS.06. La activación requiere revisión externa, resolución humana del riesgo cooperativo y autorización explícita posterior.
