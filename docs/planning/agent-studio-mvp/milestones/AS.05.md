# AS.05 — Motor de ejecución autónoma

**Bootstrap:** Extra High. Dependencias: AS.02, AS.03, AS.04. Requisitos FR-05/06/07/09/10/11/12/15.

## Objetivo
Ejecutar varios hitos autorizados sin intervención entre ellos, conservando calidad, presupuesto y estado.

## Implementación
- Supervisor Python determinista: una ejecución activa y un hito listo por vez, orden topológico estable, máquina de estados, bloqueo de escritor y persistencia atómica. Validar autorización, plan hash, base, ramas, modelo, perfiles y cuota antes de cada inicio.
- Crear nueva sesión Orchestrator por hito, enviar documentos relevantes y estado previo conciso. Usar subagentes nativos o alternativa acotada acordada; no rediseñar coordinación innecesariamente. Implementer/Validator normalmente secuenciales; máximo dos subagentes activos y profundidad 1 si se puede imponer. No permitir edición concurrente de archivos ni revisar árbol mutable.
- Handoff estructurado, veredictos y corrección: dos ciclos completos por defecto, escalada inicial→máximo una vez con razón, errores transitorios acotados, bloqueo por decisiones fuera de alcance. No avanzar con BLOCKED/INCOMPLETE o validación fallida.
- Cierre determinista: recoger pruebas requeridas (comandos autorizados, exit code), validar entregables/huella del árbol, comprobar que coincide con lo aprobado, commit y push por hito si autorizado, SHA remoto; conservar resultado si push falla, bloquear continuación según política. No ejecutar commit/push si plan no autorizado. Nuevo hito sin inferencia para selección. Informes mínimos y eventos de transición reales.
- Integrar pausa/stop/presupuesto con cancelación y reconciliación al reiniciar. Preservar cambios sin limpiar worktree automáticamente. Manejar crash entre commit/push/persistencia sin duplicar operaciones. Publicar estados y eventos API para UI; no usar IA para status.

## Criterios de aceptación
- AS05-AC01: prueba de integración simulada de al menos tres hitos dependientes, completados sin intervención; sesión raíz distinta por hito y Validator independiente.
- AS05-AC02: corrección exitosa, límite agotado, bloqueos y fallos de pruebas detienen o corrigen correctamente; no publicar falsos éxitos.
- AS05-AC03: política de razonamiento y presupuesto se verifica al iniciar; cancelación no permite nuevos trabajos; evento de estado procede de realidad observable.
- AS05-AC04: commit/push solo árbol aprobado, rechazo de cambios posteriores, remoto divergente, reanudación tras commit parcial sin duplicar.
- AS05-AC05: restart/pausa/reanudar preservan último SHA validado, cambios y hallazgos; si estado no reconciliable, notificar/bloquear.
- AS05-AC06: tests unitarios e integración con servidor simulado y repos temporales. No necesidad de inferencia real repetitiva.

## Entrega
Núcleo funcional vía API/diagnóstico, máquina de estados documentada, informes mínimos, pruebas y SHA. UI final y exportación completa en hitos posteriores.
