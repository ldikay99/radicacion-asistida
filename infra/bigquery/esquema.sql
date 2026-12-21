-- Base de conocimiento en BigQuery, versión 1 del esquema. Reemplazar ${PROYECTO}, ${DATASET} y ${REGION} y ejecutar con
-- `bq query --use_legacy_sql=false --location=${REGION}`. Columnas, datos personales, costos y procedimiento: docs/modelo_datos.md.

CREATE SCHEMA IF NOT EXISTS `${PROYECTO}.${DATASET}`
OPTIONS (location = '${REGION}', description = 'Base de conocimiento de recepción y radicación');

-- ----------------------------------------------------------------------------- solicitudes
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.solicitudes` (
  solicitud_id     STRING    NOT NULL,
  fecha_recepcion  DATE      NOT NULL,   -- partición; fecha (UTC) de llegada al buzón o al canal (recibido_en)
  datos            JSON      NOT NULL,   -- modelo Solicitud completo (sin el HTML del cuerpo)
  relectura_pendiente BOOL               -- algún anexo con partes sin leer por tiempo que P1 vuelve a leer
)
PARTITION BY fecha_recepcion
CLUSTER BY solicitud_id
OPTIONS (require_partition_filter = TRUE,
         description = 'Una fila por solicitud (MERGE parametrizado).');

-- ----------------------------------------------------------------------------- fragmentos
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.fragmentos` (
  fragmento_id      STRING    NOT NULL,
  solicitud_id      STRING    NOT NULL,
  fecha_recepcion   DATE      NOT NULL,
  documento_id      STRING    NOT NULL,
  documento_nombre  STRING    NOT NULL,
  tipo_documento    STRING    NOT NULL,
  pagina            INT64,
  orden             INT64     NOT NULL,
  tipo              STRING    NOT NULL,
  texto             STRING    NOT NULL,
  padre_id          STRING,              -- recuperación padre-hijo
  sospechoso        BOOL      NOT NULL,  -- instrucción oculta: se cita, nunca se obedece
  origen_texto      STRING,              -- nativo | ocr | ocr_reintento | vision
  confianza_lectura FLOAT64,             -- confianza de la lectura (OCR) de la página
  requiere_revision BOOL,                -- lectura dudosa: los datos citados no se dan por verificados
  texto_compacto    STRING    NOT NULL,  -- normalizado para búsqueda exacta (1.023.456 -> 1023456)
  palabras          ARRAY<STRING>,       -- palabras normalizadas para la búsqueda por palabras
  vector            ARRAY<FLOAT64>,      -- vector del fragmento para la búsqueda por significado
  modelo_vector     STRING,              -- modelo y versión que produjo el vector; si no es el vigente no se usa
  insertado_en      TIMESTAMP NOT NULL   -- la lectura toma la última versión por fragmento_id
)
PARTITION BY fecha_recepcion
CLUSTER BY solicitud_id, documento_id
OPTIONS (require_partition_filter = TRUE,
         description = 'Fragmentos con su origen y vector. Solo agregar.');

