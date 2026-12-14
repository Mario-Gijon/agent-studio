# AS.03 — Agentes, skills y hooks

**Bootstrap:** Extra High. Dependencias: AS.01, AS.02. Requisitos FR-06/07/11/18.

## Objetivo
Crear equipo reutilizable con tres roles, contexto selectivo, herramientas concretas y configuración comprobada con el adaptador de AS.01.

## Implementación
- Redactar instrucciones permanentes de Orchestrator, Implementer y Validator según AGENT_CONFIGURATION.md. Modelos Luna, perfiles por esfuerzo permitido, roles/entregables, restricciones, no recursión y no autoaprobación. El Orchestrator es sesión raíz por hito, no un cuarto agente.
- Crear las 13 skills previstas, breves, con disparadores y procedimientos. Incluir scripts y plantillas reutilizables donde aporten valor: resultados de comandos, chequeos de diff/entregables, reportes estructurados; preparar interfaces para scripts Playwright de AS.07. No afirmar que browser tools funcionan antes de implementarlas. No repetir conocimiento general del modelo.
- Configurar roles/perfiles/skills/hooks en ámbito aislado de ejecución, sin cambiar ~/.codex ni otras sesiones. Resolver instalación/configuración exactas con contrato y evidencia AS.01. Validar confianza de hooks. Usar eventos nativos antes que hooks; documentar hooks omitidos y motivo.
- Contrato de tarea/handoff: id hito, objetivo, referencias, criterios, restricciones, SHA base, directorios, esfuerzo/política. Resultado Implementer y Validator con veredicto, hallazgos, pruebas y evidencia; aprobación vinculada al árbol. Contexto independiente y solo información necesaria. Verificar cambios de Validator (pruebas/evidencia sí, producción no); restricciones por rol nativo no son aislamiento si hereda permisos.
- Probar configuración/selección y políticas con fixtures; prueba real focal solo para dudas de AS.01 no resueltas. Preferir nativo; si límites de esfuerzo/modelo/interrupción no se pueden hacer cumplir, usar alternativa de sesiones supervisadas acotada, documentada y sin crear framework. No habilitar política insegura por defecto.

## Criterios de aceptación
- AS03-AC01: tres roles efectivos, sin perfiles no autorizados y todos Luna; selección de esfuerzo real comprobable o alternativa supervisada.
- AS03-AC02: contexto independiente Implementer/Validator y handoff mínimo; no dependencia del chat completo.
- AS03-AC03: perfiles de permiso no interactivos disponibles; límites y herencia demostrados/documentados; no elevación automática.
- AS03-AC04: catálogo de 13 skills con instrucciones útiles, scripts/plantillas probados donde existen; hooks mínimos, sin llamadas de IA por seguimiento.
- AS03-AC05: resultados estructurados con cuatro veredictos y hallazgos reproducibles; detección de modificaciones no autorizadas del Validator.
- AS03-AC06: tests de configuración, límites de perfiles, contexto/handoff y scripts; sin cambios globales. Pendientes críticos bloquean AS.05 hasta resolver.

## Entrega
Configuración versionada, skills/hooks, plantillas, pruebas y justificación de ruta nativa/supervisada. No motor multi-hito ni ejecución prolongada aún.
