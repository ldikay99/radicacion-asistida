-- =============================================================================
-- Migración 001: columnas de cola de `casos` y agrupamiento por estado.
-- Para una tabla `casos` creada con una versión anterior de infra/bigquery/esquema.sql
-- (CREATE TABLE IF NOT EXISTS no modifica una tabla existente).
-- Ejecutar con los jobs P1 y P2 detenidos. Reemplazar ${PROYECTO}, ${DATASET} y ${CHECKSUM} (sha256 de este
-- archivo) y ejecutar con `bq query --location=<región del dataset>`; procedimiento en docs/modelo_datos.md.
-- Se puede repetir: si ya está registrada en migraciones_aplicadas termina sin cambios, y cada paso deja la tabla
-- igual si se vuelve a ejecutar.
-- =============================================================================

CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.migraciones_aplicadas` (
  id           STRING    NOT NULL,
  aplicada_en  TIMESTAMP NOT NULL,
  checksum     STRING    NOT NULL
);

IF EXISTS (SELECT 1 FROM `${PROYECTO}.${DATASET}.migraciones_aplicadas` WHERE id = '001') THEN
  RETURN;
END IF;

-- 1. Columnas nuevas (se agregan al final; el adaptador las escribe por nombre).
ALTER TABLE `${PROYECTO}.${DATASET}.casos`
  ADD COLUMN IF NOT EXISTS lectura_evaluada INT64,
  ADD COLUMN IF NOT EXISTS conciliacion STRING,
  ADD COLUMN IF NOT EXISTS proxima_conciliacion TIMESTAMP,
  ADD COLUMN IF NOT EXISTS adjuntos_pendientes INT64,
  ADD COLUMN IF NOT EXISTS formulario_enviado BOOL,
  ADD COLUMN IF NOT EXISTS numero_radicado STRING,
  ADD COLUMN IF NOT EXISTS proximo_envio_formulario TIMESTAMP,
  ADD COLUMN IF NOT EXISTS huella_documento STRING;

-- 2. Llenado desde el caso completo (`datos`), solo donde la columna está vacía. La huella del documento no se
--    calcula en SQL: queda vacía y la recalcula la aplicación con su llave (`cli recalcular-huellas`).
UPDATE `${PROYECTO}.${DATASET}.casos`
SET
  lectura_evaluada = COALESCE(lectura_evaluada, LAX_INT64(datos.lectura_evaluada), 0),
  conciliacion = COALESCE(conciliacion, JSON_VALUE(datos.conciliacion.estado)),
  proxima_conciliacion = COALESCE(proxima_conciliacion, TIMESTAMP(JSON_VALUE(datos.conciliacion.proxima_consulta))),
  adjuntos_pendientes = COALESCE(adjuntos_pendientes,
                                 ARRAY_LENGTH(JSON_QUERY_ARRAY(datos.radicacion.adjuntos_pendientes)), 0),
  formulario_enviado = COALESCE(formulario_enviado, JSON_VALUE(datos.formulario_enviado_en) IS NOT NULL),
  numero_radicado = COALESCE(numero_radicado, JSON_VALUE(datos.conciliacion.numero_radicado),
                             IF(LAX_BOOL(datos.radicacion.exitoso), JSON_VALUE(datos.radicacion.numero_radicado),
                                NULL)),
  proximo_envio_formulario = COALESCE(
    proximo_envio_formulario,
    TIMESTAMP(JSON_VALUE(datos.proximo_envio_formulario)),
    IF(estado IN ('enviada_formulario', 'esperando_documento') AND JSON_VALUE(datos.formulario_enviado_en) IS NULL
       AND COALESCE(LAX_INT64(datos.intentos_formulario), 0) = 0, actualizado_en, NULL)),
  huella_documento = NULL
WHERE fecha_recepcion >= DATE '1970-01-01';

-- 3. Agrupamiento por estado, conciliación y solicitud, solo si la tabla aún no lo tiene. `bq update
--    --clustering_fields` solo aplica a los datos que se escriban después; para reagrupar lo existente se reemplaza
--    la tabla con su propio contenido en una sola sentencia (atómica). Después, volver a aplicar policy tags y
--    permisos de la tabla.
IF NOT EXISTS (SELECT 1 FROM `${PROYECTO}.${DATASET}.INFORMATION_SCHEMA.COLUMNS`
               WHERE table_name = 'casos' AND column_name = 'estado' AND clustering_ordinal_position = 1) THEN
  CREATE OR REPLACE TABLE `${PROYECTO}.${DATASET}.casos` (
    solicitud_id          STRING    NOT NULL,
    fecha_recepcion       DATE      NOT NULL,
    estado                STRING    NOT NULL,
    datos                 JSON      NOT NULL,
    lectura_evaluada      INT64,
    conciliacion          STRING,
    proxima_conciliacion  TIMESTAMP,
    adjuntos_pendientes   INT64,
    formulario_enviado    BOOL,
    numero_radicado       STRING,
    actualizado_en        TIMESTAMP NOT NULL,
    proximo_envio_formulario TIMESTAMP,
    huella_documento      STRING
  )
  PARTITION BY fecha_recepcion
  CLUSTER BY estado, conciliacion, solicitud_id
  OPTIONS (require_partition_filter = TRUE)
  AS SELECT solicitud_id, fecha_recepcion, estado, datos, lectura_evaluada, conciliacion, proxima_conciliacion,
            adjuntos_pendientes, formulario_enviado, numero_radicado, actualizado_en, proximo_envio_formulario,
            huella_documento
     FROM `${PROYECTO}.${DATASET}.casos`
     WHERE fecha_recepcion >= DATE '1970-01-01';
END IF;

-- 4. Registro.
INSERT INTO `${PROYECTO}.${DATASET}.migraciones_aplicadas` (id, aplicada_en, checksum)
VALUES ('001', CURRENT_TIMESTAMP(), '${CHECKSUM}');
