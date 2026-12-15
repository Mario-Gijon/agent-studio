---
name: debugging
description: Reproduce fallos y corrige su causa con evidencia mínima.
---

## Recipients
implementer, validator

## Triggers
Al investigar un fallo reproducible o una regresión.

## Procedure
1. Registra entrada, estado y resultado observado.
2. Reduce el caso hasta aislar la condición causal.
3. Añade una prueba que falle antes del arreglo.
4. Aplica la corrección y repite el caso y la regresión cercana.

## Restrictions
No ocultes errores, reintentes efectos ambiguos ni modifiques datos reales.

## Expected output
Pasos de reproducción, causa y prueba de regresión.
