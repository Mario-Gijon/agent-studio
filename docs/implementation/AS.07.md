# AS.07 — Evidencias, informes, notificaciones y consolidación UI

**Base revisada:** `e0c17230b68c8c0ef7d163fc38dc0b32e50fd504`
**Estado:** implementación y validación local completadas; pendiente revisión externa.
**Autonomía live:** deshabilitada; turnos de inferencia nuevos: **0**.

Mario aprobó expresamente la presentación visual de AS.06. Los ajustes de este hito conservan la distribución, paleta y componentes principales.

## Cambios

- Conserva el diseño que Mario aprobó. Corrige replay del WebSocket usando el último evento aplicado por la interfaz, el cursor de replay y la secuencia del snapshot como datos separados. La API lee snapshot y eventos persistidos desde una misma revisión y señala discontinuidades para reconciliar.
- Inicio refresca cuotas de forma moderada. El detalle vuelve a consultar presupuesto e historial al recibir eventos y en la cadencia de metadatos. Los estados de agentes se derivan de operaciones y eventos persistidos; una sesión asociada no se presenta por sí sola como inferencia activa. El esfuerzo efectivo continúa como desconocido salvo confirmación del runtime.
- La autorización final expone proyecto, plan/hash, referencias Git, worktree, scopes y entregables por hito, evidencia propuesta, permisos, sandbox/red/raíces, esfuerzos, comandos, controles de corrección, cuotas y publicación. La confirmación queda ligada al snapshot de valores revisados. Autorizaciones parciales muestran los identificadores y estados consultables, sin repetir efectos automáticamente.
- La parada definitiva cierra admisión y usa el supervisor presupuestario para reconciliar trabajo propio. Solo termina como `CANCELLED` tras confirmación; ambigüedad permanece `BLOCKED` o `INTERRUPTION_UNCONFIRMED`, con cambios y checkpoints preservados.
- Los ajustes de presentación son localizados: contraste secundario, tamaño de texto, etiquetas, fecha/idioma, título `Agent Studio`, y catálogo solo lectura de instrucciones y 13 skills versionadas. No se rediseñan distribución, paleta ni componentes principales. El selector de repositorio conserva la ruta manual; no se añade acceso arbitrario al filesystem ni un framework de escritorio.

## Herramienta de evidencias de navegador

`frontend/tools/browser-evidence.mjs` usa Chromium y un contexto Playwright propio, headless por defecto. Acepta una URL HTTP de loopback y exige la autorización exacta de su origen; destinos, redirecciones y solicitudes a otros orígenes se bloquean. Viewports, duración, eventos, salida JSON, screenshots y directorio permitido están acotados. El reporte incluye estado HTTP, navegación sanitizada, errores de consola/página/red, overflow, tamaños y SHA-256 de capturas. `--visible` habilita ventana propia sin reutilizar navegador o cookies personales.

Las necesidades de evidencia del manifiesto se persisten por hito y se entregan como contexto a los roles. Solo la configuración del plan no autoriza ejecutar comandos ni navegar a URLs. No hay captura automática indiscriminada ni interpretación visual con Luna. El uso del binario desde un turno real de agente no se valida en este hito; los perfiles necesitan acceso explícito a esta herramienta local.

La evidencia cargada por UI se mantiene bajo la persistencia XDG de ejecución, registra identidad de ejecución/hito/tarea/rol/tipo, origen, fecha, SHA/árbol asociado, tamaño e integridad. La carga de usuario no confiere aprobación. Artefactos antiguos conservan historial y quedan obsoletos para exportación vigente cuando cambian los datos relacionados. El backend limita rutas, formatos, cantidades y tamaño y rechaza symlinks.

## Informes y ZIP

`backend/src/agent_studio/results.py` produce plantillas sin inferencia: `FINAL_REPORT.md`, `SUMMARY.md`, `git.json`, `usage.csv`, `evidence-index.json`, junto con informes por hito, pruebas y continuidad. Los datos narrativos de rol se cargan mediante referencias persistidas y se distinguen de resultados objetivos obtenidos por Python, herramientas y Git. Se separan las dos ventanas de cuota y las autorizaciones; no se asigna consumo exacto a cada agente ni se exporta el historial global de cuenta.

