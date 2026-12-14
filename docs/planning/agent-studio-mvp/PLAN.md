# Agent Studio — Plan de implementación del MVP

**Versión:** 1.0 · 15/12/2026 · planificación inicial aprobada en conversación, pendiente de validación técnica durante la implementación.

## Objetivo
Construir una aplicación local de escritorio mediante interfaz web que transforme planificaciones de software preparadas con ChatGPT en implementaciones autónomas, revisadas y publicadas en una rama autorizada de GitHub. Evitar el ciclo manual de copiar prompts e informes y reducir la pérdida de contexto de sesiones extensas. No se busca crear un IDE ni un motor de IA alternativo a Codex.

## Principios
1. Calidad y fiabilidad antes que ahorro de cuota; High como referencia, Medium cuando baste, Extra High cuando esté justificado.
2. Codex nativo primero. Tres roles: Orchestrator, Implementer y Validator. Contextos independientes y Orchestrator nuevo por hito.
3. La planificación humana define requisitos, arquitectura, restricciones y aceptación. Los agentes deciden detalles de implementación, no cambios de alcance.
4. Python/JS, Git y Playwright resuelven lo mecánico. No usar inferencia para estado, cuotas, selección de hitos, captura de evidencias, notificaciones ni generación mecánica de informes.
5. Autonomía sin aprobaciones ordinarias, autorizada al inicio. Permisos explícitos, trabajo aislado por rama/worktree y sin producción ni merge automático.
6. Local, simple, persistencia legible, sin DB propia ni infraestructura externa. Interfaz oscura cuidada, compacta y profesional.
7. Solo GPT-6 Luna con la suscripción existente; sin API de pago, Fast, créditos adicionales ni cambios de modelo automáticos. La cuota incluida sí se consume cuando hay inferencia. Objetivo de coste adicional: 0 €.

## Repositorio y desarrollo inicial (bootstrap)
- Repositorio: https://github.com/Mario-Gijon/agent-studio.git (público).
- Directorio de Mario: `~/Documents/Proyectos/AgentStudio`.
- Base observada: `main`, commit inicial `57e76faac39aa8a558fd037e9de107f8f814c421`. Comprobar el HEAD real antes de actuar; no resetear a ese SHA si ya hay trabajo.
- Rama de desarrollo propuesta: `feat/agent-studio-mvp`. No modificar `main`. Usar el worktree de desarrollo existente si corresponde y está autorizado; no cambiar de rama con cambios ajenos ni crear un worktree duplicado para la misma rama.
- Hasta que exista el motor, Mario lanza Codex manualmente por hito, con GPT-6 Luna y el esfuerzo `bootstrap_reasoning` indicado en `plan.yaml`. ChatGPT revisa commits/diffs y evidencias antes de autorizar el siguiente. Los perfiles `reasoning` del YAML son para una futura ejecución con Agent Studio; no implican lanzar tres agentes durante el bootstrap.
- Guardar una copia de esta planificación en `docs/planning/agent-studio-mvp/` sin reescribir decisiones originales. Actualizar decisiones nuevas en `docs/implementation/DECISIONS_LOG.md` y estado en `docs/implementation/STATUS.md`. Informe por hito en `docs/implementation/AS.XX.md`.
- Tras cada hito: pruebas, revisión local, commit de archivos propios, push normal a la rama autorizada, comprobación del SHA remoto, informe con limitaciones. No incluir logs personales, tokens, datos de cuenta ni archivos de otros proyectos. No avanzar sin autorización en bootstrap.

## Hoja de ruta (secuencial)
AS.01 infraestructura/Codex → AS.02 proyectos/planes/Git → AS.03 agentes/skills/hooks → AS.04 cuotas/interrupciones → AS.05 ejecución autónoma → AS.06 UI → AS.07 evidencias → AS.08 validación integral → AS.09 instalación/documentación.

## Definition of Done
Criterios del hito cubiertos por pruebas/evidencias; comandos obligatorios superados o bloqueos explícitos; sin regresiones importantes conocidas; arquitectura y restricciones respetadas; documentación afectada actualizada; revisión independiente en ejecuciones Agent Studio; identidad del árbol de código validado comprobada; commit/push verificados si autorizados. Un fallo de publicación no invalida el resultado técnico, pero impide declarar la entrega publicada. No declarar completado algo no comprobado. Para bootstrap, la aprobación final de cada hito corresponde a Mario/ChatGPT tras revisar el informe y el diff.

## Documentos
- `REQUIREMENTS.md`: alcance y criterios globales.
- `ARCHITECTURE.md`: componentes, integración y datos locales.
- `CONSTRAINTS.md`: permisos y seguridad.
- `DECISIONS.md`: acuerdos y cuestiones pendientes.
- `FEASIBILITY.md`: evidencias previas y prueba mínima necesaria.
- `AGENT_CONFIGURATION.md`: roles, skills y hooks.
- `WORKFLOW.md`: ciclo de ejecución y recuperación.
- `QUOTA_POLICY.md`: modelo, esfuerzos y presupuesto.
- `PLAN_FORMAT.md`: contrato preliminar de importación.
- `UI_DESIGN.md`: especificación visual.
- `TESTING.md`: estrategia de pruebas.
- `CHATGPT_GUIDE.md`: guía reutilizable inicial, a consolidar en AS.09.
- `plan.yaml` y `milestones/`: planificación estructurada y especificaciones.

## Resultado final
Aplicación funcional instalada en Omarchy, con interfaz que permita registrar proyectos, importar planes, seleccionar rama, autorizar permisos y presupuesto, ejecutar y supervisar, pausar/reanudar, recuperar desde puntos Git y exportar evidencias; documentación de usuario y de planificación reutilizable desde otros chats. El formato del presente ZIP es un borrador v1 que AS.02 deberá validar y adoptar o migrar explícitamente; no se presume compatibilidad con una aplicación aún inexistente.
