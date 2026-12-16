# DEMO.01 — Operaciones esenciales de tareas

## Objetivo

Implementar el módulo `task_core.py` con operaciones deterministas para una lista de tareas.

## Alcance autorizado propuesto

- Crear `task_core.py`.
- No modificar `acceptance_tests/`, este plan ni `README.md`.
- No añadir dependencias externas, servicios, configuración global ni acceso de red.

## Contrato de aceptación

- `add_task(tasks, title, *, task_id)` devuelve una lista nueva y añade `{id, title, completed}`.
- El título se recorta; un título vacío o un ID duplicado se rechaza.
- `set_completed(tasks, task_id, completed)` devuelve una lista nueva, cambia solo la tarea indicada y rechaza IDs desconocidos o valores `completed` que no sean booleanos.
- `filter_tasks(tasks, status="all")` conserva el orden y admite `all`, `open` y `done`; estados desconocidos se rechazan.
- Las funciones no mutan las listas ni los diccionarios recibidos.

## Validación

Ejecutar el comando obligatorio `acceptance-core`. Los tests versionados en `acceptance_tests/test_core.py` son independientes del código del hito y no forman parte del ámbito de escritura propuesto.
