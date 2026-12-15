# AS.01 — Informe de infraestructura

**Evaluación actual:** AS.01 y su consolidación AS.01.1 están implementados para revisión externa. La revisión inicial dejó pendiente la operación controlable de turnos; AS.01.1 la resolvió mediante sesiones independientes supervisadas. No se demostró la delegación nativa ni se habilita autonomía. No avanzar a AS.02 hasta recibir autorización.

## Alcance y arquitectura

- FastAPI local en `127.0.0.1`, React/TypeScript/Vite y adaptador JSON-RPC por stdio para un proceso App Server propio. Codex CLI/App Server `0.175.0`, Python `3.14.10`; dependencias aisladas y versionadas.
- Las lecturas de salud, cuenta, catálogo y cuotas no inician inferencia. Se reutiliza autenticación ChatGPT; no se usan API keys ni proveedores adicionales. Las respuestas de diagnóstico son sanitizadas.
- Codex sigue siendo el runtime. Agent Studio registra sesiones y turnos propios, identidad local, workspace y política explícita. El backend controla concurrencia global (máximo inicial de dos turnos), atribución de eventos, interrupción y reconciliación. Las operaciones sobre IDs no registrados se rechazan.
- El contrato 0.175.0 selecciona Luna, tier estándar y permisos/sandbox de workspace. `turn/start` no confirma el esfuerzo efectivo. `thread/resume` no expone un parámetro de fallback; el fallback se solicita al crear hilo, no se declara confirmado.
- La alternativa supervisada evita depender de delegación nativa. No implementa motor autónomo, persistencia definitiva, roles/handoffs finales, presupuestos completos ni recuperación entre reinicios.

## Evidencia y validaciones

La evidencia de la revisión inicial y la prueba real supervisada se resumen en [AS.01.1.md](AS.01.1.md). Esta última usó dos sesiones/workspaces temporales y dos turnos nuevos de Luna con esfuerzo bajo: una escritura completada y una escritura seguida de interrupción confirmada por evento terminal del turno objetivo y estado real `idle`. La sesión restante no fue afectada. Ambos recursos propios se cerraron y no se guardaron datos privados de cuenta o cuota.

La función nativa `multi_agent_v2` se solicita desactivada mediante flags del proceso App Server y configuración por hilo; el CLI confirmó los flags y reportó ambas funciones como desactivadas. El servidor no devuelve confirmación efectiva por hilo y no se probó conductualmente que el modelo no pueda crear agentes. Por ello, la autonomía permanece bloqueada.

## Criterios originales de AS.01

| Criterio | Evaluación actual | Evidencia / límite |
|---|---|---|
| AS01-AC01 | **Cumplido** | Arranque reproducible, backend local, `/health` y diagnóstico real; detalles y comandos en README/AS.01.1. |
| AS01-AC02 | **Cumplido** | Cuenta ChatGPT, catálogo Luna y cuotas reales; lecturas sin turnos de inferencia y sin persistir identificadores/secretos. |
| AS01-AC03 | **Cumplido** | Pruebas simuladas de handshake, concurrencia, intercalado, solicitudes entrantes, errores, timeout, desconexión, overflow, limpieza y sanitización. |
| AS01-AC04 | **Cumplido con alternativa supervisada** | Dos sesiones reales independientes, resultados atribuibles y cancelación comprobada. La delegación nativa no quedó demostrada; la autonomía sigue bloqueada. |
| AS01-AC05 | **Cumplido** | Estrategia supervisada justificada, compatible con arquitectura aprobada; sin framework externo ni cambios globales. |
| AS01-AC06 | **Cumplido** | Véase el resultado vigente de `./scripts/check.sh` en [AS.01.1.md](AS.01.1.md). |

## Entorno, riesgos y continuidad

- Node `22.22.3` no estaba disponible en los entornos aislados existentes; no se instaló. Se validó el frontend con Node `26.15.0` / npm `11.21.3` y se conserva la desviación documentada.
- El registro de sesiones es en memoria y solo autoriza operaciones para IDs creados/reanudados por el proceso actual. No permite recuperación tras reiniciar Agent Studio.
- No se implementó profundidad lógica del orquestador. Las restricciones del proceso/feature no prueban comportamiento del modelo; bloquear autonomía hasta verificar control técnico suficiente.
- Responsabilidades futuras: AS.03 (roles y handoffs), AS.04 (presupuesto, persistencia y recuperación), AS.05 (supervisor y motor autorizado), AS.07 (UI/streaming) y AS.08 (continuidad, compactación e informes objetivos). Ver [AS.01.1.md](AS.01.1.md) y el registro de decisiones.

## Git

La planificación original permanece sin cambios. El SHA base de `main` fue `57e76faac39aa8a558fd037e9de107f8f814c421`; el SHA revisado de entrada a AS.01.1 fue `7836e4c451c911e179f95f3c72ab4419b3fdf12b`. Los commits y el estado publicado se informan al cerrar AS.01.1.
