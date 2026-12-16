# Estado de implementación

**Hito actual:** AS.05.1 — Integración efectiva del runtime y recuperación de ejecuciones

**Estado:** AS.01 y AS.02 aceptados externamente. AS.03 conserva AC01/AC03 parciales. AS.04 y AS.04.1 aceptados para continuar. AS.05.1 implementado y probado con App Server JSON-RPC simulado; revisión externa pendiente. Ejecución autónoma real deshabilitada y no autorizada. No avanzar a AS.06.

**Rama:** `feat/agent-studio-mvp`

**SHA revisado de entrada para AS.05:** `8e459e684fe7e8289566b347bbc0169d1539f998`

**SHA revisado de entrada para AS.05.1:** `28484749a02e37d3b14b4834550c54fcbba0c101`

**Corrección AS.04.1 separada:** `f926719` (captura ambos presupuestos de ventana al solicitar parada).

**Base de main:** `57e76faac39aa8a558fd037e9de107f8f814c421` (sin cambios)

## Resultado

- AS.04 incorpora normalización estricta de cuota `codex` por duración de ventana, lectura/eventos con frescura y reconciliación, presupuesto explícito por ventana, bloqueo en la ruta efectiva de `turn/start`, pausa con cancelación verificable y persistencia XDG/CSV. Evidencia y límites están en [AS.04.md](AS.04.md).
- La lectura real de metadatos 0.175.0 confirmó transporte, Luna y ambas ventanas, sin exponer datos personales. No se iniciaron turnos de inferencia nuevos. La suite base de AS.04 pasó con 175 pruebas; el chequeo final de AS.04.1 pasó con 197 pruebas backend, Ruff, TypeScript, oxlint, build Vite y ambos diff checks.
- AS.04.1 registra balances durante `STOPPING`, autorización histórica, frescura por ventana/reset, serialización de lecturas completas y confirmación de inactividad por sesión. La documentación y los resultados de la suite actualizada están en [AS.04.1](AS.04.1.md); turnos reales nuevos: 0.
- AS.05.1 conecta el ledger persistente por rol/hito a la ruta de turno del adaptador Codex; esfuerzo solicitado y efectivo confirmado se registran por separado. La simulación del protocolo prueba reservas, continuaciones, escalada, ambigüedad y bloqueo; no se iniciaron turnos reales.
- La cuota observada es compartida con otras sesiones y no es una medición exacta por agente ni un hard cap. No se habilita autonomía ni se acepta implícitamente el riesgo de procesos externos.
- AS.05 añade estado persistente, transiciones, autorización, contratos, gates, validación y Git. AS.05.1 comparte ese supervisor entre simulador y adaptador Codex, prueba tres hitos mediante un servidor de protocolo simulado y añade recuperación conservadora de tareas/ownership/contexto, sustitución segura de sesión y publicación por hito. Detalle y criterios: [AS.05.md](AS.05.md) y [AS.05.1.md](AS.05.1.md).
- La ruta API de inicio autónomo devuelve 423; `start_live()` es un bloqueo duro. La prueba API confirma que no contacta el servidor para iniciar hilos/turnos. Turnos experimentales nuevos en AS.05: **0**.
- Corrección de concurrencia: el estado de cada tarea se persiste, las pausas de tareas activas quedan sin reanudación hasta reconciliar y fallos de persistencia al solicitar parada mantienen un bloqueo en memoria e intentan detener recursos de cuota propios.
- Validación de la base AS.05: `./scripts/check.sh` completó con **217 pruebas backend**, Ruff, TypeScript, oxlint, build Vite y `git diff --check`.
- Validación final de AS.05.1: `./scripts/check.sh` pasó con **233 pruebas backend en 5m39s**, Ruff, TypeScript, oxlint, build Vite y `git diff --check`. El `git diff --cached --check` se ejecuta tras preparar los archivos y antes de cada commit. Pruebas visuales no repetidas: no cambió el frontend.

- AS.03.1 corrige IDs de hitos, snapshots completos, gate de aprobación, concurrencia de escalados y revalidación de política. Resultados y límites individuales AS03-AC01–AC06 están en [AS.03.1.md](AS.03.1.md).
- Consultas reales sin inferencia crearon tres sesiones efímeras distintas, una por rol; el servidor confirmó Luna, tier estándar, workspace, aprobación y sandbox. `hooks/list` fue compatible y vacío. No confirmó instrucciones, esfuerzo efectivo ni multi-agent por hilo; no hubo `turn/start`.
- Red/raíces extra requieren autorización explícita y solo se probaron con simulador. Full access exige bandera explícita, no es predeterminado y no tiene flujo de autorización UI/API. El riesgo de procesos externos continúa bloqueando autonomía.
- `./scripts/check.sh` pasó: 135 pruebas backend, Ruff, TypeScript, oxlint y build Vite. El wheel, regeneración de esquemas y diff checks también pasaron. No se reutiliza como evidencia la validación anterior de AS.03.

## Continuidad

- Leer `AGENTS.md`, `README.md`, `docs/implementation/AS.01.1.md` y los documentos aprobados pertinentes antes del siguiente hito.
- AS.03: base aceptada con AC01/AC03 parciales; riesgo cooperativo y procesos externos sin resolver. AS.04: aceptado para continuar. AS.05.1: implementación funcional y protocolo integrado por simulación, pendiente de revisión; no equivale a inferencia real. AS.06 no autorizado. AS.07: streaming y navegador/evidencia. AS.08: validación real integral de continuidad/compactación.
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
- El adaptador AS.05.1 prepara perfiles AS.03.1 en sesiones Codex y se prueba contra App Server simulado; todavía no acredita permisos efectivos en turnos reales. Riesgo de procesos externos y ausencia de confirmación del esfuerzo efectivo siguen bloqueando ejecución real.
