# Estrategia de pruebas

Validación pragmática: pruebas unitarias/integración y fixtures de protocolo; pocos turnos reales, sin benchmarks repetitivos, sin agotar cuota. Usar repos temporales y datos sintéticos, no los proyectos de trabajo reales. Pruebas independientes de inferencia por defecto.

| Área | Comprobaciones |
|---|---|
| JSON-RPC | handshake, correlación, notificaciones intercaladas, errores, timeout, cierre, mensajes malformados, desconexión, solicitudes entrantes |
| Planes | válido mínimo/completo, versión inválida, campos/IDs duplicados, DAG, niveles, rutas, ZIP traversal/symlink/tamaño, no ejecutar al importar |
| Git | repo temporal y remoto bare, rama nueva/existente, worktree ocupado/sucio, SHA, divergencia, push normal, checkpoint/revert/recuperación no destructiva |
| Agentes | configuración/modelo/tier/esfuerzo, delegación acotada, perfiles, contexto independiente, resultados, no edición de producción por Validator, detección de cambio tras aprobación |
| Cuotas | 300/10080 min, snapshots, actualización, reserva/margen, external usage, reset, lectura obsoleta, ordinaryUsageAllowed, ausencia de ventana, stop sin nuevos trabajos |
| Motor | orden dependencias, fresh thread por hito, éxito, correcciones agotadas, bloqueo, cancelación, restart y reconciliación, no publicar si faltan pruebas |
| UI | flujos reales contra backend/fixture, navegación, cuotas, import, rama, permiso, pause/resume, error y vacío, reconexión WS, responsive |
| Evidencias | capturas, consola/red, timeout Playwright, archivos faltantes, informes/ZIP sanitizados, notificaciones no bloqueantes |
| Seguridad | API local, Origin/Host, autorización mutaciones, no secretos en logs/export, límites del workspace, sin cambio global/sudo/producción |

## Pruebas reales mínimas
AS.01: prueba controlada corta para turno/delegación/esfuerzo/permisos/interrupción (combinar cuando sea seguro). Solo si la cuenta está disponible, con autorización, sin dejar agentes vivos; limitar trabajo y medir solo lo necesario. Si una capacidad no puede probarse, indicar qué falta y ruta alternativa, no declararla aprobada.
AS.03: confirmar configuración de roles/skills/hooks y herramienta de delegación con prueba focal si queda incertidumbre no resuelta. No repetir todo AS.01.
AS.08: una ejecución real pequeña con varios hitos y los tres roles, sobre repo de prueba, tras pasar simulaciones. Usar remoto bare para automatizadas; remoto GitHub de prueba solo si expresamente autorizado. No consumir cuota para simular resets, fallos o límites. Validación final de UI con Playwright y evidencia.

## Evidencia por hito
Comandos exactos, cwd, exit code, resultados y duración cuando disponibles, cobertura de criterios, limitaciones, commit/SHA. No afirmar pruebas no ejecutadas. Logs reducidos/sanitizados. Si una prueba obligatoria está bloqueada, no marcar el hito cerrado. En bootstrap, Codex reporta, ChatGPT revisa diff y evidencia antes de autorizar siguiente hito.
