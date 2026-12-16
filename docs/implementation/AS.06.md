# AS.06 — Interfaz gráfica completa

**Estado:** implementación funcional y pruebas automatizadas completadas; revisión externa pendiente. Base revisada: `87f710429ff60356fd117ede4504411a651a2b31`, rama `feat/agent-studio-mvp`. AS.07 no se inicia. Turnos reales nuevos: **0**.

## Aplicación

La interfaz React/TypeScript está dividida en layout, cliente/tipos API, componentes compartidos y vistas de Inicio, Proyectos, Nueva ejecución, detalle, Historial y Ajustes. Usa Vite, Tailwind CSS, Lucide, tokens CSS oscuros centralizados, tipografía Inter y estilos adaptables; mantiene las cuatro secciones aprobadas y añade vistas contextuales.

- **Inicio:** consulta backend, App Server, autenticación/modelo, ventanas de cuota y antigüedad de lectura; muestra proyectos recientes y estados persistidos. Los porcentajes y etiquetas sintéticas llevan identificación visible en el entorno de pruebas. Los datos faltantes no se convierten en cuota cero.
- **Proyectos:** registra rutas locales, permite editar metadatos/retirar el registro, consulta ramas/remotos/worktrees y estado Git, y carga ZIP o una carpeta mediante selección de archivos. Importar valida y presenta hash, formato, hitos, dependencias, especificaciones, checks y errores; no ejecuta comandos ni crea ramas.
- **Preparación:** formulario progresivo para proyecto/plan/base/destino/remoto/worktree, ámbitos y entregables, comandos, perfiles/permisos, red/raíces, presupuesto y publicación. La revisión de autorización muestra los valores antes de confirmar; el backend conserva las validaciones y digests como autoridad.
- **Detalle e Historial:** estados persistidos, hitos, tareas/intentos, roles y esfuerzo solicitado, presupuesto observado, hallazgos, checks, SHA, checkpoints y publicación. Historial permite filtrar y consultar el detalle, crear una rama de recuperación desde SHA validado o realizar un revert explícito con selección de checkpoint y diálogo de consecuencias.
- **Ajustes:** conexión, CLI/runtime, modelo, estado de autenticación sin datos privados, rutas, ramas protegidas, perfiles, 13 skills, hooks y límites disponibles.

Los estados visibles reflejan el estado del backend y no estiman porcentaje de código. Esfuerzo efectivo no se presenta como confirmado cuando Codex no lo expone. Las sesiones históricas no se muestran como agentes activos.

## Contratos e integración

Se añadieron consultas de ejecuciones (`GET /api/v1/executions`, filtros de proyecto/estado) y un cursor de eventos con snapshot (`GET /api/v1/executions/{id}/events?after_sequence=n`). El snapshot, secuencia y replay se leen como una revisión coherente; un cursor adelantado pide reconciliación. El catálogo de agentes expone perfiles/skills y límites sanitizados, y Settings devuelve las rutas locales relevantes.

El streaming usa `WS /api/v1/executions/{id}/stream`: exige Origin permitido, token local por subprotocolo y protocolo de UI; entrega snapshot, eventos persistidos en orden, heartbeat y señal de reconciliación. Al terminar cada lote de eventos entrega un snapshot actual para refrescar hitos, tareas y roles con datos persistidos. La interfaz deduplica por secuencia, recupera discontinuidades con snapshot y reabre la conexión con cursor. No consulta inferencia para actualizar la pantalla. Los cambios de backend añadidos se limitan a lectura/listado/streaming y cabeceras CORS necesarias para la importación ZIP.

La API normal conserva bloqueado `POST /api/v1/executions/{id}/start` y `ExecutionService.start_live()`. Solo `backend/tests/ui_test_app.py`, en un proceso aislado de pruebas, registra la ruta de simulación. El proceso de prueba prepara un repositorio temporal, un remoto bare, un plan ZIP de tres hitos, cuotas sintéticas y un App Server JSON-RPC simulado conectado al supervisor real. La ruta no está en la aplicación normal y verifica el adaptador simulado antes de operar.

Durante Playwright se detectó que el lease del supervisor compartía un lock de hilo con la espera de eventos de WebSocket. El lock de lease ahora es independiente y se adquiere sin bloqueo sincrónico; otra coroutine del mismo loop recibe rechazo del lock de proceso en lugar de bloquear el hilo. Hay regresiones concurrentes para asegurar que la transmisión de cambios no queda bloqueada y que una segunda supervisión se rechaza. Historial y detalle leen `publication.state` del contrato y agrupan la acción revert con selector de checkpoint.

