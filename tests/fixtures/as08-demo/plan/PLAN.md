# Tarea Clara

Plan v1 para una demostración desechable de Agent Studio. El proyecto no usa servicios externos ni dependencias de terceros. La aceptación se comprueba con la suite `acceptance_tests/` del repositorio temporal; esa carpeta queda fuera de los ámbitos de escritura que se autoricen a los roles.

El proyecto empieza sin `task_core.py`, `task_store.py` ni `task_cli.py`. Los agentes deben crear esos archivos durante los hitos aprobados de AS.08B.

## Hitos

1. `DEMO.01` implementa operaciones puras para crear, completar y filtrar tareas.
2. `DEMO.02` añade persistencia JSON local y una CLI pequeña. Depende de `DEMO.01`.

## Condiciones

- Destino propuesto: `feat/as08-demo-task-list`; base propuesta: `main`.
- Commit y push local por hito, únicamente tras el gate de validación y autorización humana vigente.
- Sin acceso de red para los roles, raíces adicionales, Full access, merge ni remoto GitHub.
- La política final de ámbitos, worktree y publicación debe revisarse y autorizarse en Agent Studio.
- El máximo propuesto es un ciclo de corrección por hito.
