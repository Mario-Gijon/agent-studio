# AS.09 — Instalación, documentación y cierre

**Bootstrap:** High. Dependencia: AS.08. Requisitos FR-19, NFR-02/04/07.

## Objetivo
Dejar Agent Studio utilizable desde Omarchy y documentar su uso y su contrato para futuros chats.

## Implementación
- Scripts de instalación/actualización/arranque reproducibles, entorno aislado, dependencias fijadas, health, cierre de procesos propios y detección de Codex/versiones compatibles. Lanzador .desktop local de usuario para Omarchy; no sudo ni cambios globales automáticos. Abrir UI local, no exponer puertos externos. Preservar datos XDG durante actualización; desinstalación no borra resultados salvo consentimiento explícito.
- README claro con alcance y enlaces; `docs/INSTALLATION.md`, `USER_GUIDE.md`, `CHATGPT_GUIDE.md`, `PLANNING_GUIDE.md`, `PLAN_FORMAT.md`, `AGENT_CONFIGURATION.md`, `ARCHITECTURE.md`, `TROUBLESHOOTING.md`. Actualizar schema y ejemplos mínimo/completo conforme a código real, no al borrador si cambió. Documentar creación de planes, importación, niveles por hito/rol, permisos, cuotas, selección de rama, recovery, resultados y revisión ChatGPT. Incluir petición reutilizable para chat nuevo.
- Documentar limitaciones: App Server experimental/versiones, permisos heredados o acceso completo, cuotas aproximadas de cuenta, sin extra créditos, soporte nativo real/alternativas, recuperación y errores conocidos. No afirmar compatibilidades no comprobadas.
- Prueba de instalación/arranque desde entorno de usuario de prueba y acceso vía launcher cuando entorno lo permita; validar que no modifica ~/.codex ni otras sesiones. Reimportar ejemplos sin IA. Verificar que todas las guías referencian rutas/comandos válidos.
- Preparar resumen de release MVP en rama de desarrollo y resultado final, sin merge ni tag/release público automático. Proponer próximos pasos de prueba real de uso cotidiano sin añadir funcionalidades nuevas.

## Criterios de aceptación
- AS09-AC01: arranque/actualización local reproducibles, datos persistentes, launcher accesible o limitación local documentada; no instalación global automática.
- AS09-AC02: guías completas y coherentes con comportamiento real; desde chat nuevo se puede generar ZIP consultando repo, sin reexplicar aplicación.
- AS09-AC03: schema y ejemplos válidos mediante importador, sin inferencia; pasos de usuario y recuperación reproducibles.
- AS09-AC04: verificación final de pruebas/build, seguridad de publicación y documentación; SHA remoto coincide con local.
- AS09-AC05: informe final del MVP, pendientes y decisión de aprobación propuesta; main permanece intacta hasta aprobación humana.

## Entrega
Aplicación local, docs, ejemplos, scripts/launcher, informe final y evidencias. No añadir funciones fuera de MVP para cerrar.
