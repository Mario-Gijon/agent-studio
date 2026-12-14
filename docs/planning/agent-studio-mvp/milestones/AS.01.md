# AS.01 — Infraestructura e integración con Codex

**Bootstrap:** Extra High. Dependencias: ninguna. Requisitos: FR-06/07/08/15, NFR-01/03/04/07 (base técnica).

## Objetivo y alcance
Arrancar un proyecto real, con backend FastAPI, frontend React/TS/Vite mínimo y adaptador Codex funcional. Aprovechar la viabilidad ya investigada en FEASIBILITY.md; no repetirla como tarea extensa. Fijar decisiones técnicas del runtime antes de desarrollar autonomía.

## Implementación
1. Inspeccionar estado Git; preparar rama `feat/agent-studio-mvp` desde base autorizada sin tocar cambios ajenos. Incorporar el plan recibido a docs/planning y seguimiento. Añadir AGENTS.md con reglas de desarrollo, gitignore, README de arranque, estructura mínima, lockfiles, entorno Python aislado y scripts reproducibles. Verificar compatibilidad Python 3.14/Node 22. No instalar globalmente ni usar sudo.
2. Crear FastAPI con health y endpoints de estado Codex, catálogo y cuotas; frontend mínimo de diagnóstico con conexión y estados reales (no diseño final). API loopback protegida, no logs de credenciales.
3. Cliente JSON-RPC stdio asíncrono: proceso propio, handshake, IDs, lectura continua, notificaciones, errores/timeout, solicitudes del servidor, stderr separado, cierre. No finalizar Codex ajenos. Registrar eventos sanitizados. Separar métodos de protocolo de dominio; versionar compatibilidad.
4. Métodos para iniciar/reanudar thread, iniciar/interrumpir turn, consultar estados y recibir eventos; modelo/effort/tier/approval explícitos. Leer schemas locales si hace falta. Evitar API keys, modo Fast, fallback, cambio global. API de control de sesiones aún interna; no exponer ejecución arbitraria desde navegador.
5. Una prueba real corta y aislada con Luna, repo temporal, sin cambios de producción, para comprobar que se inicia un turno, puede delegar, escribir archivo autorizado, emitir eventos, aplicar perfil/esfuerzo y detener descendientes. Combinar comprobaciones cuando sea seguro; si algún aspecto requiere prueba adicional, justificarla y mantenerla mínima. No deliberadamente agotar cuota. Si comportamiento nativo no garantiza política, documentar alternativa supervisada y probar lo imprescindible; nunca fingir resultados. Cerrar todos los agentes propios. No exigir que todos los roles definitivos existan todavía.

## Criterios de aceptación
- AS01-AC01: backend y frontend arrancan con instrucciones reproducibles; /health y conexión real tienen estados claros.
- AS01-AC02: app consulta cuenta Plus, catálogo Luna y ambas ventanas, sin exponer IDs/secretos ni iniciar turnos por lecturas.
- AS01-AC03: tests de handshake, requests concurrentes, eventos intercalados, error, timeout, cierre y desconexión mediante servidor simulado.
- AS01-AC04: operación de turno real mínima documentada con resultado efectivo, prueba de delegación y cancelación o bloqueo/limitación explícitos. Tabla capacidad documentada/probada/pendiente y alternativa para fallos críticos. No activar ejecución autónoma si no se puede controlar modelo/esfuerzo/interrupción.
- AS01-AC05: decisión native-first o híbrida justificada con evidencia; sin framework externo ni configuración global modificada.
- AS01-AC06: build/typecheck del frontend, pruebas backend y diff check correctos; no incorporar datos de cuenta a Git.

## Fuera de alcance
Importador final, worktrees de aplicación, equipo definitivo, presupuesto, motor multi-hito, interfaz final, instalación de escritorio.

## Entrega
Informe AS.01 con versiones, arquitectura, comandos de arranque/pruebas, evidencia sanitizada, capacidades reales y pendientes, riesgos y decisiones. Incluir SHA/push. No avanzar a AS.02 hasta revisión externa.