-- ----------------------------------------------------------------------------- páginas leídas
-- Cómo se leyó cada página de cada anexo y de cada documento dentro de él, también las que no dieron texto o
-- quedaron sin leer. Solo agregar: la lectura toma la fila más reciente por documento_id y pagina.
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.paginas_leidas` (
  solicitud_id      STRING    NOT NULL,
  fecha_recepcion   DATE      NOT NULL,
  documento_id      STRING    NOT NULL,  -- anexo, o documento dentro del anexo (anx_…:1)
  documento_nombre  STRING    NOT NULL,
  pagina            INT64,               -- desde 1; NULL en un documento sin páginas
  total_paginas     INT64,               -- páginas del documento
  origen_texto      STRING    NOT NULL,  -- nativo | ocr | ocr_reintento | vision
  estado            STRING    NOT NULL,  -- aceptada | baja_calidad | vacia | sin_leer
  motivo            STRING,              -- en_blanco, tiempo_ocr, error_lectura, causa de la baja calidad
  confianza_lectura FLOAT64,             -- confianza media del OCR de la página
  requiere_revision BOOL      NOT NULL,  -- lectura dudosa
  giro              INT64     NOT NULL,  -- grados que se giró la página para leerla
  insertado_en      TIMESTAMP NOT NULL
)
PARTITION BY fecha_recepcion
CLUSTER BY solicitud_id, documento_id
OPTIONS (require_partition_filter = TRUE,
         description = 'Lectura de cada página de los anexos. Solo agregar.');

-- ----------------------------------------------------------------------------- datos extraídos
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.datos_extraidos` (
  solicitud_id      STRING    NOT NULL,
  fecha_recepcion   DATE      NOT NULL,
  campo             STRING    NOT NULL,
  valor             STRING    NOT NULL,
  fragmento_id      STRING    NOT NULL,  -- evidencia: fragmento citado
  documento_nombre  STRING    NOT NULL,
  pagina            INT64,
  cita              STRING    NOT NULL,  -- texto literal del fragmento
  insertado_en      TIMESTAMP NOT NULL   -- la lectura deduplica por campo + valor + fragmento_id
)
PARTITION BY fecha_recepcion
CLUSTER BY solicitud_id, campo
OPTIONS (require_partition_filter = TRUE,
         description = 'Datos de las reglas de P1 con su evidencia. Solo agregar.');

-- ----------------------------------------------------------------------------- lectura completa
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.lecturas_completas` (
  solicitud_id     STRING    NOT NULL,
  fecha_recepcion  DATE      NOT NULL
)
PARTITION BY fecha_recepcion
CLUSTER BY solicitud_id
OPTIONS (require_partition_filter = TRUE,
         description = 'Marca de lectura completa de una solicitud. Solo agregar.');

-- ----------------------------------------------------------------------------- cola de análisis (P1)
-- Una fila por solicitud lista para P2. Cada marca de P1 sube lectura_version; P2 atiende las solicitudes sin
-- caso o con lectura_version mayor que casos.lectura_evaluada.
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.cola_analisis` (
  solicitud_id     STRING    NOT NULL,
  fecha_recepcion  DATE      NOT NULL,
  lectura_version  INT64     NOT NULL,
  actualizado_en   TIMESTAMP NOT NULL    -- orden de atención: las más antiguas primero
)
PARTITION BY fecha_recepcion
CLUSTER BY solicitud_id
OPTIONS (require_partition_filter = TRUE,
         description = 'Cola de análisis escrita por P1 (MERGE parametrizado).');

-- ----------------------------------------------------------------------------- casos (P2)
-- Columnas de cola materializadas en cada MERGE: las consultas de cola no leen el JSON.
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.casos` (
  solicitud_id          STRING    NOT NULL,
  fecha_recepcion       DATE      NOT NULL,
  estado                STRING    NOT NULL,   -- EstadoSolicitud: cerrada_sin_radicar es final (sale de todas las colas)
  datos                 JSON      NOT NULL,   -- modelo Caso completo (reclamo, versión y conciliación incluidos)
  lectura_evaluada      INT64,                -- versión de lectura de P1 ya atendida
  conciliacion          STRING,               -- pendiente | conciliada | sin_conciliar
  proxima_conciliacion  TIMESTAMP,            -- próxima consulta de la radicación final
  adjuntos_pendientes   INT64,                -- adjuntos del radicado sin confirmar
  formulario_enviado    BOOL,                 -- envío al formulario confirmado
  numero_radicado       STRING,               -- radicado asociado al caso (por API o conciliado)
  actualizado_en        TIMESTAMP NOT NULL,
  proximo_envio_formulario TIMESTAMP,         -- próximo envío al formulario (NULL: enviado o intentos agotados)
  huella_documento      STRING                -- HMAC-SHA256 (RAD_LLAVE_SEUDONIMO) del documento del afectado
)
PARTITION BY fecha_recepcion
CLUSTER BY estado, conciliacion, solicitud_id
OPTIONS (require_partition_filter = TRUE,
         description = 'Un caso por solicitud con sus columnas de cola (MERGE parametrizado).');

-- ----------------------------------------------------------------------------- candado de corridas
-- Una fila por job: la ejecución que la tiene vigente trabaja en exclusión; las demás terminan.
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.candados_corrida` (
  job             STRING    NOT NULL,   -- p1 | p2
  corrida_id      STRING    NOT NULL,   -- ejecución que tiene el candado
  vence_en        TIMESTAMP NOT NULL,   -- vencido: cualquier ejecución puede tomarlo
  actualizado_en  TIMESTAMP NOT NULL
)
OPTIONS (description = 'Candado por job con vencimiento (DML condicionado).');

