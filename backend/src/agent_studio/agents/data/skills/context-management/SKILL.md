---
name: context-management
description: Transfiere continuidad breve sin depender del chat privado.
---

## Recipients
orchestrator, implementer, validator

## Triggers
Al crear una sesión, reanudar trabajo o corregir hallazgos.

## Procedure
1. Lee solo especificación, restricciones y rutas necesarias.
2. Añade decisiones, estado objetivo, trabajo pendiente y referencias.
3. Omite razonamientos previos y hechos recuperables de Git o scripts.
4. Usa ContinuityPacket v1 para renovar contexto.

## Restrictions
No copies conversaciones completas, secretos ni historiales de cuenta.

## Expected output
Paquete de continuidad pequeño con SHA y referencias.
