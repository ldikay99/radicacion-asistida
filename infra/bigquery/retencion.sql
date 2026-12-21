-- =============================================================================
-- Vencimiento de particiones por tabla (retención). Los plazos los define la entidad (tabla de retención documental
-- y concepto jurídico); el código no fija ninguno. Reemplazar cada variable por un número de días o por NULL
-- (sin vencimiento) y ejecutar con `bq query --use_legacy_sql=false --location=<región del dataset>`; procedimiento y reglas de coherencia
-- en docs/modelo_datos.md (Retención). Se puede repetir: cada sentencia deja la opción en el valor indicado.
-- Las siete tablas de una solicitud comparten la partición fecha_recepcion: deben llevar el mismo plazo.
-- =============================================================================

ALTER TABLE `${PROYECTO}.${DATASET}.solicitudes` SET OPTIONS (partition_expiration_days = ${RETENCION_SOLICITUDES});
ALTER TABLE `${PROYECTO}.${DATASET}.fragmentos` SET OPTIONS (partition_expiration_days = ${RETENCION_FRAGMENTOS});
ALTER TABLE `${PROYECTO}.${DATASET}.paginas_leidas`
  SET OPTIONS (partition_expiration_days = ${RETENCION_PAGINAS_LEIDAS});
ALTER TABLE `${PROYECTO}.${DATASET}.datos_extraidos`
  SET OPTIONS (partition_expiration_days = ${RETENCION_DATOS_EXTRAIDOS});
ALTER TABLE `${PROYECTO}.${DATASET}.lecturas_completas`
  SET OPTIONS (partition_expiration_days = ${RETENCION_LECTURAS_COMPLETAS});
ALTER TABLE `${PROYECTO}.${DATASET}.cola_analisis` SET OPTIONS (partition_expiration_days = ${RETENCION_COLA_ANALISIS});
ALTER TABLE `${PROYECTO}.${DATASET}.casos` SET OPTIONS (partition_expiration_days = ${RETENCION_CASOS});
ALTER TABLE `${PROYECTO}.${DATASET}.referencias_recepcion`
  SET OPTIONS (partition_expiration_days = ${RETENCION_REFERENCIAS_RECEPCION});
ALTER TABLE `${PROYECTO}.${DATASET}.eventos_auditoria`
  SET OPTIONS (partition_expiration_days = ${RETENCION_EVENTOS_AUDITORIA});
ALTER TABLE `${PROYECTO}.${DATASET}.verificaciones_externas`
  SET OPTIONS (partition_expiration_days = ${RETENCION_VERIFICACIONES_EXTERNAS});
