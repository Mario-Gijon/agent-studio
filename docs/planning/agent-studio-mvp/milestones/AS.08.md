# AS.08 — Validación integral y correcciones

**Bootstrap:** Extra High. Dependencias: AS.01–AS.07. Requisitos: todos los funcionales disponibles, NFR-01–08.

## Objetivo
Cerrar fallos reales de integración y demostrar un flujo completo con Luna. No hacer benchmarking ni comparaciones exhaustivas.

## Implementación y validación
- Ejecutar suite completa automatizada (Python, frontend, integración, Playwright, Git temporal), revisar riesgos de seguridad de importación/API/secretos/permisos, estado/atomicidad/reanudación y políticas. Corregir fallos, añadir regresiones. No debilitar tests.
- Crear repo temporal pequeño con plan v1 de dos o tres hitos, criterios simples y verificables (p.ej. funcionalidad mínima y test/interfaz mínima); sin tocar proyectos reales. Una ejecución real autorizada con los tres roles Luna, presupuesto pequeño establecido por Mario, sin extra créditos, preferir perfiles Medium/High suficientes. Validar modelo/esfuerzo, contextos, no aprobación rutinaria, eventos, progreso, correcciones si surgen naturalmente, commits y resultados. Remoto bare para prueba; GitHub temporal solo si Mario autoriza. No crear errores artificiales costosos para forzar iteraciones de IA; usar fixtures para fallos.
- Confirmar stop/reanudación reales si aún no demostrado, con prueba mínima y sin agotar presupuesto. Si un fallo impide terminar, corregir focalmente y reanudar; no repetir todo por métricas. Si política fundamental no se cumple, no dar MVP por estable.
- Revisar experiencia visual final en desktop/ventana estrecha, errores, ausencia de datos y reconexión. Verificar ZIP de evidencias y notificación. Registrar límites conocidos, observaciones de consumo solo a título informativo.

## Criterios de aceptación
- AS08-AC01: suite completa aprobada; regresiones corregidas; no vulnerabilidad/defecto crítico conocido sin resolver.
- AS08-AC02: ejecución real pequeña multi-hito completada, roles independientes, modelo y esfuerzo controlados, sin confirmaciones ordinarias; si bloqueada por cuenta/entorno, evidencia y estado parcial, no falso aprobado.
- AS08-AC03: presupuesto e interrupción, reanudación, publicación y recuperación demostrados en pruebas pertinentes; simulaciones claramente diferenciadas de ejecución real.
- AS08-AC04: capturas de UI, pruebas funcionales y exportación reproducible; informe final trazable a SHA validado.
- AS08-AC05: sin cambios a proyectos reales/configuración global ni datos de cuenta publicados; decisiones y limitaciones documentadas.

## Entrega
Informe integral con matriz requisitos→evidencia, defectos corregidos, resultado real vs simulado, SHA, ZIP sanitizado y pendientes. No merge a main.