-- Filas iniciales (obligatorias): la toma del candado solo actualiza la fila de su job y falla si no existe.
MERGE `${PROYECTO}.${DATASET}.candados_corrida` AS T
USING (SELECT job FROM UNNEST(['p1', 'p2']) AS job) AS S
ON T.job = S.job
WHEN NOT MATCHED THEN
  INSERT (job, corrida_id, vence_en, actualizado_en)
  VALUES (S.job, '', TIMESTAMP '1970-01-01 00:00:00+00', CURRENT_TIMESTAMP());

-- ----------------------------------------------------------------------------- referencias de recepción
-- Huellas (sha256) de id externo, contenido e hilo de cada solicitud: deduplicación entre corridas e
-- instancias. Sin valores en claro. Consulta por huella dentro de la ventana de fechas del adaptador.
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.referencias_recepcion` (
  huella          STRING    NOT NULL,
  solicitud_id    STRING    NOT NULL,
  fecha_registro  DATE      NOT NULL,
  registrado_en   TIMESTAMP NOT NULL    -- orden: la más antigua es la original
)
PARTITION BY fecha_registro
CLUSTER BY huella
OPTIONS (require_partition_filter = TRUE,
         description = 'Referencias de recepción para deduplicar. Solo agregar.');

-- ----------------------------------------------------------------------------- verificaciones externas (P2)
-- Caché de los registros públicos de personas y empresas: una fila por consulta definitiva (registrada o no
-- registrada), solo agregar. La lectura toma la más reciente de cada huella dentro de la vigencia
-- (RAD_VERIFICACION_VIGENCIA_DIAS). Sin el número en claro: huella = HMAC-SHA256 (RAD_LLAVE_SEUDONIMO) de la clase, el
-- tipo y el número.
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.verificaciones_externas` (
  huella          STRING    NOT NULL,
  fecha_consulta  DATE      NOT NULL,   -- partición
  consultado_en   TIMESTAMP NOT NULL,
  datos           JSON      NOT NULL    -- resultado, tipo, nombres y apellidos o razón social y estado, fuente
)
PARTITION BY fecha_consulta
CLUSTER BY huella
OPTIONS (require_partition_filter = TRUE,
         description = 'Caché de verificaciones en registros públicos. Solo agregar.');

-- ----------------------------------------------------------------------------- auditoría
-- Historial de decisiones, solo agregar. Las cuentas de servicio insertan; P2 además lee (motivos de los anexos en
-- cuarentena). La aplicación no ejecuta UPDATE/DELETE (IAM no lo impide: se detecta con la alerta de auditoría y se
-- recupera de la instantánea diaria del dataset de resguardo). detalle nunca lleva datos personales en claro.
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.eventos_auditoria` (
  evento_id     STRING    NOT NULL,
  solicitud_id  STRING    NOT NULL,
  fecha_evento  DATE      NOT NULL,
  etapa         STRING    NOT NULL,
  accion        STRING    NOT NULL,
  actor         STRING    NOT NULL,
  momento       TIMESTAMP NOT NULL,
  detalle       JSON,
  sello         STRING    NOT NULL
)
PARTITION BY fecha_evento
CLUSTER BY solicitud_id, etapa
OPTIONS (require_partition_filter = TRUE,
         description = 'Historial de decisiones con sello. Solo agregar.');

-- Parámetros de negocio ajustables sin despliegue (solo los lee P2). Solo inserción: el valor vigente es la fila más
-- reciente con vigente_desde <= ahora. Ejemplo de cambio:
--   INSERT INTO `${PROYECTO}.${DATASET}.parametros_negocio` (nombre, valor, vigente_desde, usuario, motivo)
--   VALUES ('umbral_confianza', JSON '0.85', CURRENT_TIMESTAMP(), 'usuario@entidad', 'motivo del ajuste');
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.parametros_negocio` (
  nombre         STRING    NOT NULL,
  valor          JSON      NOT NULL,
  vigente_desde  TIMESTAMP NOT NULL,
  usuario        STRING    NOT NULL,
  motivo         STRING    NOT NULL
)
OPTIONS (description = 'Parámetros de negocio: vale la fila más reciente vigente. Solo agregar.');