El backend actual ofrece pausa recuperable, no una operación de fin definitivo por ejecución. El detalle muestra `Detener` deshabilitado y explica que Pausar conserva el trabajo; no presenta un endpoint inexistente como funcional.

## Evidencia

- `./scripts/check.sh`: exit 0; **238 pruebas backend** y Ruff; TypeScript, oxlint, Vitest (**2 pruebas**), build Vite y ambos diff checks. Oxlint termina con avisos de Fast Refresh/hooks/efectos; no reporta errores.
- `npm --prefix frontend run test:e2e -- --grep 'full supervised flow'`: **1 passed** (34.4 s). Chromium recorre el flujo real de UI y API del entorno aislado: estado vacío, cuotas sintéticas, proyecto temporal, ZIP, preparación/autorización, tres hitos, pausa/reanudación, publicación, Historial, recuperación por rama y revert Git, Ajustes, desconexión/reconexión WebSocket y bloqueo de inicio live/parada no disponible. Comprueba consola y errores de red inesperados, navegación por Tab/Enter, foco visible y ausencia de overflow global en 1920×1080, 1366×768 y 390×844; comprueba pantallas móviles de Proyectos, preparación, detalle, Historial y Ajustes.
- Evidencia visual local y sanitizada: `/tmp/agent-studio-as06-evidence/` (Inicio en tres tamaños, cuotas móviles y vistas de proyecto, preparación, detalle, Historial y Ajustes en 1366×768/390×844). No se versiona ni publica.
- API: `backend/tests/test_ui_api.py` verifica listado, catálogo, rutas, preflight CORS para ZIP y rechazo de WebSocket sin token. Tests de ExecutionStore verifican cursor y snapshot coherentes. Playwright prueba eventos y reconexión contra el servidor simulado.
- Se detectaron y corrigieron durante la verificación el fallo de procesamiento CSS de `@apply` y la etiqueta de publicación en Historial; el recorrido final debe pasar con la versión corregida.

## Criterios AS06-AC01–AC05

| Criterio | Reevaluación |
| --- | --- |
| AS06-AC01 | **Cumplido por implementación e integración de API.** Cuatro secciones, vistas contextuales, datos reales en modo normal y simulados claramente rotulados en pruebas; responsive y capturas verificadas en los tres tamaños. |
| AS06-AC02 | **Cumplido por flujo aislado.** Registro, importación/validación, rama, permisos, presupuesto, revisión de autorización y simulación desde UI recorren servicios/API reales con fixture temporal. No inicia inferencia real. |
| AS06-AC03 | **Cumplido por integración simulada.** Eventos/roles/estados, pausa, reanudación, reconexión, recuperación de snapshot y bloqueo de inicio live quedan cubiertos. La gestión operativa real durante inferencia queda pendiente de AS.08. |
| AS06-AC04 | **Cumplido con Git temporal.** Desde Historial crea worktree de recuperación desde SHA validado y ofrece revert explícito de checkpoint con confirmación; no elimina ni modifica automáticamente el original. |
| AS06-AC05 | **Cumplido por pruebas locales.** 238 pruebas backend, TypeScript, lint, Vitest, build y Playwright/Chromium; capturas y comprobaciones funcionales/responsive en las resoluciones requeridas. Lint pasa con avisos indicados arriba. |

## Límites

La aplicación no habilita ejecución live ni cambia la configuración global de Codex. No acepta el riesgo cooperativo pendiente. El App Server real solo se consulta mediante el flujo diagnóstico normal; AS.06 no inicia turnos. Las pruebas de flujo usan cuotas sintéticas, repositorios desechables y protocolo simulado, no acreditan permisos/ownership/contexto de una ejecución real. La exportación ZIP, evidencias definitivas y notificaciones quedan para AS.07; las limitaciones de inferencia real, procesos externos, esfuerzo efectivo, compactación y recuperación integral quedan para AS.08. No se implementa editor Git avanzado.

## Arranque local

Desde la raíz del proyecto: `uv sync --project backend --extra dev --locked`, `npm --prefix frontend ci` y `./scripts/dev.sh`. La API usa `127.0.0.1:8000`; Vite usa `127.0.0.1:5173` por defecto. Si está ocupado, `AGENT_STUDIO_UI_PORT=5174 ./scripts/dev.sh` selecciona otro puerto local sin alterar el servicio existente. La comprobación de la UI normal es de diagnóstico; no inicia ejecuciones. Ctrl-C en el proceso de `dev.sh` detiene los servicios que inició.
