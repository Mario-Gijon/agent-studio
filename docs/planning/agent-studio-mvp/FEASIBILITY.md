# Viabilidad preliminar — evidencias disponibles

## Entorno comprobado por Mario
Arch/Omarchy. Codex CLI 0.175.0; `codex app-server --help` anuncia stdio, socket Unix, WS y generación de esquemas. CLI autenticada mediante ChatGPT. Python 3.14.10, Node v22.22.3, npm 10.9.8, Git 2.56.1, gh 2.106.0. Repositorio público y commit inicial consultados mediante GitHub. No se han instalado dependencias ni probado inferencia para esta investigación.

## Prueba de lectura realizada en su instalación
`initialize` / `initialized` correctos; `account/read` devuelve tipo chatgpt y plan plus; `account/rateLimits/read` devuelve `ordinaryUsageAllowed=true`, bucket `codex`, ventana primaria 300 min y secundaria 10080 min con `usedPercent` y `resetsAt`. La lectura devolvió porcentajes válidos y saldo de créditos adicional cero en el momento de la prueba; no conservar porcentajes de cuenta ni identificadores en el repositorio. `model/list` devuelve `gpt-6-luna`, texto e imagen, low/medium/high/xhigh/max, multiAgentVersion v2; fast disponible, pero no se usará. El modelo por defecto del catálogo no es Luna. No incluir respuesta cruda de cuenta, rutas privadas ni identificadores personales en Git.

## Contrato de la versión instalada (análisis de esquema)
Fuente: archivo `codex-protocol-0.175.0.tar.gz` generado localmente con `generate-json-schema` y `generate-ts`, ambos con y sin `--experimental`; 2627 entradas. Tipos en `typescript/experimental/v2/`:
- `RateLimitWindow.ts`: usedPercent, windowDurationMins, resetsAt.
- `GetAccountRateLimitsResponse.ts`: ordinaryUsageAllowed (null = no disponible), rateLimits, rateLimitsByLimitId. No deducir recuperación a partir de porcentajes si falta autorización ordinaria.
- `Model.ts`: supportedReasoningEfforts, multiAgentVersion, serviceTiers, isDefault.
- `ThreadStartParams.ts`: model, allowProviderModelFallback, cwd, runtimeWorkspaceRoots, approvalPolicy, sandbox/permissions, config, developerInstructions, dynamicTools, ephemeral.
- `TurnStartParams.ts`: threadId, input, model, effort, serviceTierForTurn (default = estándar), approvalPolicy, sandboxPolicy/permissions, outputSchema. `collaborationMode` puede sobreescribir otros ajustes. `multiAgentMode` deprecado/ignorado.
- `AskForApproval.ts`: never, untrusted, on-request, granular.
- `SandboxPolicy.ts`: workspaceWrite, readOnly, dangerFullAccess, externalSandbox. Sandbox y perfiles de permisos no se mezclan donde son mutuamente excluyentes.
- `CollabAgentTool.ts`: spawnAgent, sendInput, resumeAgent, wait, closeAgent, sendMessage, followupTask, interruptAgent, listAgents. Son herramientas del runtime, no necesariamente RPC públicas.
- `ClientRequest.ts` y `ServerNotification.ts`: inventario a verificar para llamadas/eventos exactos. El contrato no demuestra comportamiento real de todas las funciones.

## Matriz de viabilidad
| Capacidad | Evidencia actual |
|---|---|
| App Server, login Plus, lectura de cuotas, catálogo Luna | Verificada por script local sin turnos |
| Selección esfuerzo/tier/modelo por turno, creación/interrupción de sesión | Declarada en esquema |
| Subagentes v2 y eventos | Declarados, no verificados en ejecución |
| Perfiles personalizados, límites de razonamiento y permisos efectivos | Pendiente; no asumir que TOML impone máximo o sandbox individual |
| Interrupción del equipo completo, no inferencia posterior | Pendiente |
| Consumo exacto por agente / límite duro de cuota | No demostrado, no prometer |
| Skills/hooks y navegador | Integración a probar |

## Referencias para implementación
- https://github.com/openai/codex/blob/rust-v0.175.0/codex-rs/app-server/README.md (documentación de versión; contrastar con esquema local)
- https://developers.openai.com/codex/ (documentación oficial de Codex)
- https://developers.openai.com/codex/multi-agent/ (configuración de subagentes; verificar versión)
- `codex app-server generate-json-schema --experimental --out <dir>` y `generate-ts --experimental --out <dir>` para regenerar contrato. No copiar los esquemas masivos al repo sin necesidad.

AS.01: comprobar en una prueba pequeña las cuestiones críticas restantes, con repo temporal sin datos privados y razonamiento mínimo necesario. No repetir lectura de cuenta como experimento separado ni benchmarking. Registrar evidencia redactada, comandos, versión y resultados; no confundir documentado con probado.
