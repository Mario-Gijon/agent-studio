# AS.08 — Plan de prueba preparado (AS.08A)

Este documento describe una propuesta para revisión humana. No concede autorización presupuestaria ni permisos, no abre la ruta live y no inicia Codex. La inferencia real requiere autorización posterior explícita para AS.08B.

## Fixture de demostración

Recrear un conjunto limpio con:

```bash
./scripts/prepare-as08-demo.sh
```

El script imprime las rutas temporales creadas y el SHA. No toca repositorios habituales ni usa GitHub. El remoto es bare local. El fixture versionado vive en `tests/fixtures/as08-demo/`.

| Elemento | Propuesta |
|---|---|
| Proyecto | Tarea Clara, CLI local de tareas |
| Plan | Formato v1, `tests/fixtures/as08-demo/plan/plan.yaml` |
| Rama base / destino | `main` / `feat/as08-demo-task-list` |
| Base preparada | `c537bac5340275b5ec61ae95ebdf9c23828036af` |
| Hito DEMO.01 | Añadir lógica pura para crear, completar y filtrar tareas inmutables |
| Hito DEMO.02 | Añadir persistencia JSON local y CLI entre procesos |
| Dependencia | DEMO.02 requiere checkpoint local de DEMO.01 |
| Pruebas | `acceptance_tests/test_core.py`; luego toda `acceptance_tests/` |
| Dependencias/servicios/red | Ninguna |
| Capturas | Ninguna requerida; producto CLI sin superficie visual |
| Git | Commit y push local por hito autorizados por el plan; sin merge |

La preparación contiene `README.md` y tests independientes de estándar Python. No existen `task_core.py`, `task_store.py` ni `task_cli.py`. Los tests no se ejecutan durante la preparación porque deben fallar hasta implementar AS.08B. El test automatizado de AS.08A verifica que el plan se importa/valida y que los módulos de implementación siguen ausentes.

## Perfil propuesto de la demo

Estos perfiles son específicos al plan de demostración y no modifican perfiles generales:

| Rol | Modelo | Esfuerzo inicial | Máximo | Tier | Sandbox propuesto |
|---|---|---|---|---|---|
| Orchestrator | `gpt-6-luna` | Medium | High | estándar | read-only |
| Implementer | `gpt-6-luna` | High | High | estándar | workspace-write, solo worktree |
| Validator | `gpt-6-luna` | High | High | estándar | workspace-write, solo worktree |

Sin red, raíces de escritura adicionales, `danger-full-access` ni agentes nativos. Se debe autorizar el ámbito de escritura por hito, manteniendo `acceptance_tests/`, el plan y README fuera del ámbito del Implementer. El Validator deberá inspeccionar el árbol y criterios originales con sesión independiente. No se acepta una confirmación humana ordinaria de los turnos.

El contrato no confirma esfuerzo efectivo ni que el flag de delegación se aplique en cada hilo. La prueba se debe detener si el perfil o esfuerzo solicitado cambia, sin fallback de modelo/tier.

## Presupuesto condicional propuesto

La lectura no inferencial más reciente fue a las 21:50 UTC del 2026-12-16, fresca al consultarse y con `ordinary_usage_allowed` verdadero. El balance de cinco horas no cumplía la reserva propuesta; la ventana semanal sí la cumplía en esa observación. Los porcentajes no se guardan en Git. La lectura siguiente debe hacerse después del reset de cinco horas y justo antes de cualquier autorización.

| Ventana | Modo | Máximo observado autorizado | Margen | Umbral efectivo propuesto | Reserva mínima restante | Condición inicial |
|---|---|---:|---:|---:|---:|---|
| Cinco horas | `additional` | +8 pp | 3 pp | +5 pp | 15 pp | Balance inicial >18%; volver a leer tras reset |
| Semanal | `additional` | +8 pp | 3 pp | +5 pp | 70 pp | Balance inicial >73% |

Los porcentajes se refieren a puntos de cada ventana y no se suman entre ventanas. No son coste monetario, consumo atribuible a rol ni límite exacto. No seleccionar `all`, no usar créditos de pago y no renovar automáticamente. Si una ventana queda obsoleta, el uso ordinario se deshabilita, el presupuesto alcanza el umbral, la reserva se aproxima, el reset cambia durante la sesión o un turno está en vuelo al solicitar pausa, conservar el estado y detener; cualquier renovación requiere nueva decisión humana y lectura de cuota.

## Límite de trabajo y parada

