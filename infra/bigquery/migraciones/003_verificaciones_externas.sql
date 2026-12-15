-- =============================================================================
-- Migración 003: caché de la verificación externa de identidad (registros públicos). Requiere la 002. Se aplica
-- antes de desplegar la versión que la usa; con RAD_VERIFICACION_EXTERNA apagada la tabla no se lee ni se escribe.
-- Reemplazar ${PROYECTO}, ${DATASET} y ${CHECKSUM} (sha256 de este archivo) y ejecutar con
-- `bq query --location=<región del dataset>`; procedimiento en docs/modelo_datos.md. Se puede repetir: si ya está
-- registrada en migraciones_aplicadas termina sin cambios.
-- =============================================================================

CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.migraciones_aplicadas` (
  id           STRING    NOT NULL,
  aplicada_en  TIMESTAMP NOT NULL,
  checksum     STRING    NOT NULL
);

IF EXISTS (SELECT 1 FROM `${PROYECTO}.${DATASET}.migraciones_aplicadas` WHERE id = '003') THEN
  RETURN;
END IF;
IF NOT EXISTS (SELECT 1 FROM `${PROYECTO}.${DATASET}.migraciones_aplicadas` WHERE id = '002') THEN
  RAISE USING MESSAGE = 'aplicar antes la migración 002';
END IF;

CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.verificaciones_externas` (
  huella          STRING    NOT NULL,
  fecha_consulta  DATE      NOT NULL,
  consultado_en   TIMESTAMP NOT NULL,
  datos           JSON      NOT NULL
)
PARTITION BY fecha_consulta
CLUSTER BY huella
OPTIONS (require_partition_filter = TRUE,
         description = 'Caché de verificaciones en registros públicos. Solo agregar.');

INSERT INTO `${PROYECTO}.${DATASET}.migraciones_aplicadas` (id, aplicada_en, checksum)
VALUES ('003', CURRENT_TIMESTAMP(), '${CHECKSUM}');
