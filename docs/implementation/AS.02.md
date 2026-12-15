# AS.02 — Proyectos, planificación y Git

**Estado:** implementación y validación local terminadas, incluidos los ajustes de revisión AS.02.1; revisión externa pendiente. AS.01 queda aceptado como infraestructura supervisada tras la corrección de concurrencia `c125694`.

## Resultado

- Registro versionado de proyectos y settings JSON en rutas XDG separadas, con bloqueo de archivo, escritura temporal + `fsync` + `replace`, permisos privados y validación estricta al cargar. Retirar un proyecto conserva su contenido.
- Importación ZIP/carpeta v1 con límites antes de almacenar, SafeLoader acotado, esquema JSON estricto, validación semántica y snapshot reproducible. El plan aprobado original se valida sin migración; no se modificó `docs/planning/`.
- Consultas Git locales sin fetch: identidad de checkout/worktree, ramas, referencias remotas conocidas, remotos saneados, SHA, estado y diff. El runner no usa shell, tiene timeouts y salida limitada; desactiva hooks y external diff/textconv.
- Propuesta/confirmación separadas para crear worktrees. La huella liga proyecto, snapshot/hash, referencia/SHA base, rama, remoto, worktree, configuración de permisos, modelo, razonamiento y comandos propuestos. Antes de crear se repiten las precondiciones. La rama debe estar libre y no protegida.
- Checkpoint por lista explícita, incluidos borrados rastreados en HEAD. La vista previa calcula el árbol Git efectivo en un índice temporal, capturando modos y normalización/filtros; el commit se crea desde ese árbol y solo se registra tras verificar árbol, padre y rutas.
- Push solo acepta el SHA base autorizado, un checkpoint propio con árbol verificado o un revert propio reconciliado, y exige que sea el HEAD del worktree. La publicación normal se limita a la rama autorizada; tags y recursión de submódulos se desactivan y configuración mirror, push-options o receive-pack personalizado se rechaza.
- Recuperación por rama nueva desde SHA registrado o `git revert` en el worktree propio. El resultado distingue revert completado, conflicto abortado y confirmado, fallo, aborto fallido y resultado ambiguo; si se requiere recuperación, bloquea otras mutaciones del worktree y conserva su estado.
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
- Git: fixtures temporales y remotos bare. Registro idempotente por ruta canónica, refs locales/remotas, worktrees y checkout dirty; checkpoint de nuevos, modificados, eliminados y renombrados como D+A; árbol exacto frente a transformaciones Git y carreras del índice; ramas protegidas vigentes; SHA no registrado bloqueado; tags/recursión/push-options/mirror y configuración cambiada comprobados; push remoto verificado; recuperación y estados de aborto.
- API: token/Origin, registro, importación inert, comandos no ejecutados, `auto_push` sin autorización, confirmación y creación de worktree.
- Sin inferencia real. Las consultas existentes de cuenta/modelo/cuotas no se transformaron en operaciones de ejecución.
- Validación inicial de AS.02: 72 pruebas backend y diagnóstico de loopback descritos en el commit de AS.02. Tras AS.02.1, `./scripts/check.sh` pasa con 88 pruebas backend, Ruff, TypeScript typecheck, oxlint, build de producción y `git diff --check`; ver las regresiones y el estado actual en `AS.02.1.md`. No se repitió el diagnóstico porque los cambios afectan únicamente al servicio Git. No hubo inferencia real.

## Límites que continúan

- No se implementa fetch. Si un remoto avanzó a un SHA que no existe localmente, el push se bloquea; refrescar referencias debe ser una acción explícita posterior. No se infiere que una referencia remota local vieja sea el estado actual.
- La comparación de credenciales por nombre/extensión y patrones de contenido es una defensa preventiva, no un detector exhaustivo. El usuario debe revisar el diff autorizado antes del checkpoint y del push.
- Los filtros Git de limpieza declarados por el repositorio pueden ejecutarse durante la vista previa y el checkpoint para calcular el árbol transformado. El resultado debe ser determinista entre ambas operaciones; ante diferencia se bloquea y se conserva el trabajo. Un checkpoint acredita únicamente la identidad del árbol registrado, no una aprobación del Validator ni calidad técnica; eso corresponde a AS.05.
- Los checkpoints históricos anteriores a la huella de árbol no son candidatos a publicación validada. Se requiere reconciliarlos o crear un checkpoint nuevo antes de publicar.
- Un worktree no es un sandbox de seguridad. Las operaciones de esta fase las ejecuta Python/Git; no arranca agentes ni valida comandos del plan.
- Los estados JSON tienen límite de 64 MiB y el log objetivo 100.000 eventos; al llegar al límite una operación que necesite agregar datos falla sin truncar silenciosamente.
- La API debe arrancarse con los comandos del proyecto, que enlazan sólo `127.0.0.1`. El token/origin limita mutaciones desde navegador, no sustituye el bind local.

## Evaluación individual

- **AS02-AC01 — Cumplido:** ambos ejemplos y el plan original validan; ZIP/YAML/semántica y snapshot tienen pruebas.
- **AS02-AC02 — Cumplido:** varios repos temporales, alias symlink, refs locales/remotas y SHA se verifican sin cambiar el checkout ni hacer fetch.
- **AS02-AC03 — Cumplido:** rama nueva y continuación en worktree, árbol habitual dirty intacto y rama ocupada/protegida rechazada.
- **AS02-AC04 — Cumplido:** checkpoint selectivo, push normal a bare con SHA comprobado, remoto divergente bloqueado, rama de recuperación, revert y conflicto abortado.
- **AS02-AC05 — Cumplido:** importación no ejecuta comandos ni crea recursos; ningún campo del plan autoriza push/merge; sin inferencia.
- **AS02-AC06 — Cumplido:** la ejecución inicial incluyó 72 pruebas; la suite actual tras AS.02.1 incluye 88, junto con Ruff, typecheck, oxlint, build y `git diff --check`. `git diff --cached --check` se confirma antes del commit.

## Continuidad

AS.03 define roles y handoffs, sin autonomía hasta validar controles. AS.04 sigue siendo responsable de cuotas y presupuesto. AS.05 debe usar estos contratos, pero implementará la persistencia/supervisión definitiva y estados de ejecución. AS.06 puede consumir los endpoints con una UI posterior. No avanzar a AS.03 antes de revisión externa de esta rama.
