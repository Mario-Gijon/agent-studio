# Flujo autónomo y estados

1. Mario y ChatGPT inspeccionan repo, acuerdan funcionalidad, arquitectura, edge cases, criterios, pruebas, hitos y razonamiento. Generan ZIP.
2. Importación segura, snapshot y hash del plan. Validación YAML, documentos, DAG, niveles, rutas, referencias y comandos. Sin inferencia ni ejecución de comandos importados.
3. Configuración y autorización: repo, SHA base, rama nueva/existente, remoto, worktree, push, permisos, presupuesto, margen, notificaciones. Comprobar cambios ajenos, ramas ya ocupadas, modelo/cuotas y disponibilidad de herramientas.
4. Backend elige primer hito listo por orden del manifiesto (un hito activo). Inicia Orchestrator nuevo con objetivo general, hito, criterios, documentos pertinentes, SHA y resumen de hitos previos. Los agentes consultan archivos bajo demanda.
5. Orchestrator delega Implementer; este desarrolla, prueba y entrega informe. Validator independiente revisa diff/código contra criterios, pruebas y evidencias. No recibe chat completo del Implementer.
6. Si CHANGES_REQUIRED, trasladar hallazgos al Implementer y revalidar. Máximo dos ciclos completos por defecto, configurable. Errores transitorios con reintento acotado, no confundir con ciclos. Si BLOCKED/INCOMPLETE persistente, requisito contradictorio, cambio arquitectónico o permiso fuera de alcance, conservar y notificar.
7. Antes de cerrar, backend verifica veredicto, evidencia obligatoria, pruebas, SHA/huella del árbol, ausencia de cambios no revisados y política. Commit/push si autorizado, verificar remoto. Registrar checkpoint, publicar solo artefactos revisados; logs y screenshots locales por defecto. Si push falla, estado separado de publicación y no afirmar entrega publicada.
8. Repetir con nuevo Orchestrator hasta completar todos los hitos. El último incluirá validación integral adecuada al proyecto. Generar informe final, ZIP y notificación. Revisión externa de Mario/ChatGPT antes de merge.

## Estados mínimos
Ejecución: READY, RUNNING, STOPPING, PAUSED, BLOCKED, FAILED, COMPLETED, CANCELLED, INTERRUPTION_UNCONFIRMED. Hito: PENDING, IMPLEMENTING, VALIDATING, CORRECTING, READY_TO_PUBLISH, COMPLETED, BLOCKED, FAILED, PAUSED. Separar estado de publicación (no autorizada/pendiente/publicada/error). COMPLETED solo si Definition of Done y política de publicación se cumplen. UI muestra estados observados, no estimaciones de porcentaje de código; progreso = hitos completados/total.

## Pausa y recuperación
Pausa solicita interrupción y conserva progreso; detener cancela la ejecución sin destruir cambios, con opción de nueva ejecución desde checkpoint. Guardar identificadores de sesiones, hito/fase, intentos, política, SHA, worktree, archivos/entregables, hallazgos y snapshots. Tras reinicio reconciliar sesiones, árbol Git, último checkpoint y estado; no repetir commit/push sin verificar. Si hay agentes aún activos, no lanzar otro sobre el mismo worktree. Reanudar sesión existente si compatible y útil, o iniciar nueva con contexto mínimo. No considerar el texto de un agente como prueba de que una acción ocurrió. Si archivos cambiaron tras validación, invalidar aprobación.

## Resultados
```
results/
  FINAL_REPORT.md
  SUMMARY.md
  git.json
  usage.csv
  milestones/<id>/IMPLEMENTATION.md
  milestones/<id>/VALIDATION.md
  milestones/<id>/tests.json
  screenshots/<id>/...
  validation/...
```
Informes concisos con criterios verificados, comandos/exit codes, hallazgos, limitaciones, commit/SHA y evidencia relativa. ZIP por ejecución con resultados de interés y snapshot del plan si autorizado; excluir secretos, raw auth, logs completos y otros datos por defecto. Exportación accesible también si ejecución pausada/bloqueada. No subir automáticamente capturas privadas al remoto. Notificación local por estado terminal/bloqueo/presupuesto; un fallo de notificación no invalida código.