El ZIP sale de un snapshot coherente y digest de revisión. Revisa antes de descargar el índice de archivos, tamaños y hashes. Usa rutas relativas; valida identidad, integridad, tipos, duplicados, symlinks, número y tamaño. Excluye código fuente completo, archivos externos, credenciales, logs crudos y conversaciones privadas por defecto. Informes y capturas aún pueden contener datos sensibles: la validación preventiva no garantiza detección universal de secretos y el usuario revisa el contenido antes de compartirlo. La API local autenticada permite previsualizar informes como texto seguro y capturas permitidas; no renderiza HTML arbitrario ni revela rutas absolutas.

La UI integra resultados disponibles en Historial y detalle, con archivos enumerados, evidencia autorizada, preview seguro y descarga ZIP real. Los estados parciales (pausada, bloqueada, fallida, cancelada) se exportan como parciales; no se oculta trabajo pendiente.

## Notificaciones

El despachador consulta eventos/estados persistidos y cuotas observadas. Usa `notify-send` con argv explícito, sin shell y timeout, y guarda deduplicación en persistencia local. Considera finalización, presupuesto con parada observada, bloqueo, fallo, interrupción no confirmada y cancelación confirmada. Puede desactivarse desde Ajustes. La falta de `notify-send` o su error se registra sin cambiar la ejecución ni iniciar inferencia.

## Validación y criterios

La validación usa repositorios temporales y un remoto bare, cuotas sintéticas y App Server simulado; no acredita inferencia multiagente real ni aislamiento de procesos externos. `./scripts/check.sh` terminó con exit 0: **258 pruebas pytest**, Ruff, TypeScript, Oxlint, **2 pruebas Vitest**, build Vite y ambos diff checks. Oxlint conserva tres avisos no fatales sobre exportación Fast Refresh y actualizaciones de estado en efectos; no se suprimieron. Playwright Chromium: **4 pruebas E2E pasaron**, incluida ejecución visible con Chromium propio, replay de eventos y descarga ZIP desde UI. Las capturas cubren `1920×1080`, `1366×768` y `390×844`; el modo visible de la herramienta reutilizable también se verificó. No se inició inferencia.

Las capturas sanitizadas locales están en `/tmp/agent-studio-as07-evidence/`. ZIP sintéticos completos y pausados están en `/tmp/agent-studio-as07-examples/`; las pruebas de exportación cubren también `BLOCKED`. Los artefactos de ejemplo y capturas no se incorporan al repositorio ni se publican.

| Criterio | Evaluación |
| --- | --- |
| AS07-AC01 | **Implementado y probado localmente.** La CLI reutilizable y Playwright verifican navegación loopback autorizada, Chromium aislado headless y visible, errores, overflow, límites y viewports. No interactúan con un navegador personal. |
| AS07-AC02 | **Implementado y probado con fixtures.** Evidencias se configuran por hito; los hitos backend no reciben capturas por defecto. El manifiesto no ejecuta URLs/comandos ni provoca interpretación con IA. El acceso real desde perfiles Codex sigue pendiente de AS.08. |
| AS07-AC03 | **Implementado; exportación comprobada con ejecuciones simuladas.** API y UI producen un ZIP real con informes, pruebas, SHA y consumo observado; pruebas cubren ejecución completa y bloqueada. Hay ejemplos locales completos y pausados. Sanitización preventiva no garantiza descubrir todos los secretos. |
| AS07-AC04 | **Implementado y probado con `notify-send` simulado.** Estados/eventos persistidos, deduplicación, configuración y fallo aislado están cubiertos; no se afirma entrega verificada en un escritorio Linux real. |
| AS07-AC05 | **Comprobado localmente.** Ver suites backend/frontend, E2E, capturas y resultados del cierre. Los avisos no fatales de Oxlint quedan anotados; ambos diff checks se ejecutan antes de publicar. |

## Límites preservados

- Inicio live público sigue bloqueado. No se hicieron turnos nuevos ni se aceptó el riesgo cooperativo pendiente.
- No se ha hecho la validación integral real AS.08. Esfuerzo efectivo, procesos externos, configuración efectiva de herramientas y ownership real entre reinicios mantienen los límites de AS.03/AS.05.
- Las cuotas observadas son compartidas y no son un hard cap exacto ni una asignación por agente. Los filtros de secreto son preventivos, no garantía.
- Las capturas/ZIP de prueba se guardan fuera del repositorio en `/tmp/agent-studio-as07-evidence/` y `/tmp/agent-studio-as07-examples/`; no se publican en GitHub.

## Arranque local

```bash
AGENT_STUDIO_UI_PORT=5174 ./scripts/dev.sh
```

API: `http://127.0.0.1:8000`; UI: `http://127.0.0.1:5174`. Para parar, usa `Ctrl-C` sobre el proceso propio de Agent Studio.
