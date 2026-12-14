# AS.06 — Interfaz gráfica completa

**Bootstrap:** High (Extra High solo si integración justificada y autorizada). Dependencias: AS.02, AS.04, AS.05. Requisitos FR-01–15 (presentación), NFR-06.

## Objetivo
Aplicación usable sin terminal para el flujo principal, con estética negra/gris/blanca/morada y cuatro secciones. No crear un IDE ni un dashboard de estadísticas.

## Implementación
- Aplicar UI_DESIGN.md y referencia de layout: tema oscuro, tokens, tipografía consistente, iconos Lucide, sidebar compacta, controles claros, foco/contraste, estados de carga/vacío/error. Componentes reutilizables y responsive de escritorio.
- Inicio con cuota real, conexión y ejecución activa; Proyectos con registro de ruta, ramas, importación de ZIP/carpeta y validación; formulario contextual de nueva ejecución con base/target/remoto, permisos, presupuesto y push. Mostrar autorización única y advertencia de acceso completo. No modificar repo al editar campos.
- Vista detalle con hitos, agentes, nivel solicitado/efectivo (desconocido si falta), eventos, presupuesto y pausa/reanudar/detener según estado. WS con reconexión/snapshot; datos reales, no polling de IA ni progreso inventado. Diferenciar STOPPING/PAUSED/BLOCKED/COMPLETED y error de push.
- Historial con puntos de recuperación y acciones de rama/revert explícitas; mostrar informes disponibles, preparar exportación y evidencias de AS.07 sin botones falsos. Ajustes mínimos, lectura de perfiles/skills, rutas y preferencias.
- Integrar backend y errores accionables. Si acción aún no implementada (AS.07), ocultar o mostrar claramente no disponible; no simular funcionalidad. No duplicar políticas de seguridad solo en UI.

## Criterios de aceptación
- AS06-AC01: navegación cuatro secciones, estética según paleta y coherencia visual, datos reales en modo normal.
- AS06-AC02: registrar repo, seleccionar rama/nueva, importar plan, validar, autorizar y lanzar flujo de prueba sin terminal; autorización UI refleja valores efectivos.
- AS06-AC03: ver estados/eventos, pausa/reanudar/detener y presupuesto; reconexión no duplica estado ni muestra falso éxito.
- AS06-AC04: historial/recuperación desde checkpoint en repo de prueba, sin operaciones destructivas automáticas.
- AS06-AC05: pruebas frontend, typecheck, build y Playwright con fixture/servidor simulado; capturas 1920x1080, 1366x768 y 390x844, sin overflow global, errores de consola inesperados o controles inaccesibles. Verificar estados vacíos y teclado.

## Entrega
Capturas locales, informe con recorrido real y pruebas; no subir información personal. Integración final de evidencias/ZIP/notificación en AS.07.
