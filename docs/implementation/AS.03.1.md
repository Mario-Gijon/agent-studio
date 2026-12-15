# AS.03.1 — Consolidación de perfiles, contratos y validación

**Estado:** correcciones implementadas y validaciones técnicas aprobadas; revisión externa pendiente. AS.01 y AS.02 siguen aceptados. No iniciar AS.04.

## Correcciones

- Los seis contratos que contienen hitos y la resolución de perfiles usan el patrón de `plan-v1`: `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`. Se regeneraron los esquemas JSON. Pruebas cubren EX.01, DEMO.01, GEO.01, UI.02B y FIX.05.2 sin alterar el esquema original.
- Las instantáneas de Validator contienen el árbol Git completo obtenido con índice temporal y filtros Git. Comparan `(modo, tipo, blob)` para cada ruta y detectan ausencia, altas, cambios, borrados, restauraciones, renombrados y tipos. Orchestrator no puede cambiarlo; Implementer solo puede modificar su alcance y Validator solo las rutas exactas de evidencia autorizadas. `.git` y `.gitmodules` no son rutas autorizables.
- La instantánea representa el árbol que Git prepara; no captura necesariamente archivos ignorados, metadatos Git, procesos externos ni efectos externos. Un archivo puede cambiar y volver antes de la comparación. El diff posterior no es aislamiento del sistema operativo. AS.05 debe excluir escritores durante validación/publicación y comprobar el árbol aprobado al publicar.
- `validator_result_matches()` únicamente verifica identidad y tree SHA. `assess_validator_approval()` mantiene controles separados para identidad, árbol, `APPROVED`, criterios requeridos no vacíos, pruebas obligatorias verificadas por backend, referencias conocidas y ausencia de hallazgos `blocking`/`major`. Es una evaluación reutilizable, no autorización de publicación ni cierre.
- El esfuerzo se reserva atómicamente por `(execution, milestone, role)`. Un aumento autorizado se registra como `reserved`, `ambiguous`, `used` o `rejected_confirmed`; una petición ambigua retiene el bloqueo. Una denegación JSON-RPC confirmada libera la reserva. El esfuerzo usado pasa a ser el vigente en turnos posteriores; repetirlo no consume otro escalado. El límite es de memoria del proceso y AS.05 debe persistirlo.
- El adaptador revalida políticas antes de tomar el lock, después de esperar por concurrencia, tras hooks/lecturas de protocolo y justo antes de `turn/start`. Una violación previa impide iniciar; una violación durante un turno activa `stop_required` observable. La interrupción automática/supervisor corresponde a AS.04/AS.05.

## Permisos: solicitado y confirmado

- Perfil predeterminado real: Orchestrator `read-only`; Implementer y Validator `workspace-write`; `approvalPolicy=never`; Luna/tier estándar. La respuesta por hilo confirma modelo, tier, aprobación, sandbox, workspace, raíces runtime y, donde aplica, red y raíces adicionales.
- Codex 0.175.0 trata `sandbox_workspace_write.writable_roots` como **raíces adicionales** al workspace; el workspace se establece mediante `cwd` y `runtimeWorkspaceRoots`. El adaptador confirma ambas partes por separado. El acceso de red y raíces extra requieren autorización explícita y confirmación de respuesta. En sesiones reales solo se comprobaron perfiles predeterminados sin red ni raíces adicionales; permisos ampliados se cubren con simulador.
- La configuración 0.175.0 no ofrece un override por hilo para activar red en `read-only`; se rechaza. Full access puede solicitarse con una autorización explícita y el modo `dangerFullAccess` se verifica por respuesta, pero no ofrece confirmación separada de red/raíces ni aislamiento del workspace. No es el predeterminado, no se creó una sesión full-access real y todavía no existe flujo UI/API que recoja una autorización humana para este modo. Ninguna bandera generada por el agente equivale a ese consentimiento.
- `workspace-write` permite procesos dentro del sandbox y no aísla las reglas del Validator. Las diferencias de rol son perfiles y comprobaciones posteriores; no un sandbox independiente por rol.

## Delegación nativa y procesos externos

