-- =============================================================================
-- Migración 004: tabla de ejemplos de clasificación (radicados históricos seudonimizados). Requiere la 003. Se puede
-- aplicar con los jobs en marcha: ninguna versión anterior usa la tabla, y la versión que la lee trabaja sin ejemplos
-- mientras la tabla esté vacía. Reemplazar ${PROYECTO}, ${DATASET} y ${CHECKSUM} (sha256 de este archivo) y ejecutar
-- con `bq query --location=<región del dataset>`; procedimiento en docs/modelo_datos.md. Después, cargar los
-- ejemplos con `cli cargar-ejemplos` (docs/operacion.md). Se puede repetir.
-- =============================================================================

CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.migraciones_aplicadas` (
  id           STRING    NOT NULL,
  aplicada_en  TIMESTAMP NOT NULL,
  checksum     STRING    NOT NULL
);

IF EXISTS (SELECT 1 FROM `${PROYECTO}.${DATASET}.migraciones_aplicadas` WHERE id = '004') THEN
  RETURN;
END IF;
IF NOT EXISTS (SELECT 1 FROM `${PROYECTO}.${DATASET}.migraciones_aplicadas` WHERE id = '003') THEN
  RAISE USING MESSAGE = 'aplicar antes la migración 003';
END IF;

CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.ejemplos_clasificacion` (
  ejemplo_id        STRING         NOT NULL,
  texto             STRING         NOT NULL,
  tipo_gestion      STRING         NOT NULL,
  subtipo           STRING,
  tipo_remitente    STRING,
  fecha_radicacion  DATE,
  embedding         ARRAY<FLOAT64>,
  modelo_embedding  STRING         NOT NULL,
  cargado_en        TIMESTAMP      NOT NULL
)
OPTIONS (description = 'Ejemplos seudonimizados para la clasificación. Solo agregar.');

INSERT INTO `${PROYECTO}.${DATASET}.migraciones_aplicadas` (id, aplicada_en, checksum)
VALUES ('004', CURRENT_TIMESTAMP(), '${CHECKSUM}');
