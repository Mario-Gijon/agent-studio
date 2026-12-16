---
name: evidence-capture
description: Organiza evidencia objetiva sin copiar datos privados.
---

## Recipients
implementer, validator

## Triggers
Al recopilar salida de pruebas, capturas o artefactos.

## Procedure
1. Prefiere exit codes, SHAs y eventos persistidos por herramientas; nunca conviertas una afirmación del agente en check objetivo.
2. Para navegador, ejecuta `node frontend/tools/browser-evidence.mjs` solo contra el origen loopback autorizado y desde un contexto headless aislado. Registra el modo (`synthetic`, `simulated`, `real` o `unknown`) únicamente con evidencia.
3. Captura solo viewports y estados requeridos por el hito. Inspecciona la imagen; el nombre, tamaño y hash no prueban que esté libre de datos sensibles.
4. Guarda los artefactos bajo la carpeta de salida autorizada. Para asociarlos a una ejecución, usa Resultados → Añadir evidencia local y verifica hito, SHA, intento y clasificación antes de exportar.
5. La carga del usuario se marca `user_submitted`, no como validación del Validator; la evidencia obsoleta se conserva en el índice y se omite del contenido vigente del ZIP.

## Restrictions
No captures pantalla completa con información ajena ni inventes artefactos. No leas/escribas fuera del directorio autorizado ni accedas a credenciales, cookies o perfiles personales. Si el perfil runtime no puede ejecutar Node/Playwright o asociar artefactos de forma autorizada, deja documentado el acceso pendiente.

## Expected output
Índice breve de evidencia con origen, fecha y criterio.
