# Decisiones de diseño

| ID | Decisión acordada | Motivo / alternativa descartada |
|---|---|---|
| ADR-01 | Codex App Server, nativo primero | Reutilizar coordinación/sesiones y eventos de OpenAI; sin framework externo. |
| ADR-02 | Tres roles, solo Luna | Combinar tester y reviewer; sin agentes auxiliares por defecto. |
| ADR-03 | Esfuerzo inicial/máximo por rol y hito | Calidad sin Extra High indiscriminado; perfiles nativos si son controlables. |
| ADR-04 | Orchestrator nuevo por hito | Evitar acumulación de conversaciones; estado persistente y contexto acotado. |
| ADR-05 | Python/FastAPI + React/TS/Vite | Sencillez local; stdio con Codex y REST/WS con UI. |
| ADR-06 | Archivos legibles, sin DB propia | Markdown/YAML/TOML/JSON/JSONL/CSV, escritura atómica. |
| ADR-07 | Una ejecución activa, hitos secuenciales | Reducir conflictos y complejidad; paralelismo de tareas solo si independientes. |
| ADR-08 | Presupuesto preventivo basado en cuotas de cuenta | No calcular equivalencia de tokens; no garantizar exactitud. |
| ADR-09 | Autorización única, dos perfiles de permisos | Sin confirmaciones rutinarias; acceso completo opcional y consciente. |
| ADR-10 | Worktrees y checkpoints Git | Aislar el checkout y poder recuperar sin reescribir historia. |
| ADR-11 | Cuatro secciones UI y tema oscuro violeta | Interfaz compacta, elegante, no IDE ni panel de analítica. |
| ADR-12 | Playwright y evidencia para revisión humana | Evitar pasar imágenes al modelo salvo necesidad real. |
| ADR-13 | Plan ZIP versionado, MD + YAML | Contrato reutilizable con ChatGPT, validación determinista. |
| ADR-14 | Pruebas simuladas + pocas pruebas reales | No hacer benchmarking ni consumir cuota en pruebas repetitivas. |
| ADR-15 | Guías y ejemplos en GitHub | Nuevos chats pueden consultar el contrato sin repetir toda la conversación. |

## Por comprobar, no decisiones cerradas
- Delegación nativa v2 efectiva con Luna, configuración local de roles y perfiles, esfuerzo real, prohibición de fallback, límites de profundidad/concurrencia y cancelación de descendientes.
- Compatibilidad de sandbox con Git/worktrees, Docker, dependencias y navegador; políticas obligatorias del entorno.
- Actualización y granularidad de cuotas durante inferencia, comportamiento de reinicios, recuperación ante disconnect.
- Hooks y skills disponibles según versión/configuración. No activar características sin verificar.
- Compatibilidad Python 3.14 con dependencias elegidas y entorno de instalación.

AS.01 documentará la evidencia y elegirá la ruta más sencilla que cumpla los requisitos. Si no es posible imponer una política crítica de modelo/razonamiento o detener el trabajo, no habilitar autonomía hasta resolverlo. Si el native-first falla solo en una parte, usar supervisión directa de sesiones para esa parte. Cambios de arquitectura o alcance significativos requieren aprobación de Mario/ChatGPT; las decisiones de detalle se registran en el log de implementación.
