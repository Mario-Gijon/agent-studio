# DEMO.02 — Persistencia local y CLI

## Objetivo

Añadir `task_store.py` y `task_cli.py` para usar las operaciones de `DEMO.01` en una pequeña CLI con archivo JSON local.

## Dependencia y alcance autorizado propuesto

- Requiere `DEMO.01` validado y checkpoint local.
- Crear `task_store.py` y `task_cli.py`; no modificar `task_core.py` salvo corrección aprobada y acotada.
- No modificar `acceptance_tests/`, este plan ni `README.md`.
- No añadir dependencias externas, servicios, configuración global ni acceso de red.

## Contrato de aceptación

- `TaskStore(path).load()` devuelve una lista vacía si el archivo aún no existe.
- `TaskStore(path).save(tasks)` guarda y recupera las tareas en JSON UTF-8.
- Un archivo inválido produce un error controlado y no se sobrescribe durante una lectura.
- `task_cli.py --file <ruta> add <título>` añade una tarea y devuelve su identidad y campos en JSON.
- `task_cli.py --file <ruta> list --filter all|open|done` devuelve las tareas en orden estable.
- `task_cli.py --file <ruta> complete <id>` marca la tarea y persiste el cambio.
- El flujo funciona entre procesos CLI separados y solo escribe en el archivo indicado.

## Validación

Ejecutar el comando obligatorio `acceptance-all`, que incluye ambas suites. Los tests versionados en `acceptance_tests/` quedan fuera del ámbito de escritura propuesto.
