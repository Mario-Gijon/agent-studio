# AS.07.1 — Corrección de informes, evidencias y trazabilidad

**Base revisada:** `f6b1b129f718315b4fa2c14bbac55c0e1c7e8104`
**Rama:** `feat/agent-studio-mvp`
**Estado:** correcciones implementadas y comprobadas localmente; revisión externa pendiente.
**Turnos reales nuevos:** 0.

## Causas raíz y correcciones

- Los checks ejecutados se persistían sin `milestone_id`; el reporte general los veía, pero los artefactos individuales no podían asociarlos. Ahora se persiste el hito en cada check, también al bloquear una validación requerida. Para estados históricos se asocia una única fila con el evento persistido compatible (comando, código, árbol); si no hay evidencia inequívoca queda sin asociación. Cada informe usa las mismas filas y marca `current`, `historical` o `unbound` según el árbol registrado.
- Los checkpoints guardaban commit y árbol, pero omitían padre y operación. Se conservan ambos en nuevos registros y el exportador recupera un padre histórico solo desde una intención única verificada y ligada a la identidad del checkpoint. Conflictos o ausencia se representan como desconocidos; intención histórica y resultado reconciliado de push aparecen separados. No se infiere parentesco por igualdad de árbol.
- `git.json` exportaba remotos locales sin sanitización suficiente. Ahora la exportación sanea recursivamente los ficheros de texto, quita credenciales y parámetros de URLs, redacta tokens y rutas absolutas y omite campos privados. Solo se modifican las copias exportadas, no los datos de reconciliación. Es una defensa preventiva, no garantiza detectar cualquier secreto; las imágenes requieren revisión visual.
- El índice conservaba evidencia válida, pero no expresaba estado capturado, procedencia ni relación con el árbol vigente. Ahora diferencia evidencia vinculada, sin árbol, histórica, obsoleta y simulada; conserva la captura histórica con SHA-256 y metadatos. Una evidencia no vinculada o cuyo árbol no coincide no valida el árbol actual. El preview usa la misma ruta relativa por contenido que el ZIP, sin revelar la ruta de almacenamiento; la descarga de la imagen resuelve esa ruta. Las capturas del fixture se toman después de confirmar `PAUSED`.
- La regresión de preview detectó que la UI anteponía `evidence/` a una ruta que ya era portable y que el hash ocultaba el nombre visible. Ahora la ruta se comparte con el ZIP y el backend agrega un nombre visible derivado del nombre saneado almacenado, sin revelar su ruta privada.
- El informe imprimía criterios como objetos Python y describía el trabajo pendiente de forma ambigua. Ahora lista ID, descripción, resultado/evidencia conocidos o su ausencia, tarea/estado/intento y causa persistida. Un cierre `COMPLETED` indica explícitamente que no queda trabajo pendiente. No se fabrican validaciones ni estados.
- `usage.csv` leía el historial de autorizaciones como si fueran observaciones de ventanas. Se añade una lectura de ledger acotada al ID de ejecución y se exportan por separado las ventanas de cinco horas y semanal, observaciones, baseline/reautorizaciones, incrementos observados y frescura. Cuota sintética se etiqueta `synthetic`; la ausencia de dato se expresa `unknown`/`not_observed`, nunca como cero. No se atribuye consumo por agente ni se suman ventanas.

El informe y los ZIP siguen siendo plantillas deterministas de una revisión persistida coherente. No solicitan inferencia adicional.

## Evidencia y validación

Los fixtures generan cuatro casos aislados (completado, pausado, bloqueado y cancelado), con repositorios temporales, remoto bare y cuotas sintéticas. La prueba E2E usa el supervisor y la API de prueba existentes; el flujo de producción sigue sin una ruta de inferencia live. El caso bloqueado responde HTTP 409 desde la ruta de simulación al registrar el bloqueo; la prueba solo acepta ese conflicto en esa solicitud esperada y continúa fallando ante otros errores de consola.

Capturas sanitizadas locales: `/tmp/agent-studio-as071-evidence/`, incluida `paused-detail.png`, extraída del ZIP y comprobada visualmente. ZIP de ejemplo: `~/Downloads/AgentStudio-AS07.1/`. Los ZIP son artefactos de revisión fuera del repositorio y no se publican.

`./scripts/check.sh` pasó con exit 0: **270 pruebas pytest**, Ruff, TypeScript, Oxlint, **2 pruebas Vitest**, build Vite y ambos diff checks. Quedan tres avisos no fatales de Oxlint (Fast Refresh/efectos React) y un aviso deprecado de `starlette.testclient` con `httpx`; no hubo errores. Playwright Chromium: **4 pruebas pasaron** (suite completa, incluidos los viewports y flujo de navegador). Un auditor sobre los artefactos verificó estado y coherencia de archivos en los cuatro casos, hash/tamaño de la captura, coincidencia entre pruebas generales e individuales, relaciones de commits/padres/publicación, presencia de ambas ventanas de cuota y ausencia en texto de rutas absolutas y patrones de credenciales; `unzip -t` pasó para los cuatro ZIP. La comprobación de rutas/credenciales es heurística y no certifica que las imágenes estén libres de información sensible.

## Criterios

| Criterio | Evaluación actual |
| --- | --- |
| AS07.1-AC01 | **Cumplido en pruebas.** Los tests JSON por hito y las filas de informe coinciden en los cuatro ZIP; la suite cubre checks históricos y asociación inequívoca. |
| AS07.1-AC02 | **Cumplido en fixtures.** El ZIP completado encadena tres SHA de commit, árboles y padres y verifica los tres push con la intención persistida exacta. Los otros estados no inventan checkpoints. |
| AS07.1-AC03 | **Cumplido como sanitización preventiva**, con auditoría de todos los archivos de texto de los ZIP. No es garantía de detectar todo secreto; las capturas necesitan revisión humana. |
| AS07.1-AC04 | **Cumplido en fixtures.** La captura `paused-detail.png` corresponde a `PAUSED`, está marcada simulada y sin árbol; al incluirse luego en COMPLETED figura histórica y no valida el árbol actual. |
| AS07.1-AC05 | **Cumplido en fixtures.** Los informes muestran criterios legibles, tareas/estados, ausencia de datos y pendientes acordes con el estado; ejecución completada indica que no queda trabajo pendiente. |
| AS07.1-AC06 | **Cumplido con cuotas sintéticas.** Ambas ventanas, autorizaciones sucesivas, incrementos y desconocidos se exportan separados sin atribución por agente. No representan consumo real. |
| AS07.1-AC07 | **Cumplido en pruebas locales.** 270 pytest, `./scripts/check.sh`, 4 Playwright E2E, auditoría estructural/semántica y `unzip -t` de los cuatro ejemplos pasaron. Turnos reales nuevos: 0. |

## Límites

- Las cuotas observadas son compartidas y no son consumo exacto por agente ni un hard cap.
- Los datos sintéticos demuestran el formato y flujo, no una operación Codex real.
- La sanitización heurística no certifica que un artefacto esté libre de datos sensibles.
- AS.08, la autonomía live y la validación real multiagente permanecen fuera de alcance.