El plan declara dos hitos dependientes y un ciclo máximo de corrección por hito. El supervisor actual acepta una tarea por hito. En la ruta nominal el tope sería seis turnos por hito (Orchestrator, Implementer y Validator, más una corrección de esos tres roles), doce inicios para ambos hitos.

**El total de 12 es una propuesta, no un gate agregado actualmente aplicado.** Sustituciones de sesión, recuperación de contexto y reanudaciones pueden requerir inicios adicionales. Como el sistema no valida hoy un máximo agregado por ejecución, no se autoriza ni inicia AS.08B hasta que exista una manera revisada de hacer cumplir este tope o Mario autorice explícitamente una política equivalente verificable. No se repiten inicios ambiguos. Se pausa/bloquea ante cuota no disponible, falta de progreso, hallazgo fuera de ámbito, árbol concurrente, resultado estructurado inválido, error de pruebas, no confirmación de interrupción, ownership no reconciliado, publicación ambigua o necesidad de superar presupuesto/ciclos/turnos.

La ejecución no debe avanzar de un hito hasta que Validator apruebe criterios y checks para el tree exacto, el checkpoint se verifique y el push al remoto bare quede identificado. No force push, merge, reset destructivo ni manipulación del fixture.

## Secuencia AS.08B propuesta (no ejecutada)

1. Revisión externa de AS.08A y autorización humana explícita para B, perfiles y límites; resolver los riesgos cooperativos de AS.03/AS.05 o reconocerlos expresamente.
2. Leer de nuevo CLI/protocolo, autenticación ordinaria, Luna/esfuerzo disponible, ambas ventanas y frescura. No iniciar turnos durante preflight. Exigir ventana de cinco horas sobre el reset y ambos presupuestos con reserva/margen.
3. Crear un nuevo repositorio temporal desde el fixture mediante `scripts/prepare-as08-demo.sh`; verificar SHA, rama, remoto bare, estado limpio y ausencia de módulos de implementación.
4. Importar plan y preparar la ejecución desde Agent Studio usando los contratos normales. Revisar el hash de plan, SHA base, ramas, worktree, comandos, scopes por rol, modelo/esfuerzos, presupuesto, política de checkpoint/publicación y autorización completa. Mantener el endpoint público live general bloqueado.
5. Si no existe control verificable del límite agregado de turnos y propiedad/interrupción de procesos, detener antes de `turn/start`. No crear un bypass temporal para ejecutar la prueba.
6. Solo tras cumplir las puertas anteriores y una autorización B explícita, conectar los tres roles independientes al supervisor existente. Observar eventos, IDs de sesión/turno, perfiles solicitados, effort, cuota, pruebas, Validator, commits y push bare por hito. No inferir atribución de consumo por rol.
7. Probar pausa/reanudación únicamente si el supervisor confirma interrupción e identidad de la sesión. Ante ambigüedad, bloquear y conservar cambios. No fabricar correcciones para consumir presupuesto.
8. Revisar el resultado en UI; generar ZIP determinista y verificar hashes, `git.json`, pruebas por hito, cuota, evidencias y `unzip -t`. El informe distingue datos reales, simulados, ausentes e históricos.
9. Confirmar ausencia de cambios en `main`, proyectos personales, configuración global, servicios ajenos y datos privados. Documentar SHA local y del remoto bare; borrar la demo solo después de autorización posterior y fuera del alcance de AS.08A.

## Evidencia AS.08A y matriz

Validar AS.08A con `./scripts/check.sh`, Playwright aislado Chromium y diff checks. El E2E usa API de prueba, App Server simulado, cuotas sintéticas y puertos propios; no demuestra ejecución real.

| Criterio original | Evidencia preparada en A | Pendiente para cierre |
|---|---|---|
| AS08-AC01 | Suite automatizada completa, regresiones y revisión de seguridad. | Resultados finales del chequeo y cierre de riesgos críticos conocidos. |
| AS08-AC02 | Fixture/repo bare listo; simulación no cuenta. | Ejecución real autorizada de dos hitos con los tres roles independientes. |
| AS08-AC03 | Pruebas automatizadas de presupuesto, Git, pausa, recuperación y publicación. | Validación de comportamiento real bajo presupuesto e interrupción autorizados. |
| AS08-AC04 | UI Playwright y evidencia/exportación sintética. | UI, eventos y ZIP trazables a la ejecución real de B. |
| AS08-AC05 | Se preservan main, configuración y proyectos; fixture temporal local. | Confirmación completa tras B; no publicar datos privados. |

Turnos reales nuevos en AS.08A: **0**. Este plan no modifica la planificación original ni representa una autorización.
