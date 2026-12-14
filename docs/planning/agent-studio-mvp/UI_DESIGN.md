# Diseño visual y experiencia de usuario

Estética oscura moderna inspirada en aplicaciones de escritorio compactas, sin copiar marcas: negro, gris, blanco, violeta/morado. Sin fondo blanco, tarjetas gigantes, gradientes llamativos, exceso de animaciones ni analítica decorativa. Desktop-first para Omarchy; adaptable a ventanas pequeñas. React/Tailwind/shadcn/ui, Lucide. Geist o Inter (elegir una), JetBrains Mono para logs/SHA; fallback local y fuentes sin coste. Usar tokens CSS, no colores dispersos.

## Paleta propuesta
| Token | Valor |
|---|---|
| Background | #101014 |
| Surface | #1C1C24 |
| Border | #35353F |
| Primary text | #F4F4F5 |
| Muted text | #A1A1AA |
| Violet 900 / 700 | #4C1D95 / #6D28D9 |
| Violet 500 / 400 / 200 | #8B5CF6 / #A78BFA / #DDD6FE |
| Success / warning / error | verde suave / ámbar / rojo suave, solo semánticos |
Ajustar tokens por contraste y legibilidad; no usar solo color para comunicar estado. Espaciado consistente, jerarquía clara, focus visible, tipografía compacta. Animación breve y reduced-motion.

## Navegación — cuatro secciones
- **Inicio:** conexión Codex, versión/auth (sin datos privados), cuotas 5h/semanal con % restante y reinicio; ejecución activa, hitos completados, presupuesto observado, rama, roles con esfuerzo/estado, acceso a detalle; proyectos recientes y Nueva ejecución. Estado vacío útil.
- **Proyectos:** registrar carpeta local, listar repositorios/ramas y SHA, seleccionar rama base, nueva/existente, remoto. Importar plan y ver validación previa. Pantalla/dialog contextual de nueva ejecución con permisos, presupuesto por ventana, margen, push y notificación. Confirmación única clara; acceso completo opcional, no habilitado silenciosamente.
- **Historial:** ejecuciones por proyecto, estado, fechas, rama, checkpoints, informes/capturas, exportar ZIP; recuperación desde SHA validado (nueva rama preferida, revert explícito). No editor Git avanzado.
- **Ajustes:** conexión, rutas locales, preferencias, lectura de perfiles/skills/hooks, enlaces a documentación. No editores complejos ni proveedor de IA alternativo.

## Detalle de ejecución
Encabezado con repo/plan/rama, estado real, conexión; progreso por hitos completados; tarjetas compactas de cuota/presupuesto. Lista de hitos con fase y criterios, agentes del actual con modelo/esfuerzo efectivo si se conoce, evento reciente, panel de eventos filtrable sencillo. Pausar/reanudar/detener y ampliar presupuesto según estado. Capturas e informes en detalle de resultado. Diferenciar error de push de fallo de validación. Estado STOPPING hasta confirmar; no prometer instantaneidad. Sin porcentajes estimados de código ni estados inventados. UI reconecta y recupera snapshot; botones deshabilitados con razón cuando no se permite acción.

## Aceptación visual
Capturas 1920x1080 y 1366x768; verificar ventana estrecha (p.ej. 390x844) sin desbordamiento de página ni controles inaccesibles. Navegación teclado, labels y contraste, loaders/error/vacíos, consistencia de tokens. Playwright prueba interacciones reales, no solo screenshots. Maqueta en `references/UI_REFERENCE.md` sirve de guía, no contrato pixel-perfect; priorizar legibilidad. No incluir datos falsos en modo real; fixtures solo entorno de pruebas.
