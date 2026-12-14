# AS.02 — Proyectos, planificación y Git

**Bootstrap:** High. Dependencia: AS.01. Requisitos FR-01/02/03/04/12/13; NFR-02/03.

## Objetivo
Preparar ejecuciones sin inferencia: registrar proyectos, validar plan, seleccionar rama/base/remoto, crear worktree y disponer de puntos de recuperación.

## Implementación
- Persistencia XDG de proyectos y configuración con escritura atómica y esquema sencillo. Validar que la ruta canónica es un repo Git local; registrar identidad, no duplicar checkout por alias. Consultar ramas locales/remotas, SHA, estado y remotos. Fetch explícito si necesario, sin modificar checkout habitual.
- Importar ZIP/carpeta con snapshot, hash y diagnóstico. Implementar esquema JSON de `plan.yaml` v1, safe YAML, controles de archivo/volumen/rutas y validación semántica (IDs, DAG, referencias, esfuerzos, comandos). Mantener compatibilidad con el presente ZIP o documentar migración y validar nuevo ejemplo. No inferencia, comandos ni hooks durante importación.
- Preparar autorización efectiva: selección de base, rama nueva (default) o rama de trabajo existente, remoto, worktree dedicado. No sobrescribir cambios ajenos ni usar rama ocupada; informar alternativa. Bloquear main/protegidas como objetivo. Registrar SHA base y remoto inicial, sin force push. Crear worktree solo al autorizar, no al importar.
- Implementar funciones Git deterministas para diff/status, checkpoint, commit de archivos autorizados, push normal y verificación remota; protección ante divergencia. Recuperar por nueva rama desde SHA validado o revert explícito en worktree propio, abortar si conflicto, preservar cambios. No implementar editor de conflictos ni merge.
- Contratos backend para proyectos, planes, ramas y preparación/recuperación; controles locales de AS.01. Estado de ejecución mínimo reutilizable en AS.05.

## Criterios de aceptación
- AS02-AC01: plan mínimo y completo válidos, incluido este plan/migración; rechazar ZIP traversal/symlinks, YAML inválido, ciclos, IDs duplicados, rutas ausentes y esfuerzo incoherente.
- AS02-AC02: registrar/listar varios repos temporales sin alterarlos; elegir local o remote-tracking ref y resolver SHA.
- AS02-AC03: nueva rama y continuación válida en worktree; checkout habitual/dirty worktree intactos; rama ocupada se rechaza sin pérdida.
- AS02-AC04: crear checkpoint, push normal a remoto bare y verificar SHA; divergencia bloquea sin force; recuperar nueva rama desde checkpoint y revert explícito no destructivo.
- AS02-AC05: el plan no puede autoautorizar permisos/push; no inferencia durante todas estas operaciones.
- AS02-AC06: tests unitarios/integración, build/typecheck si afectado y diff check; esquema y ejemplos coherentes.

## Entrega
Esquema, ejemplos, APIs, pruebas con repositorios temporales, informe y SHA. Sin UI final ni motor autónomo. No usar repos reales de Mario como fixtures.
