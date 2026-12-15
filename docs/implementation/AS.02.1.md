# AS.02.1 — Ajustes de revisión y cierre de AS.02

**Estado:** correcciones implementadas y validadas localmente; revisión externa pendiente. Base revisada: `64b9d4f43d5eb6e0e692460524a0980102b93f54`.

## Correcciones

- Checkpoint admite archivos nuevos, modificados y eliminados rastreados en el HEAD revisado. Un borrado se identifica con su entrada blob/modo del árbol HEAD y se somete a la comprobación de contenido sensible; una ruta ausente sin entrada rastreada no queda autorizada. Un rename se expresa como una eliminación y una creación seleccionadas explícitamente.
- La vista previa calcula el tree SHA real con un índice temporal basado en el HEAD autorizado. Así se incluyen modos Git y conversiones/clean filters. El checkpoint bloquea el índice normal, vuelve a comparar el tree y crea el commit desde el tree SHA verificado mediante `commit-tree` y `update-ref` compare-and-swap. El commit solo se registra tras verificar árbol, padre, mensaje y rutas. Una discrepancia no recibe registro de checkpoint y requiere reconciliación.
- `main` y `master` permanecen siempre protegidas; la configuración puede añadir ramas. Un lock compartido con Settings impide que una actualización de política del API corra durante la creación de worktree, checkpoint, push o recuperación. Cada acción revalida la política actual.
- Push solo acepta el HEAD del worktree si es la base autorizada, un checkpoint propio con tree SHA verificado o un revert propio reconciliado. Commits externos/no registrados se bloquean. El push envía un único refspec de la rama elegida; desactiva mirror, tags automáticos, recursión de submódulos, firma y hook local `pre-push`. Se rechazan mirror, push-options y `receive-pack` personalizado. URL/configuración del remoto y SHA remoto se revisan de nuevo.
- Revert informa estados tipados: `completed`, `conflict_aborted`, `failed`, `abort_failed` y `ambiguous`. La confirmación de aborto exige HEAD original, ausencia de `REVERT_HEAD`/entradas no fusionadas y status limpio. `abort_failed` o `ambiguous` se persisten con `recovery_required=true`, aparecen en la preparación, permiten inspección y bloquean más mutaciones del worktree.

## Evidencia y validación

- Fixtures creados por las pruebas en directorios temporales; push probado contra remotos bare. Ningún repositorio real de usuario se usó como fixture.
- Las regresiones cubren borrado/rename, contenido sensible en un archivo borrado, modo ejecutable, normalización CRLF, cambios de worktree e índice entre preview/staging/commit, ramas protegidas cambiadas después de proponer, HEAD no registrado, configuración de push adversa/cambiada, tag y recursión, conflicto abortado, fallo de aborto, fallo ordinario y estado ambiguo.
- `pytest`: 88 pruebas backend pasaron, incluida la regresión de concurrencia AS.01.1. No hubo turnos de inferencia real: **0**.
- `./scripts/check.sh`: correcto. Pasaron 88 pruebas backend en Python 3.14.10, Ruff, TypeScript typecheck, oxlint, build de producción Vite y `git diff --check`. El diff staged se comprobará al preparar el commit.

## Límites

- Los filtros Git de limpieza declarados por el repositorio se ejecutan durante preview y staging; su salida debe ser estable entre ambas comprobaciones. Si difiere, se bloquea el checkpoint. La vista previa registra el árbol transformado, no una aprobación del Validator.
- El detector de secretos continúa siendo heurístico y los hooks del servidor remoto no son observables desde el cliente local. El push queda limitado al refspec solicitado y no activa opciones adicionales de push.
- Registros de checkpoint previos sin `tree_sha` se conservan y pueden leerse, pero no califican como SHA validado para publicación; se requiere reconciliación o un checkpoint nuevo.
- No se añadió fetch, UI, motor de ejecución, aprobación Validator ni autonomía. AS.03 sigue bloqueado hasta la revisión externa; AS.04 conserva presupuesto y controles completos.

## Reevaluación de AS.02

- **AS02-AC01 — Cumplido:** validación original y ejemplos v1, sin modificar la planificación; límites ZIP/YAML y referencias cubiertos.
- **AS02-AC02 — Cumplido:** registro y consulta de repositorios temporales, refs locales/remotas y SHA sin modificar checkouts.
- **AS02-AC03 — Cumplido:** worktree nuevo/continuado, checkout habitual dirty preservado, rama ocupada rechazada y política protegida revalidada.
- **AS02-AC04 — Cumplido:** checkpoint de adiciones/modificaciones/borrados, tree SHA exacto, push fast-forward normal verificado y recovery no destructivo con resultados observables.
- **AS02-AC05 — Cumplido:** el plan no autoautoriza ni se ejecuta; no hubo inferencia. Checkpoint es trazabilidad de árbol, no validación técnica.
- **AS02-AC06 — Cumplido:** 88 pruebas backend (incluidas las regresiones de AS.01.1 y AS.02.1), Ruff, TypeScript typecheck, oxlint, build de producción Vite y `git diff --check`; `git diff --cached --check` se confirmará antes del commit.
