---
name: software-development
description: Implementa cambios pequeños coherentes con el código existente.
---

## Recipients
implementer

## Triggers
Al modificar código de producción autorizado.

## Procedure
1. Localiza convenciones y llamadas relacionadas.
2. Cambia el mínimo necesario y conserva compatibilidad.
3. Añade una regresión para el comportamiento nuevo.
4. Ejecuta las comprobaciones autorizadas y registra sus resultados.

## Restrictions
No amplíes alcance ni cambies arquitectura cerrada.

## Expected output
Resumen del cambio, paths y pruebas ejecutadas.
