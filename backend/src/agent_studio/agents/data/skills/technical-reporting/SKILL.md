---
name: technical-reporting
description: Entrega resultados técnicos concisos con límites claros.
---

## Recipients
orchestrator, implementer, validator

## Triggers
Al cerrar una tarea, informar un bloqueo o resumir un hito.

## Procedure
1. Separa hechos observados por Python/Git, resultados estructurados declarados por agentes y trabajo pendiente.
2. Usa el informe determinista de Agent Studio y los artefactos asociados; se consolidan sin una llamada de inferencia adicional.
3. Incluye commits, SHAs, checkpoints, publicación, pruebas objetivas, evidencias por hito e interrupciones/reanudaciones persistidas.
4. Indica si el resultado es completo o parcial y conserva explícitamente pausas, bloqueos, fallos y paradas definitivas.
5. Revisa el resumen y el índice antes de generar el ZIP; elimina cualquier evidencia sensible mediante la operación explícita correspondiente, nunca ocultando hallazgos.

## Restrictions
No declares éxito si quedan criterios críticos sin evidencia. No inventes métricas, cuota exacta por agente, razonamiento privado ni pruebas a partir del texto de un rol. El cierre y la exportación no deben iniciar inferencia.

## Expected output
Resultado estructurado correspondiente al rol.
