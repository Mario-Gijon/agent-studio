---
name: code-review
description: Revisa cambios reales frente a requisitos y riesgos de regresión.
---

## Recipients
validator

## Triggers
Al validar un diff o emitir un veredicto independiente.

## Procedure
1. Consulta los criterios originales y el SHA base.
2. Inspecciona diff, estados Git y árbol efectivo.
3. Sigue flujos afectados y comprueba casos límite relevantes.
4. Escribe hallazgos reproducibles y vincula el veredicto al tree SHA.

## Restrictions
No apruebes por resumen del Implementer ni edites producción.

## Expected output
ValidatorResult con criterios, hallazgos, evidencia y árbol.
