# AS.07 — Playwright, evidencias y resultados

**Bootstrap:** High. Dependencias: AS.03, AS.05, AS.06. Requisitos FR-16/17/18.

## Objetivo
Obtener evidencias reproducibles para revisión externa y facilitar entrega de ejecuciones.

## Implementación
- Integrar Playwright como scripts reutilizables de browser-testing/evidence-capture: headless por defecto, modo visible opcional, navegación a URL de desarrollo autorizada, consola/red, overflow y screenshots por viewport. Usar contextos aislados, timeouts, teardown de navegadores/servicios propios; no tocar navegadores personales ni sesiones externas. Instalación local de navegador/deps sin sudo automático.
- Permitir referencias visuales del plan y selección de evidencias por hito. No enviar automáticamente imágenes a IA; solo si agente necesita interpretarlas. No capturar datos reales sensibles sin autorización.
- Consolidar informes de Implementer/Validator/Orchestrator y resultados deterministas (exit codes, SHA, estado, limitaciones, uso observado). Generar FINAL_REPORT.md, SUMMARY.md, git.json, usage.csv, tests, capturas e índice de evidencias, incluidas ejecuciones pausadas/bloqueadas; sin inventar resultados. Informes narrativos producidos como parte del trabajo, sin agente de documentación.
- Exportación ZIP desde historial/detalle, validación de rutas y sanitización, excluir credenciales, logs crudos y datos ajenos por defecto. Informes legibles y rutas relativas. Integrar UI, ver resultados/capturas y exportar. No publicar automáticamente imágenes privadas.
- Notificación Linux `notify-send` al completar, bloqueo o presupuesto; deduplicar y no bloquear ejecución por fallo de notificación. Mostrar estado también en UI.

## Criterios de aceptación
- AS07-AC01: scripts Playwright prueban página local de fixture, detectan errores y capturan resoluciones solicitadas; cierre de recursos propios. Visible opcional documentado y probado si entorno lo permite.
- AS07-AC02: evidencias por hito configurables; sin imágenes en tareas backend por defecto ni inferencia por capturas.
- AS07-AC03: ZIP válido para ejecución completada y bloqueada, contiene informes, pruebas, SHA y consumo observado, no secretos/logs privados; UI descarga archivo real.
- AS07-AC04: notificación en eventos relevantes, fallo local no invalida estado.
- AS07-AC05: pruebas de scripts, exportación, sanitización, rutas y UI; screenshots de interfaz actual y diff check.

## Entrega
ZIP de ejemplo sintético, capturas, plantillas, scripts y pruebas, informe de hito y SHA.
