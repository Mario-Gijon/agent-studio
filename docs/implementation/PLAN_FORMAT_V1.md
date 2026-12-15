# Formato de planes v1

El contrato normativo está en [`schemas/plan-v1.schema.json`](../../schemas/plan-v1.schema.json). Las carpetas de ejemplo están en [`plan-v1-minimal`](../../examples/plan-v1-minimal/) y [`plan-v1-complete`](../../examples/plan-v1-complete/).

## Importación

- `plan.yaml` debe estar en la raíz y usar `schema_version: "1.0"`.
- Se aceptan ZIP y carpetas. La API local recibe ZIP binario o una lista de rutas/contenidos codificados en base64; el servicio Python también valida directorios locales.
- Límites actuales: ZIP comprimido 15 MiB, total descomprimido 50 MiB, 10 MiB por archivo, 512 entradas, relación de compresión máxima 200:1 y `plan.yaml` de 2 MiB. YAML admite hasta 50.000 nodos y profundidad 64; aliases y anchors se rechazan.
- Rutas relativas POSIX; se rechazan traversal, rutas absolutas, symlinks, archivos especiales, colisiones y campos desconocidos.
- La importación valida estructura, referencias locales, DAG, razonamiento, comandos propuestos y evidencias. No ejecuta comandos, hooks, scripts ni inferencia.
- Cada snapshot validado se copia bajo `$XDG_DATA_HOME/agent-studio/projects/<project-id>/plans/<snapshot-id>/`. El hash SHA-256 incluye rutas normalizadas y bytes de todos los archivos. Antes de listar o utilizar el snapshot se vuelve a validar el esquema y el hash.
- La propuesta Git se separa de la importación. Los campos del plan son sugerencias; `auto_push` no autoriza push y `auto_merge` debe ser `false`.

## Compatibilidad

El directorio aprobado `docs/planning/agent-studio-mvp/` se importa con v1 sin modificarlo ni migrarlo. El esquema se empaqueta también en la distribución Python para que la validación no dependa de la ruta del checkout.
