# AS.04.1 — Consolidación de cuotas e interrupciones

**Estado:** correcciones implementadas; revisión externa pendiente. AS.05 no iniciado y autonomía deshabilitada.

## Cambios

- El seguimiento continúa durante `STOPPING`. Se conserva snapshot al solicitar parada, progreso y exceso por ventana, y lectura final acotada. La confirmación del turno no implica un balance final completo; si no se acepta una lectura completa, el balance queda `INCOMPLETE` con el último snapshot conocido.
- Cada snapshot procesa cinco horas y semana antes de cerrar admisión. La primera causa sigue siendo principal y las demás quedan registradas; una ventana inválida no borra el progreso válido de la otra. Las observaciones durante `STOPPING` y durante la pausa se distinguen. En la frontera de reanudación o reautorización se registra el consumo adicional de cuenta observado durante la pausa; el balance final de la parada queda intacto y no acumula gasto posterior indefinidamente.
- Las autorizaciones anteriores conservan sus reglas, baseline, progreso, ciclos de parada, cambios de reset, exceso y resultado al sustituirse. El estado JSON pasa a esquema 2; la migración v1 mantiene el estado recuperable y marca como indisponibles los balances históricos que no existían. Los porcentajes de ventanas solapadas no se suman.
- Frescura requiere ventanas y autorización ordinaria recientes, continuidad, conexión y resets aún vigentes. Eventos parciales solo actualizan la ventana modificada; duplicados no renuevan su edad y una bajada dentro del mismo reset se conserva de forma conservadora hasta una lectura completa. Un evento vacío no reconcilia ventanas.
- Las lecturas completas de cuota del App Server se serializan y reciben una generación común, utilizada por polling y preflight de turnos. Una respuesta anterior no sustituye una generación aceptada posterior. El protocolo no revela cuándo se tomó la muestra en el servidor.
- La parada reconcilia todas las sesiones registradas incluso cuando el estado local parece inactivo. Solo se confirma una sesión con hilo `idle`, sin turnos activos/ambiguos, sin inicio pendiente y con continuidad reconciliada. Un hilo activo sin turno propio identificable queda no confirmado y no se cancela arbitrariamente. Una violación observada durante la reconciliación conserva `BLOCKED`.
- Los fallos de escritura al aceptar cuotas o cerrar/reconciliar/parar no producen `PAUSED` durable ni abren inferencia; se cierra admisión y se intenta detener recursos propios.

## Evidencia y límites

- Pruebas simuladas cubren consumo durante `STOPPING` y pausa, exceso tras solicitar la parada, balance final incompleto, las dos ventanas en un snapshot, reset en una ventana, ventana inválida, reautorización y reinicio, migración v1, reset vencido con reloj monotónico fresco, eventos parciales/duplicados/vacíos, lecturas concurrentes, sesión localmente inactiva que el servidor reporta activa, violación durante parada y fallos de persistencia.
- **Turnos reales nuevos: 0.** Se reutiliza la lectura de metadatos real sin inferencia ya documentada en AS.04 y la evidencia previa de cancelación individual de AS.01.1.
- La cuota es compartida y los incrementos son observaciones de cuenta, no consumo exacto por agente. No hay hard cap frente a inferencia en vuelo, latencia o consumo externo. Sin timestamp de muestra del servidor no se puede ordenar la antigüedad intrínseca de cada evento. Procesos externos y recuperación de ownership entre procesos siguen fuera del control demostrado.
- No se calcula un total único de consumo sumando ventanas solapadas. `usage.csv` conserva observaciones por bucket y ventana; JSON conserva cada autorización y sus balances. El balance no incluye gasto externo posterior al cierre de atribución.

## Criterios originales de AS.04

- **AS04-AC01 — Cumplido con límite:** contrato y bucket codex con ventanas por duración; consultas reales de metadatos previas, normalización, frescura y orden cubiertos. La hora real de muestreo no la expone el protocolo.
- **AS04-AC02 — Cumplido por simulación:** umbrales, márgenes, reservas, presupuesto completo, ambas ventanas simultáneas y causas conservadas.
- **AS04-AC03 — Cumplido por simulación y metadatos previos:** reset vencido, datos parciales/duplicados, desconexión y fallo de persistencia bloquean nuevas admisiones; las lecturas parciales no renuevan datos ajenos.
- **AS04-AC04 — Cumplido con límite:** reconciliación y cancelación del conjunto de sesiones propias cubiertas por simulación; se reutiliza la cancelación individual real previa. La parada no demuestra ausencia de procesos externos.
- **AS04-AC05 — Cumplido con límite:** reanudación requiere pausa reconciliada, cuota fresca, política y presupuesto útil; la renovación presupuestaria no reabre una ejecución pausada.
- **AS04-AC06 — Cumplido:** `./scripts/check.sh` pasó con 197 pruebas backend, Ruff, TypeScript, oxlint, build Vite y ambos diff checks. No se ejecutó inferencia.

AS.05 deberá integrar esta barrera con ownership durable de ejecuciones y resolver antes de autonomía el riesgo cooperativo pendiente de AS.03.1. La recuperación de ownership después de reinicio permanece bloqueada aquí.
