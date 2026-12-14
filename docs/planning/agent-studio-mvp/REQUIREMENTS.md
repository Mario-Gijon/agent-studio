# Requisitos del MVP

| ID | Requisito verificable |
|---|---|
| FR-01 | Registrar varios repositorios Git locales, consultar su estado y ramas locales/remotas; no mover ni modificar sus directorios de trabajo habituales. |
| FR-02 | Importar ZIP o carpeta conforme a un esquema versionado; mostrar hitos, dependencias, requisitos y problemas antes de inferencia. |
| FR-03 | Seleccionar rama base y crear nueva rama (predeterminado) o continuar una rama de trabajo existente autorizada; registrar SHA de partida y usar worktree propio. |
| FR-04 | Configurar una ejecución con autorización explícita de permisos, ventanas de cuota, presupuesto/margen, rama, remoto, push y notificaciones. El plan solo propone. |
| FR-05 | Ejecutar una implementación activa, hitos secuenciales según dependencias, sin confirmaciones rutinarias. |
| FR-06 | Tres roles Luna: Orchestrator, Implementer, Validator; sesiones independientes; Orchestrator nuevo por hito; delegación nativa preferida. |
| FR-07 | Razonamiento inicial/máximo por rol e hito; escalado justificado y acotado; modelo y tier explícitos, sin fallback ni Fast. |
| FR-08 | Consultar cuotas reales de 300 y 10080 minutos y reinicios; mostrar disponibles y consumo observado, no equivalencia tokens/cuota. |
| FR-09 | Aplicar presupuesto preventivo, detener nuevos trabajos y solicitar interrupción del equipo; no iniciar si falta información de cuota necesaria. |
| FR-10 | Pausa/continuación/stop con persistencia de worktree, sesiones, estado, hallazgos y resultados. No reiniciar hitos aprobados sin motivo. |
| FR-11 | Validator independiente revisa código, criterios, pruebas y regresiones; puede añadir pruebas, no arreglar producción; corrección por Implementer, dos ciclos por defecto. |
| FR-12 | Verificar entregables y estado exacto del código aprobado antes de publicar; commit por hito y push normal si autorizado; verificar SHA remoto. |
| FR-13 | Historial de ejecuciones, hitos y commits; recuperación desde un SHA validado mediante rama nueva o reversión explícita no destructiva; sin reset/force push automático. |
| FR-14 | UI en tiempo real con cuatro secciones: Inicio, Proyectos, Historial, Ajustes. Detalle de ejecución y nueva ejecución como vistas contextuales. |
| FR-15 | Mostrar estado de conexión, cuotas, hitos y agentes, esfuerzo efectivo cuando esté disponible, eventos recientes y errores; no simular actividad ni progreso real. |
| FR-16 | Playwright headless por defecto, visible opcional; capturas, consola y errores relevantes; referencias visuales en planes. Imágenes para revisión humana salvo necesidad. |
| FR-17 | Informes por hito y final, pruebas, SHA, evidencias y ZIP exportable; notificación local de fin/bloqueo/presupuesto. |
| FR-18 | Skills versionadas con procedimientos, scripts reutilizables y plantillas; hooks locales mínimos, solo cuando aporten valor. |
| FR-19 | Instalación, actualización y acceso desde Omarchy; guía de usuario, resolución de problemas, guía ChatGPT, esquema y ejemplos válidos. |

## No funcionales
- NFR-01: no solicitar inferencia para supervisión y automatización determinista; sin llamadas de pago adicionales. No se garantiza ahorro respecto a una sesión única.
- NFR-02: datos locales en Markdown/YAML/JSON/JSONL/CSV; estado atómico, un escritor autorizado, recuperación tras cierre, sin SQLite propia (Codex puede usar almacenamiento interno).
- NFR-03: API enlazada a loopback, protección frente a orígenes no autorizados y solicitudes mutadoras; no exponer App Server. No guardar credenciales ni datos de cuenta en informes públicos.
- NFR-04: adaptador desacoplado de la versión de Codex; detectar incompatibilidad y fallar con explicación; evitar asumir disponibilidad de métodos experimentales.
- NFR-05: permisos amplios tras autorización; distinguir workspace de acceso completo. No prometer aislamiento cuando el proceso dispone del usuario completo.
- NFR-06: estética oscura negra/gris/blanca/morada, navegación compacta, contraste, teclado, estados de carga/error/vacío, sin opciones decorativas.
- NFR-07: validar con mocks y pruebas reproducibles; una prueba integrada real pequeña, sin benchmarking repetitivo ni agotar cuota.
- NFR-08: ninguna aprobación basada exclusivamente en texto del agente; registrar pruebas y huella del código aprobado. No afirmar progreso, esfuerzo ni consumo no observado.

## Fuera de alcance
Multiusuario, varios proyectos concurrentes, otros proveedores/modelos, IDE o editor de planes/agentes, servicio remoto, bases de datos propias, estadísticas avanzadas, memoria autónoma, autoaprendizaje de skills, framework multiagente externo, merge automático y despliegue a producción.
