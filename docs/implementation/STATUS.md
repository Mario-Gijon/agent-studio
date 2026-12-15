# Estado de implementación

**Hito actual:** AS.05 — Motor de ejecución y continuidad

**Estado:** AS.01 y AS.02 aceptados externamente. AS.03 conserva AC01/AC03 parciales. AS.04 y AS.04.1 aceptados para continuar. AS.05 implementado con simulación determinista; revisión externa pendiente. Ejecución autónoma real deshabilitada y no autorizada.

**Rama:** `feat/agent-studio-mvp`

**SHA revisado de entrada para AS.05:** `8e459e684fe7e8289566b347bbc0169d1539f998`

**Corrección AS.04.1 separada:** `f926719` (captura ambos presupuestos de ventana al solicitar parada).

**Base de main:** `57e76faac39aa8a558fd037e9de107f8f814c421` (sin cambios)

## Resultado

- AS.04 incorpora normalización estricta de cuota `codex` por duración de ventana, lectura/eventos con frescura y reconciliación, presupuesto explícito por ventana, bloqueo en la ruta efectiva de `turn/start`, pausa con cancelación verificable y persistencia XDG/CSV. Evidencia y límites están en [AS.04.md](AS.04.md).
- La lectura real de metadatos 0.175.0 confirmó transporte, Luna y ambas ventanas, sin exponer datos personales. No se iniciaron turnos de inferencia nuevos. La suite base de AS.04 pasó con 175 pruebas; el chequeo final de AS.04.1 pasó con 197 pruebas backend, Ruff, TypeScript, oxlint, build Vite y ambos diff checks.
- AS.04.1 registra balances durante `STOPPING`, autorización histórica, frescura por ventana/reset, serialización de lecturas completas y confirmación de inactividad por sesión. La documentación y los resultados de la suite actualizada están en [AS.04.1](AS.04.1.md); turnos reales nuevos: 0.
- Corrección separada: continuaciones conservan esfuerzo escalado vigente; inicio ambiguo conserva la reserva, y renovaciones de sesión reutilizan estado backend en memoria. AS.05 persiste un ledger por rol/hito en estado de ejecución, cubierto mediante simulación; no hay turnos reales conectados al ledger.
- La cuota observada es compartida con otras sesiones y no es una medición exacta por agente ni un hard cap. No se habilita autonomía ni se acepta implícitamente el riesgo de procesos externos.
- AS.05 añade estado de ejecución persistente, transiciones de ejecución/hito/tarea, autorización ligada a plan/proyecto/preparación, handoffs y continuidad estructurados, gates de cuota, validación independiente, checks, checkpoints, publicación autorizada y reconciliación Git. La prueba de tres hitos usa respuestas de rol sintéticas, servicios reales del supervisor y Git temporal; no crea sesiones Codex ni inicia inferencia. Detalle y criterios: [AS.05.md](AS.05.md).
- La ruta API de inicio autónomo devuelve 423; `start_live()` es un bloqueo duro. La prueba API confirma que no contacta el servidor para iniciar hilos/turnos. Turnos experimentales nuevos en AS.05: **0**.
- Corrección de concurrencia: el estado de cada tarea se persiste, las pausas de tareas activas quedan sin reanudación hasta reconciliar y fallos de persistencia al solicitar parada mantienen un bloqueo en memoria e intentan detener recursos de cuota propios.
- Validación de AS.05: `./scripts/check.sh` completó con **217 pruebas backend**, Ruff, TypeScript, oxlint, build Vite y `git diff --check`; los diff checks staged se ejecutan antes de publicar.

- AS.03.1 corrige IDs de hitos, snapshots completos, gate de aprobación, concurrencia de escalados y revalidación de política. Resultados y límites individuales AS03-AC01–AC06 están en [AS.03.1.md](AS.03.1.md).
- Consultas reales sin inferencia crearon tres sesiones efímeras distintas, una por rol; el servidor confirmó Luna, tier estándar, workspace, aprobación y sandbox. `hooks/list` fue compatible y vacío. No confirmó instrucciones, esfuerzo efectivo ni multi-agent por hilo; no hubo `turn/start`.
- Red/raíces extra requieren autorización explícita y solo se probaron con simulador. Full access exige bandera explícita, no es predeterminado y no tiene flujo de autorización UI/API. El riesgo de procesos externos continúa bloqueando autonomía.
- `./scripts/check.sh` pasó: 135 pruebas backend, Ruff, TypeScript, oxlint y build Vite. El wheel, regeneración de esquemas y diff checks también pasaron. No se reutiliza como evidencia la validación anterior de AS.03.

## Continuidad

- Leer `AGENTS.md`, `README.md`, `docs/implementation/AS.01.1.md` y los documentos aprobados pertinentes antes del siguiente hito.
- AS.03: base aceptada con AC01/AC03 parciales; riesgo cooperativo y procesos externos sin resolver. AS.04: aceptado para continuar. AS.05: simulación implementada, pendiente de revisión; no equivale a interacción real entre roles. AS.06: UI final. AS.07: streaming y navegador/evidencia. AS.08: validación integral de continuidad/compactación.
- La fuente objetiva debe ser eventos, estados, respuestas de herramientas, Git y scripts. No gastar inferencia en documentación derivable. No declarar hitos completados por desaparición de una sesión.
- Antes de cualquier activación live aún se requieren decisión humana sobre riesgo cooperativo, verificación de políticas reales, ownership/reconciliación de sesiones tras reinicio y validación integral de contexto. AS.08 valida recuperación/compactación real. No avanzar a AS.06 antes de revisión externa.

## AS.02

- Persistencia local versionada en XDG para registro de proyectos, settings, snapshots y operaciones objetivas. Sin base de datos ni almacenamiento dentro de este checkout.
- Importador v1 con esquema estricto, SafeLoader acotado, validación DAG/rutas/referencias/razonamiento, límites ZIP/carpeta y snapshots con hash. Los ejemplos mínimo/completo y el plan aprobado original validan sin migrar ni cambiar la planificación.
- API mutadora con Origin de UI y token local CSRF. Propuesta, autorización y worktree son fases distintas; se comprueban de nuevo proyecto, plan/hash, SHA, rama, remoto y destino antes de crear.
- Git consulta ramas y status sin fetch; worktree dedicado preserva el checkout habitual. Checkpoint autoriza árbol exacto, incluidos borrados; push exige SHA base/checkpoint/recovery registrado y bloquea efectos remotos adicionales. Revert clasifica el estado y bloquea mutaciones si requiere recuperación.
- AS.02.1 añade regresiones temporales de Git; `./scripts/check.sh` pasa con 88 pruebas backend, Ruff, TypeScript, oxlint, build y `git diff --check`. No hubo inferencia real. Los resultados completos están en `docs/implementation/AS.02.1.md`.
- Límites principales de AS.02: no hay fetch autorizado ni UI final; la recuperación y el motor de ejecución se añadieron en AS.05. El filtro de secretos es heurístico y no una garantía.
- Ver evidencia, criterios y comandos en `docs/implementation/AS.02.md` y `docs/implementation/AS.02.1.md`; esquema/ejemplos/límites en `docs/implementation/PLAN_FORMAT_V1.md`.

## AS.03

- Roles, manifiesto, skills, contratos y herramientas están en `backend/src/agent_studio/agents/`; esquemas en `schemas/agent-*-v1.schema.json`.
- El supervisor de AS.05 reutiliza estos perfiles solo en su simulación; no crea sesiones Codex. Riesgo de procesos externos y ausencia de confirmación del esfuerzo efectivo siguen bloqueando ejecución real.
