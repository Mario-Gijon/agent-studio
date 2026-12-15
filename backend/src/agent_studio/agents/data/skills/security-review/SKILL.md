---
name: security-review
description: Examina límites de confianza, permisos, secretos y rutas.
---

## Recipients
implementer, validator

## Triggers
Al cambiar entradas, procesos, filesystem, Git o políticas.

## Procedure
1. Identifica datos y autoridad recibidos de navegador, plan y agentes.
2. Comprueba canonicalización, autorización y límites de recursos.
3. Revisa secretos, symlinks, argv, red y efectos secundarios.
4. Registra riesgos residuales y prueba una entrada adversa focal.

## Restrictions
No presentes instrucciones como garantía técnica ni registres valores secretos.

## Expected output
Riesgos con escenario, mitigación efectiva y evidencia.
