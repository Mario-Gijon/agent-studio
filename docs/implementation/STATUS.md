# Estado de implementación

**Hito actual:** AS.03.1 — Consolidación y revisión de AS.03

**Estado:** AS.01 y AS.02 aceptados externamente. AS.03.1 implementado y validado en `feat/agent-studio-mvp`; revisión externa pendiente. No avanzar a AS.04 ni habilitar autonomía.

**Rama:** `feat/agent-studio-mvp`

**SHA revisado de entrada para AS.03:** `1959eab00fdd1c7d362b6f59a24a4ab422bcbc74`

**SHA revisado de entrada para AS.03.1:** `7bce6afa0d4933d7405ceb861dd5fba242d4968b`

**Base de main:** `57e76faac39aa8a558fd037e9de107f8f814c421` (sin cambios)

## Resultado

- AS.03.1 corrige IDs de hitos, snapshots completos, gate de aprobación, concurrencia de escalados y revalidación de política. Resultados y límites individuales AS03-AC01–AC06 están en [AS.03.1.md](AS.03.1.md).
- Consultas reales sin inferencia crearon tres sesiones efímeras distintas, una por rol; el servidor confirmó Luna, tier estándar, workspace, aprobación y sandbox. `hooks/list` fue compatible y vacío. No confirmó instrucciones, esfuerzo efectivo ni multi-agent por hilo; no hubo `turn/start`.
- Red/raíces extra requieren autorización explícita y solo se probaron con simulador. Full access exige bandera explícita, no es predeterminado y no tiene flujo de autorización UI/API. El riesgo de procesos externos continúa bloqueando autonomía.
- `./scripts/check.sh` pasó: 135 pruebas backend, Ruff, TypeScript, oxlint y build Vite. El wheel, regeneración de esquemas y diff checks también pasaron. No se reutiliza como evidencia la validación anterior de AS.03.

## Continuidad

- Leer `AGENTS.md`, `README.md`, `docs/implementation/AS.01.1.md` y los documentos aprobados pertinentes antes del siguiente hito.
- AS.03: revisión externa pendiente; sus límites críticos de autonomía deben cerrarse antes de AS.05. AS.04: presupuesto completo y controles. AS.05: supervisor, persistencia de ejecuciones y recuperación. AS.06: UI final. AS.07: streaming y navegador. AS.08: continuidad/compactación.
- La fuente objetiva debe ser eventos, estados, respuestas de herramientas, Git y scripts. No gastar inferencia en documentación derivable. No declarar hitos completados por desaparición de una sesión.
- AS.04 corresponde a cuotas/presupuestos e interrupciones. AS.05 debe persistir escalados/autorizaciones, excluir escritores durante validación/publicación y cerrar el riesgo de procesos no gestionados. AS.07 implementa navegador/capturas y AS.08 continuidad/compactación. No modificar planificación ni comenzar AS.04 antes de revisión externa de AS.03.1.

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
