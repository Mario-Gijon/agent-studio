# Guía para ChatGPT — preparar y revisar una implementación

Esta es una guía inicial de diseño; AS.09 la actualizará según el formato realmente implementado. En un chat nuevo, consultar la versión publicada en el repo https://github.com/Mario-Gijon/agent-studio y su `docs/CHATGPT_GUIDE.md`, `docs/PLAN_FORMAT.md`, esquema y ejemplos, no depender de memoria de chats.

## Preparación
1. Identificar proyecto, rama base y estado real (leer repo y documentación). Acordar objetivo, funcionalidad, restricciones, UX, arquitectura y viabilidad antes de programar. No inventar APIs o comportamiento del repo.
2. Definir hitos pequeños pero coherentes, dependencias, aceptación verificable, edge cases, fuera de alcance, pruebas y evidencia. Evitar microhitos que solo añaden coordinación.
3. Asignar esfuerzo inicial/máximo de los tres roles por hito: High referencia de programación/validación, Medium cuando tarea simple o coordinación, Extra High para riesgo/algoritmos/integraciones/revisión crítica. No usarlo para todo ni reducir calidad por cuota. Todos Luna. Dar procedimientos concretos y herramientas reutilizables; el agente sigue detectando riesgos no previstos.
4. Generar ZIP raíz con plan.yaml, PLAN.md y milestones/*.md, documentos generales y referencias si proceden, siguiendo el esquema real de la versión instalada. Incluir comandos reales de validación cuando sean conocidos, cwd y requisitos; no ejecutar comandos importados. Validar sintaxis, rutas, IDs y dependencias antes de entregar. No incluir credenciales, rutas de datos privados ni instrucciones para ampliar permisos por sí mismas.
5. Usuario importa, selecciona rama/remoto, presupuesto/permisos y autoriza. Agent Studio implementa, valida, publica y entrega. Si se bloquea, decidir corrección de plan o reanudación; no saltarse validación.
6. Revisar ZIP de resultados, rama y commits reales mediante GitHub, comparar requisitos/aceptación y evidencias. No aprobar solo por el informe de los agentes. Si requiere correcciones, generar plan acotado a hallazgos; merge solo con autorización humana.

## Petición reutilizable para un nuevo chat
«Vamos a implementar [objetivo] en [repositorio/rama] utilizando Agent Studio. Lee la guía ChatGPT, formato de planes, esquema y ejemplos de la versión que tengo instalada en Mario-Gijon/agent-studio. Primero acordamos viabilidad, requisitos, arquitectura y criterios de aceptación; después genera el ZIP compatible, con hitos y razonamiento por agente. No programes ni inicies la ejecución tú.»

## Entrega para revisión
«Agent Studio ha terminado (o está bloqueado). Revisa esta rama y este ZIP de resultados contra el plan original, inspecciona el código real y dime si se puede aprobar o qué corregir.»
