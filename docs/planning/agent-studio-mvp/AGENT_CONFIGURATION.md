# Equipo de agentes, skills y hooks

## Roles y contratos
**Orchestrator** (sesión principal nueva por hito): lee objetivo, especificación, restricciones, aceptación, SHA base y estado relevante; delega solo trabajo necesario, elige perfiles autorizados, evita duplicar investigación, recibe resultados concisos y coordina correcciones. No implementa, cambia requisitos/arquitectura ni aprueba sin Validator. Comunica bloqueo y motivos de escalado. El backend elige siguiente hito, controla cuotas y publica.

**Implementer** (subagente o sesión independiente): explora código pertinente, conserva convenciones, reutiliza componentes, programa, crea pruebas preliminares, depura, actualiza docs afectadas y corrige hallazgos. No elimina/falsea pruebas, no introduce cambios de alcance, no se autoaprueba ni publica directamente. Entrega archivos modificados, pruebas y resultados, limitaciones, instrucciones de reproducción. En corrección recibe hallazgos concretos y contexto suficiente, no todas las conversaciones.

**Validator** (contexto independiente): lee criterios originales y código real, inspecciona diff contra SHA base, comprueba requisitos/casos límite, regresiones, seguridad, arquitectura y rendimiento pertinente; ejecuta pruebas y Playwright cuando se exige. Puede crear/mejorar pruebas y evidencias, no cambiar código de producción, no reducir cobertura para aprobar. Veredicto `APPROVED`, `CHANGES_REQUIRED`, `BLOCKED`, `INCOMPLETE`; sugerencias no bloqueantes separadas de hallazgos relevantes. Cada hallazgo: ID, criterio, severidad, archivo/línea si aplica, reproducción, esperado/real. Informe enlazado a identidad del árbol validado y pruebas. Si cambia código tras aprobación, revalidar. Permisos heredados en native: verificar diff del Validator y no prometer aislamiento técnico entre roles.

## Perfiles
Modelo único `gpt-6-luna`, tier normal. Perfiles de Implementer y Validator por esfuerzo autorizado (medium/high/xhigh; low si plan lo requiere). No seis agentes simultáneos: son perfiles. Generar solo perfiles permitidos por hito, confirmar comportamiento real del runtime. Orchestrator tiene esfuerzo inicial/máximo configurado por turno/sesión; si es necesario renovar, hacerlo mediante backend. Max profundidad 1 y dos subagentes activos como propuesta. Implementer/Validator normalmente secuenciales; paralelismo solo si tareas no compiten por archivos y no se revisa código mutable. No heredar conversaciones completas entre roles.

## Catálogo de skills inicial (procedimientos breves, no enciclopedias)
| Skill | Roles | Herramientas / resultado |
|---|---|---|
| milestone-execution | O/I/V | checklist de aceptación, comprobación de entregables |
| task-delegation | O | plantilla de tarea y handoff acotado |
| context-management | O/I/V | leer rutas relevantes, recuperar estado sin chat completo |
| software-development | I | convenciones, cambios pequeños, dependencias justificadas |
| frontend-development | I | componentes, a11y, responsive, estados |
| backend-development | I | contratos, errores, seguridad, validación |
| debugging | I/V | reproducción, causa raíz, regresión |
| automated-testing | I/V | ejecutar comandos, resultados/exit codes, timeouts |
| code-review | V | diff, requisitos, edge cases, hallazgos reproducibles |
| security-review | I/V | secretos, exposición, entradas y riesgos de dependencias |
| browser-testing | I/V | navegación, consola, red, overflow, test funcional |
| evidence-capture | I/V | screenshots por viewport, índice reproducible |
| technical-reporting | O/I/V | plantillas de informe breve con referencias a pruebas/SHA |

Cada skill: SKILL.md con frontmatter válido para versión de Codex, objetivo, disparadores, procedimiento, restricciones, salida; scripts, referencias y plantillas solo cuando aporten valor. Reutilizar scripts de Playwright y pruebas del proyecto, no generar cientos de utilidades ni cargar todas las skills permanentemente. Los scripts reutilizables se prueban sin modelo. Herramientas concretas antes de aumentar esfuerzo. Evolución de instrucciones y skills solo mediante cambios revisados/versionados, no autoaprendizaje.

## Hooks
Usar eventos App Server en lugar de hooks duplicados. Evaluar SessionStart/SubagentStart/SubagentStop/PreCompact/PreToolUse/Stop si los admite la instalación. Hooks locales de corta duración, sin inferencia: registrar transición que falte, preparar rutas, comprobar entregables o política cuando sea viable. No enganchar cada comando para solicitar resúmenes ni provocar bucles; salida acotada. Configuración de confianza explícita y aislada; no aprobar hooks ajenos automáticamente. Si no aportan valor o no están disponibles, documentar por qué no se instalan.

## Evidencias y reportes
Implementer: lista de cambios, pruebas preliminares, limitaciones. Validator: veredicto, criterios cubiertos, hallazgos, pruebas y huella del código. Orchestrator: resultado del hito, decisiones relevantes y bloqueos. Backend recopila metadatos/estados/ZIP sin llamada adicional. Los informes forman parte de las tareas de los agentes, no un cuarto agente ni una tarea periódica de resumen.