El proceso propio solicita `--disable multi_agent_v2` y `--disable multi_agent`; cada hilo solicita `agents.enabled=false`, `features.multi_agent_v2.enabled=false` y `disable_native_tools=true`. La etiqueta oficial 0.175.0 describe `disable_native_tools` como ocultar herramientas nativas multiagente y el código de planificación de herramientas no habilita colaboración v2 cuando el flag está activo. `agents.enabled=false` también desactiva el runtime legacy cuando v2 no está habilitado. [Definición de opciones 0.175.0](https://raw.githubusercontent.com/openai/codex/rust-v0.175.0/codex-rs/features/src/feature_configs.rs), [resolución de herramientas 0.175.0](https://raw.githubusercontent.com/openai/codex/rust-v0.175.0/codex-rs/core/src/tools/spec_plan.rs), [resolución de la configuración de permisos](https://raw.githubusercontent.com/openai/codex/rust-v0.175.0/codex-rs/config/src/permission_config.rs).

Es evidencia **documentada por código de la versión** sobre el efecto del campo, no confirmación del valor efectivo de un hilo: el protocolo no devuelve la configuración multiagente y las sesiones reales de esta revisión no iniciaron turnos. Las políticas obligatorias del host pueden prevalecer; no se modificaron ni se eludieron.

El esquema local también expone `process/spawn`, que permite al **cliente App Server** iniciar un proceso de host sin sandbox; Agent Studio no lo reenvía a los agentes. La herramienta de terminal del modelo ejecuta comandos en el sandbox y puede lanzar procesos hijos dentro de él. No se verificó si esos procesos pueden leer credenciales o alcanzar servicios de inferencia bajo cada perfil y no se probaron con la cuenta del usuario. En acceso completo esos permisos equivalen al usuario local. Una sesión nativa no gestionada observada como hijo provoca bloqueo sticky; no se limpia mediante reconciliación genérica.

**Riesgo residual:** no hay allowlist de procesos del SO que pruebe la ausencia de CLI externo. Las instrucciones no garantizan ese límite. La alternativa mínima es mantener sesiones independientes iniciadas por backend, permisos `read-only`/`workspace-write`, turnos supervisados y autonomía apagada hasta que AS.05 demuestre una barrera compatible o una decisión humana acepte expresamente el riesgo cooperativo. No se construye un sandbox propio.

## Comprobación real de perfiles

Una conexión temporal al App Server 0.175.0 hizo únicamente lecturas de cuenta, cuotas y catálogo, consulta de hooks y operaciones `thread/start` / `thread/read`. Se crearon tres sesiones efímeras en directorios temporales y se cerró el proceso propio al finalizar.

- Antes de crear las sesiones se hicieron las lecturas sanitizadas de cuenta/cuota y catálogo. Se descartaron sus payloads; la documentación pública no registra estado de autenticación, plan personal ni capacidad/valores de cuota. El catálogo confirmó Luna.
- Las tres sesiones tuvieron identidades distintas, modelo solicitado/confirmado `gpt-6-luna`, tier estándar solicitado/confirmado, workspace, `approvalPolicy=never` y sandbox confirmados. Orchestrator fue `read-only`; Implementer y Validator, `workspace-write`. El workspace/raíces runtime coincidieron exactamente; la configuración efectiva predeterminada no tenía red ni raíces adicionales.
- `hooks/list` fue compatible y devolvió cero hooks, warnings y errores para cada workspace. El protocolo no devolvió versión del App Server.
- Codex no confirmó instrucciones, esfuerzo efectivo, ni la configuración de delegación nativa del hilo. Las sesiones no incluyeron `turn/start`; por tanto no se observó comportamiento del modelo. Turnos reales nuevos: **0**.

## Evidencia y criterios AS03-AC01 a AC06

| Criterio | Resultado | Evidencia y límite |
| --- | --- | --- |
| AS03-AC01 | **Parcial** | Tres sesiones de rol reales y metadatos de perfil confirmados; selección de esfuerzo se valida y envía explícitamente, pero Codex no expone el esfuerzo efectivo. Alternativa supervisada disponible; no se probaron turnos ni que la lista nativa de herramientas coincida con la configuración solicitada. |
| AS03-AC02 | **Cumplido con límite** | Sesiones/workspaces distintos confirmados y handoffs validados con pruebas. No se ejecutó intercambio mediante inferencia; el contrato evita copiar la conversación completa. |
| AS03-AC03 | **Parcial** | Sandboxes predeterminados de los tres roles confirmados, sin elevación automática. Red/raíces explícitas y full access solo simulados; no existe flujo UI de autorización para full access. No hay aislamiento técnico de rol dentro del workspace. |
| AS03-AC04 | **Cumplido** | Las 13 skills permanecen versionadas y seleccionadas contextualmente; las utilidades y el inventario de hooks tienen cobertura. No se afirma que las skills aparezcan como herramientas nativas. |
| AS03-AC05 | **Cumplido con límite** | Contratos, cuatro veredictos, gate compuesto y snapshots completos tienen regresiones focalizadas. El tree SHA liga la revisión, pero no cubre por sí solo escrituras transitorias, ignored files o escritores concurrentes. |
| AS03-AC06 | **Cumplido** | `./scripts/check.sh`: 135 pruebas backend, Ruff, TypeScript, oxlint y build Vite correctos. Exportación de esquemas y wheel correctos; `git diff --check` y `git diff --cached --check` correctos. |

## Validación reproducible

```bash
./scripts/check.sh
uv build --project backend --wheel --out-dir /tmp/agent-studio-wheel-as031
uv run --project backend --extra dev python backend/scripts/export_agent_schemas.py
git diff --check
git diff --cached --check
```

## Continuidad

- AS.04: presupuesto, interrupciones y supervisión de `stop_required`; no incluir escalado persistente como hecho hasta registrarlo.
- AS.05: autorizaciones provenientes de UI/backend (no de propuestas de agentes), persistencia de reservas/escalados, exclusión de escritores, aprobación ligada al árbol exacto y barrera frente a procesos no gestionados antes de autonomía/publicación.
- AS.07: herramientas Playwright/capturas efectivas; las skills browser-testing y evidence-capture por ahora describen procedimientos.
- AS.08: continuidad independiente del contexto privado, eventos de uso/compactación y recuperación. No se generaron informes ni resúmenes mediante inferencia.

No se modificó el plan original, la configuración global de Codex ni el frontend. No se implementó AS.04.
