# Estado de implementación

**Hito actual:** AS.03 — Agentes, skills y hooks

**Estado:** AS.01 y AS.02 aceptados externamente. AS.03 implementado en `feat/agent-studio-mvp`; revisión externa pendiente. No avanzar a AS.04.

**Rama:** `feat/agent-studio-mvp`

**SHA revisado de entrada para AS.03:** `1959eab00fdd1c7d362b6f59a24a4ab422bcbc74`

**Base de main:** `57e76faac39aa8a558fd037e9de107f8f814c421` (sin cambios)

## Resultado

- La configuración versionada de roles resuelve esfuerzos de plan contra el catálogo Luna y selecciona hasta cinco skills por tarea. Sesiones independientes llevan rol, tarea, workspace y permisos; Orchestrator es read-only, Implementer y Validator workspace-write.
- La desactivación multi-agent se solicita en hilo y se exige por flags del proceso; la configuración por hilo no es devuelta por Codex. La lista real de hooks se consultó una vez sin inferencia: cero hooks habilitados, warnings o errores en el workspace temporal. Un hijo, hook o inventario inseguro bloquea la sesión.
- Hay seis contratos JSON de tareas/resultados/contexto más el manifiesto de perfiles. La comparación de snapshots Git detecta cambios de rol y permite validar identidad/árbol exacto del Validator; aún no implementa autorización ni cierre de hitos. Los scripts de comprobación están limitados y reportan hashes, tiempos y exit codes.
- Autonomía sigue bloqueada: el protocolo no confirma el esfuerzo efectivo ni la configuración de multi-agent por hilo, y `workspace-write` no impide técnicamente lanzar procesos externos. No se realizaron inferencias reales nuevas (0 turnos).
- `./scripts/check.sh` pasó con 118 pruebas backend, Ruff, TypeScript, oxlint, build Vite y `git diff --check`; también pasaron `git diff --cached --check` y el build del wheel (13 skills y 8 esquemas). Se hizo una consulta real sin inferencia a `hooks/list`; turnos reales nuevos: 0. La evidencia y el estado individual AS03-AC01–AC06 están en `docs/implementation/AS.03.md`.

## Continuidad

- Leer `AGENTS.md`, `README.md`, `docs/implementation/AS.01.1.md` y los documentos aprobados pertinentes antes del siguiente hito.
- AS.03: revisión externa pendiente; sus límites críticos de autonomía deben cerrarse antes de AS.05. AS.04: presupuesto completo y controles. AS.05: supervisor, persistencia de ejecuciones y recuperación. AS.06: UI final. AS.07: streaming y navegador. AS.08: continuidad/compactación.
- La fuente objetiva debe ser eventos, estados, respuestas de herramientas, Git y scripts. No gastar inferencia en documentación derivable. No declarar hitos completados por desaparición de una sesión.
- No modificar la planificación original ni avanzar a AS.04 antes de la revisión externa de AS.03.

## AS.02

- Persistencia local versionada en XDG para registro de proyectos, settings, snapshots y operaciones objetivas. Sin base de datos ni almacenamiento dentro de este checkout.
- Importador v1 con esquema estricto, SafeLoader acotado, validación DAG/rutas/referencias/razonamiento, límites ZIP/carpeta y snapshots con hash. Los ejemplos mínimo/completo y el plan aprobado original validan sin migrar ni cambiar la planificación.
- API mutadora con Origin de UI y token local CSRF. Propuesta, autorización y worktree son fases distintas; se comprueban de nuevo proyecto, plan/hash, SHA, rama, remoto y destino antes de crear.
- Git consulta ramas y status sin fetch; worktree dedicado preserva el checkout habitual. Checkpoint autoriza árbol exacto, incluidos borrados; push exige SHA base/checkpoint/recovery registrado y bloquea efectos remotos adicionales. Revert clasifica el estado y bloquea mutaciones si requiere recuperación.
- AS.02.1 añade regresiones temporales de Git; `./scripts/check.sh` pasa con 88 pruebas backend, Ruff, TypeScript, oxlint, build y `git diff --check`. No hubo inferencia real. Los resultados completos están en `docs/implementation/AS.02.1.md`.
- Límites principales: no hay fetch autorizado, motor de ejecuciones, recuperación definitiva AS.05 ni UI final; el filtro de secretos es heurístico y no una garantía.
- Ver evidencia, criterios y comandos en `docs/implementation/AS.02.md` y `docs/implementation/AS.02.1.md`; esquema/ejemplos/límites en `docs/implementation/PLAN_FORMAT_V1.md`.

## AS.03

- Roles, manifiesto, skills, contratos y herramientas están en `backend/src/agent_studio/agents/`; esquemas en `schemas/agent-*-v1.schema.json`.
- El motor autónomo, persistencia de ejecución, presupuesto, recuperación y publicación no se han implementado. El riesgo de procesos externos a Codex y la ausencia de confirmación de esfuerzo efectivo siguen bloqueando autonomía.