-- ----------------------------------------------------------------------------- ejemplos de clasificación
-- Radicados históricos de SGDEA ya seudonimizados (sin nombres, documentos, correos, teléfonos ni direcciones) con la
-- clasificación con que quedaron. Los carga `cli cargar-ejemplos`; P2 los lee una vez por corrida y busca en memoria
-- los parecidos a cada solicitud para orientar la clasificación. Solo agregar: la lectura toma la última versión de
-- cada ejemplo. Tabla pequeña (decenas de miles de filas) leída completa: sin partición.
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.ejemplos_clasificacion` (
  ejemplo_id        STRING         NOT NULL,   -- seudónimo estable del radicado (sha256), no el número
  texto             STRING         NOT NULL,   -- descripción seudonimizada
  tipo_gestion      STRING         NOT NULL,   -- valores internos (tipos_gestion.yaml, valores.yaml)
  subtipo           STRING,
  tipo_remitente    STRING,
  fecha_radicacion  DATE,
  vector            ARRAY<FLOAT64>,
  modelo_vector     STRING         NOT NULL,
  cargado_en        TIMESTAMP      NOT NULL
)
OPTIONS (description = 'Ejemplos seudonimizados para la clasificación. Solo agregar.');

-- Palabras sueltas de nombres de personas registradas (sin vínculo con ninguna persona) con que la carga seudonimizó el
-- índice: P2 seudonimiza igual el texto con que busca los parecidos. Las carga `cli cargar-ejemplos`. Solo agregar.
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.ejemplos_lexico` (
  palabra     STRING     NOT NULL,
  cargado_en  TIMESTAMP  NOT NULL
)
OPTIONS (description = 'Léxico de nombres del índice de ejemplos. Solo agregar.');

-- Reclasificaciones de PQRD a Medicina Laboral ya decididas, seudonimizadas, con lo que respondió Medicina Laboral. Las
-- carga `cli cargar-reclasificaciones`; P2 busca las parecidas a cada reclasificación pendiente para proponer aprobarla
-- o rechazarla. Mismo esquema y lectura que `ejemplos_clasificacion`; seudonimiza con `ejemplos_lexico`.
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.ejemplos_reclasificacion` (
  ejemplo_id        STRING         NOT NULL,   -- seudónimo estable de la reclasificación (sha256), no su número
  texto             STRING         NOT NULL,   -- asunto, texto y motivo de la reclasificación, seudonimizados
  tipo_gestion      STRING         NOT NULL,   -- medicina_laboral (aceptada) o no_medicina_laboral (rechazada)
  subtipo           STRING,
  tipo_remitente    STRING,
  fecha_radicacion  DATE,                      -- día de la respuesta de Medicina Laboral
  respuesta         STRING,                    -- motivo del rechazo, seudonimizado
  vector            ARRAY<FLOAT64>,
  modelo_vector     STRING         NOT NULL,
  cargado_en        TIMESTAMP      NOT NULL
)
OPTIONS (description = 'Reclasificaciones de PQRD decididas, seudonimizadas. Solo agregar.');
