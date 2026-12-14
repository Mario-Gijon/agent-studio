# Contrato de planificación v1 — borrador para AS.02

ZIP o carpeta con `plan.yaml`, `PLAN.md` y un Markdown por hito en `milestones/`. Documentos opcionales: REQUIREMENTS.md, ARCHITECTURE.md, CONSTRAINTS.md, DECISIONS.md, TESTING.md y otros referenciados; `references/` para imágenes/esquemas. Rutas relativas POSIX, UTF-8. ZIP con manifiesto en raíz. Importar sin ejecutar nada. AS.02 implementará esquema y ejemplos coherentes con este contrato; si modifica el borrador, registrar migración y actualizar guías.

## Manifiesto
- `schema_version`: cadena `"1.0"`.
- `project`: name, repository (identidad orientativa; usuario selecciona checkout real).
- `implementation`: id, title, description.
- `git`: base_branch, target_branch, commit_per_milestone, auto_push, auto_merge (false obligatorio). Sugerencias; autorización UI prevalece. Remoto y SHA efectivos se resuelven al iniciar.
- `defaults`: model, reasoning por rol (initial/max), max_correction_cycles. Políticas de seguridad son de la aplicación, no del ZIP. Solo Luna.
- `milestones`: lista ordenada no vacía, id único, title, specification (ruta MD), depends_on (lista de IDs), opcional reasoning por rol, max_correction_cycles, validation, evidence, references. `bootstrap_reasoning` es metadato opcional para construcción manual de Agent Studio, no afecta runtime.
- Herencia: defaults por rol; override explícito por rol/hito con initial/max completos. Rechazar initial > max, esfuerzos no soportados, máximos fuera de política, IDs desconocidos/ciclos, rutas inexistentes, campos desconocidos que puedan alterar seguridad. No asumir datos ausentes; documentar valores predeterminados.
- `validation.commands`: opcional lista de `{id, cwd, command, required, timeout_seconds}`. `cwd` relativo al worktree; comando explícito mostrado en autorización; timeout positivo y acotado, salida/exit code registrados. Ninguna ejecución durante importación. No aceptar comandos de origen no autorizado. Cuando aún no exista un comando (bootstrap), se describe en Markdown y se concreta durante el hito; los comandos obligatorios no pueden omitirse silenciosamente.
- `evidence`: opcional flags de screenshots, console_errors, test_results, implementation_report, validation_report, git_diff; screenshots objeto con enabled y viewports width/height. Los informes y pruebas exigidos por Definition of Done no se deshabilitan mediante flags. Durante el bootstrap manual, la revisión independiente de ChatGPT se realiza después del informe de Codex; no fingir que se ejecutó el Validator de una aplicación aún inexistente. Capturas solo si procede.
- `references`: lista opcional de `{path, purpose}`; no adjuntar automáticamente todas las imágenes al contexto.

## Especificación de un hito
Objetivo, contexto/dependencias, alcance, fuera de alcance, diseño técnico, casos límite/restricciones, criterios de aceptación identificables, validación y evidencias. No duplicar documentos generales si no es necesario. Definir qué debe ocurrir ante estados vacíos, errores, permisos, datos faltantes y otros casos relevantes. Distinguir decisiones cerradas de detalles delegados.

## Importación
Safe loader, validación de esquema y semántica, límites de archivos y tamaños, normalización segura, rechazo de traversal/symlinks, validar referencias dentro del plan. No realizar inferencia, no ejecutar hooks/comandos del plan, no crear rama antes de autorización. Snapshot inmutable y hash. Resolver orden topológico estable según orden del manifiesto. Mostrar errores accionables. Versiones incompatibles se rechazan con explicación, no se reinterpretan silenciosamente.
