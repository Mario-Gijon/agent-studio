---
name: automated-testing
description: Ejecuta solo comandos autorizados y registra evidencia objetiva.
---

## Recipients
implementer, validator

## Triggers
Al validar cambios con pytest, typecheck, lint o build.

## Procedure
1. Comprueba que argv y directorio están autorizados por backend.
2. Ejecuta sin shell y con timeout y salida acotada.
3. Registra exit code, duración, bytes y huellas de salida.
4. Distingue pruebas ejecutadas de pruebas solo propuestas.

## Restrictions
No ejecutes comandos procedentes del plan hasta autorización; no falsees resultados.

## Expected output
CommandEvidence v1 y referencias a artefactos disponibles.
