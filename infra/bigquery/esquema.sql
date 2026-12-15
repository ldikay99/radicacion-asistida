-- =============================================================================
-- Base de conocimiento en BigQuery (producción)
-- Reemplazar ${PROYECTO}, ${DATASET} y ${REGION} antes de ejecutar (p. ej. con envsubst) y ejecutar con
-- `bq query --location=${REGION}`. Procedimiento completo en docs/modelo_datos.md (Migraciones).
-- Adaptador: radicacion/base_conocimiento/bigquery.py
--
-- Reglas de costo (facturación por bytes leídos, mínimo de 10 MB por tabla referenciada en cada consulta):
--   * Las tablas se particionan por fecha_recepcion (DATE de la solicitud) y se agrupan (CLUSTER)
--     por solicitud_id (casos, por estado). La lectura del contenido de una solicitud filtra por
--     fecha_recepcion = @fecha_recepcion AND solicitud_id = @solicitud_id en una sola consulta que trae
--     fragmentos, datos extraídos y la marca de lectura; la búsqueda se resuelve en memoria sobre esos fragmentos.
--   * require_partition_filter = TRUE impide por diseño consultas que recorran toda la tabla.
--   * Toda consulta de los jobs lleva maximum_bytes_billed (RAD_BIGQUERY_MAX_BYTES) y las etiquetas
--     job (p1 | p2), fase y consulta, para atribuir el costo en INFORMATION_SCHEMA.JOBS.
--   * Contenido (fragmentos, datos, lecturas) se escribe solo agregando (insert_rows_json);
--     la lectura toma la última versión con QUALIFY ROW_NUMBER(). Solicitudes, cola de análisis y casos usan
--     MERGE parametrizado (DML sobre una partición).
--   * Las consultas de cola (solicitudes por analizar y por releer, casos por estado, casos por conciliar,
--     radicados asociados) solo leen columnas materializadas de estado dentro de la ventana de
--     particiones; el caso completo (datos) se lee después, acotado a las particiones y solicitudes listadas.
--   * Si el volumen de escritura crece, cambiar insert_rows_json (streaming, se cobra) por la
--     Storage Write API o por cargas por lotes (gratuitas).
--   * El vencimiento de particiones no se fija aquí: lo define la entidad y se aplica con
--     infra/bigquery/retencion.sql (NULL = sin vencimiento).
--
-- Datos personales: aplicar policy tags (column-level security) a estas columnas y dar acceso solo a las
-- cuentas de servicio de los jobs y a los roles que la entidad autorice:
--   * dato_personal_sensible (contenido de la solicitud, incluye salud):
--       solicitudes.datos; fragmentos.texto, fragmentos.texto_compacto, fragmentos.palabras,
--       fragmentos.embedding; datos_extraidos.valor, datos_extraidos.cita; casos.datos
--   * dato_personal (nombres de documentos que pueden nombrar personas, usuarios de funcionarios, nombres de un
--     registro público): fragmentos.documento_nombre, datos_extraidos.documento_nombre, eventos_auditoria.actor,
--       parametros_negocio.usuario, verificaciones_externas.datos
--   * seudonimo (huellas sin el valor en claro): casos.huella_documento (HMAC-SHA256 con llave),
--       referencias_recepcion.huella (sha256 del id del mensaje, del contenido o del hilo),
--       verificaciones_externas.huella (HMAC-SHA256 con llave)
-- Escrituras por job: P1 escribe solicitudes, fragmentos, datos_extraidos, lecturas_completas,
-- referencias_recepcion y cola_analisis; P2 escribe casos y verificaciones_externas, y lee ejemplos_clasificacion,
-- que escribe la carga (`cli cargar-ejemplos`). Los dos escriben su fila de candados_corrida e insertan
-- en eventos_auditoria. La IA nunca consulta BigQuery: solo recibe los fragmentos de su solicitud.
-- =============================================================================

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
  embedding         ARRAY<FLOAT64>,      -- vector del fragmento
  modelo_embedding  STRING,              -- modelo y versión que produjo el vector
  insertado_en      TIMESTAMP NOT NULL   -- la lectura toma la última versión por fragmento_id
)
PARTITION BY fecha_recepcion
CLUSTER BY solicitud_id, documento_id
OPTIONS (require_partition_filter = TRUE,
         description = 'Fragmentos con su origen y vector. Solo agregar.');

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
  estado                STRING    NOT NULL,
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
OPTIONS (require_partition_filter = TRUE);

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
OPTIONS (require_partition_filter = TRUE);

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
);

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
  embedding         ARRAY<FLOAT64>,
  modelo_embedding  STRING         NOT NULL,
  cargado_en        TIMESTAMP      NOT NULL
)
OPTIONS (description = 'Ejemplos seudonimizados para la clasificación. Solo agregar.');

-- ----------------------------------------------------------------------------- migraciones aplicadas
-- Una fila por migración de infra/bigquery/migraciones/. Un ambiente creado con este esquema ya las incluye.
CREATE TABLE IF NOT EXISTS `${PROYECTO}.${DATASET}.migraciones_aplicadas` (
  id           STRING    NOT NULL,   -- número de la migración (001, 002, ...)
  aplicada_en  TIMESTAMP NOT NULL,
  checksum     STRING    NOT NULL    -- sha256 del archivo aplicado; 'esquema' si vino incluida en este esquema
);

MERGE `${PROYECTO}.${DATASET}.migraciones_aplicadas` AS T
USING (SELECT id FROM UNNEST(['001', '002', '003', '004', '005']) AS id) AS S
ON T.id = S.id
WHEN NOT MATCHED THEN
  INSERT (id, aplicada_en, checksum) VALUES (S.id, CURRENT_TIMESTAMP(), 'esquema');
