# AS.02 — Proyectos, planificación y Git

**Estado:** implementación y validación local terminadas; revisión externa pendiente. AS.01 queda aceptado como infraestructura supervisada tras la corrección de concurrencia `c125694`.

## Resultado

- Registro versionado de proyectos y settings JSON en rutas XDG separadas, con bloqueo de archivo, escritura temporal + `fsync` + `replace`, permisos privados y validación estricta al cargar. Retirar un proyecto conserva su contenido.
- Importación ZIP/carpeta v1 con límites antes de almacenar, SafeLoader acotado, esquema JSON estricto, validación semántica y snapshot reproducible. El plan aprobado original se valida sin migración; no se modificó `docs/planning/`.
- Consultas Git locales sin fetch: identidad de checkout/worktree, ramas, referencias remotas conocidas, remotos saneados, SHA, estado y diff. El runner no usa shell, tiene timeouts y salida limitada; desactiva hooks y external diff/textconv.
- Propuesta/confirmación separadas para crear worktrees. La huella liga proyecto, snapshot/hash, referencia/SHA base, rama, remoto, worktree, configuración de permisos, modelo, razonamiento y comandos propuestos. Antes de crear se repiten las precondiciones. La rama debe estar libre y no protegida.
- Checkpoint por lista explícita de archivos y huella de contenido/estado; push mediante vista previa, comparación con el remoto real, fast-forward normal y lectura de verificación. Recuperación por rama nueva desde SHA registrado o `git revert` en el worktree propio; ante conflicto, aborta y conserva recursos.
- API mutadora exige Origin local aprobado y token CSRF aleatorio en XDG_CONFIG_HOME, separado de Codex. CORS no se usa como autorización. Los comandos del plan nunca se ejecutan.

## Persistencia y contratos

| Datos | Ubicación predeterminada |
| --- | --- |
| Settings y token local | `$XDG_CONFIG_HOME/agent-studio/` |
| Proyectos y operaciones objetivas | `$XDG_DATA_HOME/agent-studio/` |
| Snapshots | `$XDG_DATA_HOME/agent-studio/projects/<project-id>/plans/` |
| Worktrees administrados | `$XDG_DATA_HOME/agent-studio/worktrees/<project-id>/` |

Archivos principales: `projects.json`, `operations.json`, `settings.json`, `local-api-token`, `plans.json` por proyecto y snapshots de solo lectura lógica. No se guardan credenciales Codex ni se usa una base de datos. Estado de operaciones y snapshots sobreviven el reinicio del backend; la persistencia definitiva de ejecuciones es AS.05.

API principal: `/api/v1/projects`, `/api/v1/projects/{id}`, `/plans`, `/preparations`, `/preparations/{id}/worktree`, `/checkpoint-preview`, `/checkpoints`, `/push-preview`, `/push` y `/recoveries/*`. Se mantiene el panel AS.01; no se creó la UI definitiva.

## Verificación

- Planes: ejemplo mínimo, ejemplo completo y planificación original validados; importación ZIP/carpeta, duplicados YAML, anchors, traversal, symlinks, colisiones, tamaño, referencias, IDs, DAG, razonamiento y alteración de snapshot cubiertos.
- Git: fixtures temporales y remotos bare. Registro idempotente por ruta canónica, SHA/ref local y remote-tracking, worktree nuevo y continuación, checkout habitual dirty preservado, rama ocupada/protegida, checkpoint literal selectivo, hook desactivado, push y SHA remoto, divergencia bloqueada, rama de recuperación y revert/conflicto abortado.
- API: token/Origin, registro, importación inert, comandos no ejecutados, `auto_push` sin autorización, confirmación y creación de worktree.
- Sin inferencia real. Las consultas existentes de cuenta/modelo/cuotas no se transformaron en operaciones de ejecución.
- `./scripts/check.sh`: 72 pruebas backend, Ruff, typecheck, oxlint, build y `git diff --check` correctos. La API arrancó en loopback y las lecturas de estado, autenticación, catálogo GPT-6 Luna y ventanas de cuota devolvieron datos disponibles; el proceso y su App Server se cerraron. La evidencia se limita a disponibilidad, sin guardar ni publicar valores de cuenta o cuota. Ninguna consulta inició un turno de inferencia.

## Límites que continúan

- No se implementa fetch. Si un remoto avanzó a un SHA que no existe localmente, el push se bloquea; refrescar referencias debe ser una acción explícita posterior. No se infiere que una referencia remota local vieja sea el estado actual.
- La comparación de credenciales por nombre/extensión y patrones de contenido es una defensa preventiva, no un detector exhaustivo. El usuario debe revisar el diff autorizado antes del checkpoint y del push.
- Un worktree no es un sandbox de seguridad. Las operaciones de esta fase las ejecuta Python/Git; no arranca agentes ni valida comandos del plan.
- Los estados JSON tienen límite de 64 MiB y el log objetivo 100.000 eventos; al llegar al límite una operación que necesite agregar datos falla sin truncar silenciosamente.
- La API debe arrancarse con los comandos del proyecto, que enlazan sólo `127.0.0.1`. El token/origin limita mutaciones desde navegador, no sustituye el bind local.

## Evaluación individual

- **AS02-AC01 — Cumplido:** ambos ejemplos y el plan original validan; ZIP/YAML/semántica y snapshot tienen pruebas.
- **AS02-AC02 — Cumplido:** varios repos temporales, alias symlink, refs locales/remotas y SHA se verifican sin cambiar el checkout ni hacer fetch.
- **AS02-AC03 — Cumplido:** rama nueva y continuación en worktree, árbol habitual dirty intacto y rama ocupada/protegida rechazada.
- **AS02-AC04 — Cumplido:** checkpoint selectivo, push normal a bare con SHA comprobado, remoto divergente bloqueado, rama de recuperación, revert y conflicto abortado.
- **AS02-AC05 — Cumplido:** importación no ejecuta comandos ni crea recursos; ningún campo del plan autoriza push/merge; sin inferencia.
- **AS02-AC06 — Cumplido:** 72 pruebas backend, incluidas las regresiones AS.01.1; Ruff; typecheck; oxlint; build; `git diff --check`; y, tras staging, `git diff --cached --check`.

## Continuidad

AS.03 define roles y handoffs, sin autonomía hasta validar controles. AS.04 sigue siendo responsable de cuotas y presupuesto. AS.05 debe usar estos contratos, pero implementará la persistencia/supervisión definitiva y estados de ejecución. AS.06 puede consumir los endpoints con una UI posterior. No avanzar a AS.03 antes de revisión externa de esta rama.
