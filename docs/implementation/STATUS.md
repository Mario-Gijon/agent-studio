# Estado de implementación

**Hito actual:** AS.02 — Proyectos, planificación y Git

**Estado:** AS.01 cerrado como infraestructura supervisada tras `c125694`. AS.02 y el ajuste AS.02.1 implementados y validados localmente; revisión externa pendiente. No avanzar a AS.03.

**Rama:** `feat/agent-studio-mvp`

**SHA revisado de entrada:** `d2d8f0e9da7c1142f2a0c31ff350100fb1559699`

**Base de main:** `57e76faac39aa8a558fd037e9de107f8f814c421` (sin cambios)

## Resultado

- Adaptador JSON-RPC con desconexión y fallos observables, colas acotadas que invalidan continuidad, solicitudes entrantes asíncronas y limpieza de tareas propias.
- Registro de sesiones y turnos propios, validación de modelo/tier/workspace/permisos, ownership estricto, preflight de cuenta/cuota/modelo, concurrencia global inicial de dos turnos y cancelación comprobada por evento terminal más estado real.
- Prueba real: dos sesiones efímeras y workspaces distintos, dos turnos nuevos con Luna/esfuerzo bajo, dos archivos autorizados, atribución de eventos aislada y una interrupción confirmada; la otra sesión concluyó sin afectación.
- Multi-agent nativo se desactiva por flags de proceso y config de hilo. El CLI listó ambas funciones como `false`; la respuesta App Server no expone el estado de feature del hilo y no se hizo una prueba conductual. Autonomía bloqueada.
- `./scripts/check.sh`: 36 pruebas backend, Ruff, typecheck, oxlint, build y `git diff --check` correctos. Diagnóstico real por backend y proxy frontend; procesos propios cerrados. Node 22 no estaba disponible; no se instaló.
- Corrección de concurrencia posterior a revisión: una plaza se libera solo si coincide el token del turno/inicio que la adquirió. Historial y eventos terminales antiguos no liberan un turno posterior. Cancelar localmente `turn/start` fuerza reconciliación y mantiene el bloqueo si el resultado sigue ambiguo.

## Continuidad

- Leer `AGENTS.md`, `README.md`, `docs/implementation/AS.01.1.md` y los documentos aprobados pertinentes antes del siguiente hito.
- AS.03: roles/perfiles y contextos independientes, tras revisión externa. AS.04: presupuesto completo y controles. AS.05: supervisor, persistencia de ejecuciones y recuperación. AS.06: UI final. AS.07: streaming. AS.08: continuidad/compactación.
- La fuente objetiva debe ser eventos, estados, respuestas de herramientas, Git y scripts. No gastar inferencia en documentación derivable. No declarar hitos completados por desaparición de una sesión.
- AS.02 espera revisión externa; no modificar la planificación original ni avanzar a AS.03.

## AS.02

- Persistencia local versionada en XDG para registro de proyectos, settings, snapshots y operaciones objetivas. Sin base de datos ni almacenamiento dentro de este checkout.
- Importador v1 con esquema estricto, SafeLoader acotado, validación DAG/rutas/referencias/razonamiento, límites ZIP/carpeta y snapshots con hash. Los ejemplos mínimo/completo y el plan aprobado original validan sin migrar ni cambiar la planificación.
- API mutadora con Origin de UI y token local CSRF. Propuesta, autorización y worktree son fases distintas; se comprueban de nuevo proyecto, plan/hash, SHA, rama, remoto y destino antes de crear.
- Git consulta ramas y status sin fetch; worktree dedicado preserva el checkout habitual. Checkpoint autoriza árbol exacto, incluidos borrados; push exige SHA base/checkpoint/recovery registrado y bloquea efectos remotos adicionales. Revert clasifica el estado y bloquea mutaciones si requiere recuperación.
- AS.02.1 añade regresiones temporales de Git; `./scripts/check.sh` pasa con 88 pruebas backend, Ruff, TypeScript, oxlint, build y `git diff --check`. No hubo inferencia real. Los resultados completos están en `docs/implementation/AS.02.1.md`.
- Límites principales: no hay fetch autorizado, motor de ejecuciones, recuperación definitiva AS.05 ni UI final; el filtro de secretos es heurístico y no una garantía.
- Ver evidencia, criterios y comandos en `docs/implementation/AS.02.md` y `docs/implementation/AS.02.1.md`; esquema/ejemplos/límites en `docs/implementation/PLAN_FORMAT_V1.md`.
