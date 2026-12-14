# Arquitectura técnica

## Componentes
Frontend React + TypeScript + Vite, Tailwind CSS, shadcn/ui, Lucide. Backend Python + FastAPI, REST para comandos/consultas y WebSocket para eventos. Proceso local Codex App Server mediante stdio JSON-RPC; el navegador nunca se conecta directamente a Codex. Git CLI, Playwright, ZIP y notify-send. Dependencias mínimas, lockfiles, entorno Python aislado. Python local 3.14.10: comprobar disponibilidad de dependencias; si alguna no es compatible, justificar una versión aislada compatible sin cambiar el Python global. Node local 22.22.3.

```mermaid
flowchart TD
  UI[React: Inicio / Proyectos / Historial / Ajustes] <-->|REST + WebSocket| API[FastAPI local]
  API --> E[Supervisor determinista]
  E --> Q[Cuotas y políticas]
  E --> G[Git y worktrees]
  E --> P[Planes y persistencia]
  E --> C[Adaptador Codex JSON-RPC]
  C <-->|stdio| S[Codex App Server]
  S --> O[Orchestrator Luna]
  O --> I[Implementer Luna]
  O --> V[Validator Luna]
  E --> R[Resultados, evidencias y notificación]
```

## Módulos orientativos (no imponer capas innecesarias)
```
frontend/src/       # vistas, componentes y cliente API
backend/            # api, codex, execution, projects, plans, quotas, git, results
agents/             # instrucciones de Orchestrator y roles TOML
skills/             # SKILL.md, scripts, referencias, plantillas
hooks/              # configuración y scripts mínimos
schemas/            # esquema versionado de plan
examples/           # planes de ejemplo
scripts/            # arranque, instalación, validaciones
tests/             # fixtures y pruebas según convención elegida
docs/              # diseño, seguimiento, documentación de uso
```

## Integración Codex
- Un proceso dedicado a Agent Studio, no finalizar otras sesiones CLI. Handshake initialize/initialized, solicitudes correlacionadas por id, notificaciones asíncronas, solicitudes entrantes (incluidas aprobaciones), stdout exclusivo del protocolo, stderr separado. Lectura continua sin bloquear la UI, timeouts y cierre controlado. No registrar cargas crudas con datos privados.
- Métodos observados: `account/read`, `account/rateLimits/read`, `model/list`. Contrato declarado de `thread/start`, `thread/resume`, `turn/start`, `turn/interrupt`, eventos de items/turns/agentes/consumo. Confirmar forma exacta con esquemas locales; no usar nombres de herramientas de colaboración como RPC si no están declarados.
- Seleccionar Luna y esfuerzo explícitamente en thread/turn según campos disponibles; tier estándar, no fallback. Verificar respuesta y esfuerzo efectivo cuando expuesto; no confundir solicitado con confirmado. Evitar `collaborationMode` que sobreescriba el esfuerzo. `multiAgentMode` figura deprecado en el esquema 0.175.0; no usarlo como mecanismo de habilitación.
- Preferir subagentes nativos v2, perfiles de rol y esfuerzo generados por hito. Probar si configuración efectiva restringe perfiles, profundidad, modelo y razonamiento. Si no se puede imponer un límite fundamental o interrumpir hijos, usar sesiones independientes supervisadas para esa parte. Conservar misma interfaz `start`, `interrupt`, `status`, `events` y resultados; no construir framework genérico. Una forma alternativa sencilla es que el Orchestrator emita una solicitud de delegación estructurada y Python valide/ejecute la sesión y devuelva el resultado acotado. No diseñar un segundo planificador inteligente.
- Arranque inicial solo si versión/protocolo/auth/modelo/políticas compatibles. No copiar ni modificar configuración global de Codex, reutilizar autenticación existente. Configuración de ejecución aislada y explícita; verificar permisos y carga de skills/hooks. No activar hooks de proyectos desconocidos automáticamente.

## Persistencia
Respetar XDG_CONFIG_HOME/XDG_DATA_HOME con valores por defecto:
```
~/.config/agent-studio/settings.json
~/.local/share/agent-studio/projects.json
~/.local/share/agent-studio/usage.csv
~/.local/share/agent-studio/executions/<id>/
  plan/                  # snapshot validado, hash, solo lectura lógica
  state.json             # ids, fase, intentos, política efectiva, SHA
  events.jsonl           # eventos normalizados, sin datos sensibles
  results/               # informes, pruebas, capturas, git.json
  logs/                  # logs locales acotados, no exportar por defecto
```
Worktrees en ubicación gestionada configurable, fuera del checkout habitual. Escrituras atómicas (temporal en mismo filesystem + rename), bloqueo de ejecución única, backend único escritor de estado; agentes escriben entregables en rutas acotadas. Recuperación reconciliando SHA, worktree y sesiones; no deducir éxito de un proceso desaparecido. Eventos con ID creciente por ejecución; snapshot REST + eventos posteriores para reconexión. Retención sencilla, eliminación solo explícita.

## API interna mínima (propuesta)
GET estado/conexión/cuotas; CRUD limitado de proyectos; listar ramas; importar/validar plan; crear ejecución autorizada; consultar estado/eventos/resultados; pausar/reanudar/detener; ampliar presupuesto manualmente; recuperar desde SHA; exportar ZIP; settings. Contratos definitivos en AS.01–06; no microservicios ni interfaces abstractas que no aporten valor.
