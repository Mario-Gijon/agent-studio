# Estado de implementación

**Hito actual:** AS.01.1 — Consolidación del runtime supervisado

**Estado:** implementación y comprobaciones terminadas; pendiente revisión externa. AS.01 se puede cerrar como infraestructura supervisada con los límites de `AS.01.1.md`. No empezar AS.02 sin autorización explícita.

**Rama:** `feat/agent-studio-mvp`

**SHA revisado de entrada:** `7836e4c451c911e179f95f3c72ab4419b3fdf12b`

**Base de main:** `57e76faac39aa8a558fd037e9de107f8f814c421` (sin cambios)

## Resultado

- Adaptador JSON-RPC con desconexión y fallos observables, colas acotadas que invalidan continuidad, solicitudes entrantes asíncronas y limpieza de tareas propias.
- Registro de sesiones y turnos propios, validación de modelo/tier/workspace/permisos, ownership estricto, preflight de cuenta/cuota/modelo, concurrencia global inicial de dos turnos y cancelación comprobada por evento terminal más estado real.
- Prueba real: dos sesiones efímeras y workspaces distintos, dos turnos nuevos con Luna/esfuerzo bajo, dos archivos autorizados, atribución de eventos aislada y una interrupción confirmada; la otra sesión concluyó sin afectación.
- Multi-agent nativo se desactiva por flags de proceso y config de hilo. El CLI listó ambas funciones como `false`; la respuesta App Server no expone el estado de feature del hilo y no se hizo una prueba conductual. Autonomía bloqueada.
- `./scripts/check.sh`: 35 pruebas backend, Ruff, typecheck, oxlint, build y `git diff --check` correctos. Diagnóstico real por backend y proxy frontend; procesos propios cerrados. Node 22 no estaba disponible; no se instaló.

## Continuidad

- Leer `AGENTS.md`, `README.md`, `docs/implementation/AS.01.1.md` y los documentos aprobados pertinentes antes del siguiente hito.
- AS.03: roles/perfiles y contextos independientes. AS.04: presupuesto completo, persistencia y recuperación. AS.05: supervisor/motor solo tras resolver controles. AS.07: UI/streaming final. AS.08: continuidad/compactación e informes objetivos.
- La fuente objetiva debe ser eventos, estados, respuestas de herramientas, Git y scripts. No gastar inferencia en documentación derivable. No declarar hitos completados por desaparición de una sesión.
- Esperar revisión externa; no modificar la planificación original ni avanzar a AS.02.
