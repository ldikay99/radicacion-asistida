-- =============================================================================
-- Migración 002: índice vectorial sin uso, columnas que se escribían y nunca se leían, y huella del documento con
-- llave. Requiere la 001. Ejecutar con los jobs P1 y P2 detenidos y ANTES de desplegar la versión que la necesita
-- (esa versión ya no escribe las columnas retiradas). Reemplazar ${PROYECTO}, ${DATASET} y ${CHECKSUM} (sha256 de
-- este archivo) y ejecutar con `bq query --location=<región del dataset>`; procedimiento en docs/modelo_datos.md.
-- Se puede repetir: si ya está registrada en migraciones_aplicadas termina sin cambios, y cada paso deja las
-- tablas igual si se vuelve a ejecutar.
-- =============================================================================

CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.migraciones_aplicadas` (
  id           STRING    NOT NULL,
  aplicada_en  TIMESTAMP NOT NULL,
  checksum     STRING    NOT NULL
);

IF EXISTS (SELECT 1 FROM `${PROYECTO}.${DATASET}.migraciones_aplicadas` WHERE id = '002') THEN
  RETURN;
END IF;
IF NOT EXISTS (SELECT 1 FROM `${PROYECTO}.${DATASET}.migraciones_aplicadas` WHERE id = '001') THEN
  RAISE USING MESSAGE = 'aplicar antes la migración 001';
END IF;

-- 1. La búsqueda filtra por solicitud y se resuelve en memoria: el índice vectorial no se usa y su almacenamiento
--    se factura.
DROP VECTOR INDEX IF EXISTS ix_fragmentos_embedding ON `${PROYECTO}.${DATASET}.fragmentos`;

-- 2. Columnas que se escribían y nunca se leían (el dato sigue en `datos` cuando aplica).
ALTER TABLE `${PROYECTO}.${DATASET}.solicitudes`
  DROP COLUMN IF EXISTS canal,
  DROP COLUMN IF EXISTS estado,
  DROP COLUMN IF EXISTS actualizado_en;
ALTER TABLE `${PROYECTO}.${DATASET}.cola_analisis` DROP COLUMN IF EXISTS estado;
ALTER TABLE `${PROYECTO}.${DATASET}.lecturas_completas` DROP COLUMN IF EXISTS marcado_en;
ALTER TABLE `${PROYECTO}.${DATASET}.referencias_recepcion` DROP COLUMN IF EXISTS capa;
ALTER TABLE `${PROYECTO}.${DATASET}.datos_extraidos`
  DROP COLUMN IF EXISTS metodo,
  DROP COLUMN IF EXISTS verificado;

-- 3. La huella del documento pasa de sha256 sin sal a HMAC-SHA256 con llave: se borran las huellas anteriores y la
--    aplicación las recalcula para los casos con conciliación pendiente (`cli recalcular-huellas`).
UPDATE `${PROYECTO}.${DATASET}.casos`
SET huella_documento = NULL
WHERE fecha_recepcion >= DATE '1970-01-01' AND huella_documento IS NOT NULL;

-- 4. Registro.
INSERT INTO `${PROYECTO}.${DATASET}.migraciones_aplicadas` (id, aplicada_en, checksum)
VALUES ('002', CURRENT_TIMESTAMP(), '${CHECKSUM}');
