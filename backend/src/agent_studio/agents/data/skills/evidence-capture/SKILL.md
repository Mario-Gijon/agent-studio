---
name: evidence-capture
description: Organiza evidencia objetiva sin copiar datos privados.
---

## Recipients
implementer, validator

## Triggers
Al recopilar salida de pruebas, capturas o artefactos.

## Procedure
1. Prefiere exit codes, SHAs y eventos generados por herramientas.
2. Captura solo el viewport y estado necesarios.
3. Sanitiza credenciales y datos personales antes de conservar.
4. Vincula cada evidencia con criterio y tree SHA.

## Restrictions
No captures pantalla completa con información ajena ni inventes artefactos.

## Expected output
Índice breve de evidencia con origen, fecha y criterio.
