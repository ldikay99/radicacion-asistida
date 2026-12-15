-- =============================================================================
-- Migración 005: columna de cola `relectura_pendiente` de `solicitudes` (partes de anexos sin leer por tiempo que P1
-- vuelve a leer en una corrida posterior). Requiere la 004. Ejecutar con los jobs P1 y P2 detenidos y ANTES de
-- desplegar la versión que la necesita (esa versión escribe la columna en cada MERGE de la solicitud). Reemplazar
-- ${PROYECTO}, ${DATASET} y ${CHECKSUM} (sha256 de este archivo) y ejecutar con
-- `bq query --location=<región del dataset>`; procedimiento en docs/modelo_datos.md.
-- Se puede repetir: si ya está registrada en migraciones_aplicadas termina sin cambios, y cada paso deja la tabla
-- igual si se vuelve a ejecutar.
-- =============================================================================

CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.migraciones_aplicadas` (
  id           STRING    NOT NULL,
  aplicada_en  TIMESTAMP NOT NULL,
  checksum     STRING    NOT NULL
);

IF EXISTS (SELECT 1 FROM `${PROYECTO}.${DATASET}.migraciones_aplicadas` WHERE id = '005') THEN
  RETURN;
END IF;
IF NOT EXISTS (SELECT 1 FROM `${PROYECTO}.${DATASET}.migraciones_aplicadas` WHERE id = '004') THEN
  RAISE USING MESSAGE = 'aplicar antes la migración 004';
END IF;

-- 1. Columna nueva (al final; el adaptador la escribe por nombre). Las filas existentes quedan en NULL: ninguna
--    solicitud leída con una versión anterior tiene partes sin leer por tiempo registradas.
ALTER TABLE `${PROYECTO}.${DATASET}.solicitudes`
  ADD COLUMN IF NOT EXISTS relectura_pendiente BOOL;

-- 2. Registro.
INSERT INTO `${PROYECTO}.${DATASET}.migraciones_aplicadas` (id, aplicada_en, checksum)
VALUES ('005', CURRENT_TIMESTAMP(), '${CHECKSUM}');
