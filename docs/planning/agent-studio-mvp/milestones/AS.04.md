# AS.04 — Cuotas, presupuestos e interrupciones

**Bootstrap:** Extra High. Dependencias: AS.01, AS.03. Requisitos FR-07/08/09/10, NFR-01/08.

## Objetivo
Controlar gasto observado y detener de forma fiable antes de habilitar autonomía prolongada.

## Implementación
- Servicio de cuotas: mapear bucket codex y ventanas por duración, validar snapshots/ordinaryUsageAllowed, eventos y lecturas moderadas, marca de frescura, reinicio. Mostrar porcentaje disponible y consumido sin equivalencia tokens. CSV local sin datos privados.
- Política de presupuesto por ventana en puntos porcentuales adicionales o todo incluido, margen preventivo y reserva opcional; autorizar baseline, calcular umbral, detectar consumo externo y reset. Adoptar la política conservadora de QUOTA_POLICY.md: pausa ante reset no reconciliable, snapshot obsoleto o ausencia de autorización ordinaria. No rellenar valores desconocidos.
- Comprobar modelo, tier y esfuerzo permitido antes de iniciar trabajo, impedir nuevos turnos al detener. Ningún reset/compra de créditos/fallback/fast automático. Política del plan no puede ampliar autorización.
- Control de interrupción de turno raíz y descendientes: usar mecanismo verificado AS.01/03; identificar sesiones propias, marcar STOPPING y esperar confirmación, persistir resultado. Si no se confirma, estado INTERRUPTION_UNCONFIRMED y notificar, no iniciar más trabajo. Cerrar solo recursos propios. Reanudación básica con nueva lectura y autorización vigente/ampliada, preservar baseline/consumo histórico.
- Exponer contratos de lectura/presupuesto/control para AS.05/06. No prometer umbral exacto ni atribución individual.

## Criterios de aceptación
- AS04-AC01: ventanas 5h/semanal y reset correctos con respuestas reales ya disponibles; eventos simulados actualizan estado sin inferencia.
- AS04-AC02: simulaciones de umbral por cada ventana, margen, reserva, consumo externo, límite pequeño y todo incluido; primero que se alcance detiene nuevos trabajos.
- AS04-AC03: reset, stale, null, error/disconnect y ordinaryUsageAllowed=false/null no permiten iniciar inadvertidamente; consumo acumulado no se pierde por reset.
- AS04-AC04: interrupción confirmada de equipo o estado explícito no confirmado; tests de cancelación tardía y descendientes, sin afectar sesiones externas.
- AS04-AC05: pausa/reanudación conserva worktree y estado; no se presenta cuota exacta por agente ni hard cap.
- AS04-AC06: pruebas automatizadas de política y persistencia, sin consumir cuota deliberadamente. Prueba real corta solo si falta comprobar cancelación.

## Entrega
Servicio, CSV, API/estado, pruebas y reporte de límites reales. No iniciar ejecución autónoma si control crítico falla.
