---
name: backend-development
description: Implementa contratos backend estrictos y operaciones locales acotadas.
---

## Recipients
implementer

## Triggers
Al cambiar FastAPI, servicios, persistencia o adaptadores.

## Procedure
1. Valida en el límite de entrada y separa propuesta de autorización.
2. Mantén errores sanitizados, timeouts y límites de salida.
3. Reutiliza servicios existentes y añade pruebas del caso límite.
4. Verifica que la operación no genera inferencia innecesaria.

## Restrictions
No expongas credenciales, rutas arbitrarias ni mutaciones sin autorización.

## Expected output
Contrato, error esperado y pruebas correspondientes.
