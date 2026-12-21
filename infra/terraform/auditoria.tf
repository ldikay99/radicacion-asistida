# ----------------------------------------------------------------------------- resguardo: instantánea diaria

resource "google_bigquery_dataset" "resguardo" {
  count = var.resguardo_auditoria ? 1 : 0

  project                     = var.proyecto
  dataset_id                  = local.dataset_resg
  location                    = var.region
  description                 = "Instantáneas de solo lectura de eventos_auditoria"
  max_time_travel_hours       = tostring(var.horas_time_travel)
  default_table_expiration_ms = var.dias_vigencia_instantaneas > 0 ? var.dias_vigencia_instantaneas * 86400000 : null
  delete_contents_on_destroy  = false

  dynamic "default_encryption_configuration" {
    for_each = var.llave_kms_bigquery != "" ? [var.llave_kms_bigquery] : []
    content {
      kms_key_name = default_encryption_configuration.value
    }
  }

  lifecycle {
    prevent_destroy = true
  }

  depends_on = [google_project_service.apis, google_kms_crypto_key_iam_member.bigquery]
}

resource "google_bigquery_table_iam_member" "resguardo_origen" {
  count = var.resguardo_auditoria ? 1 : 0

  project    = var.proyecto
  dataset_id = google_bigquery_dataset.conocimiento.dataset_id
  table_id   = "eventos_auditoria"
  role       = google_project_iam_custom_role.rol["instantanea_origen"].id
  member     = google_service_account.resguardo[0].member

  depends_on = [google_bigquery_job.esquema]
}

resource "google_bigquery_dataset_iam_member" "resguardo_metadatos_origen" {
  count = var.resguardo_auditoria ? 1 : 0

  project    = var.proyecto
  dataset_id = google_bigquery_dataset.conocimiento.dataset_id
  role       = google_project_iam_custom_role.rol["metadatos_dataset"].id
  member     = google_service_account.resguardo[0].member
}

resource "google_bigquery_dataset_iam_member" "resguardo_destino" {
  count = var.resguardo_auditoria ? 1 : 0

  project    = var.proyecto
  dataset_id = google_bigquery_dataset.resguardo[0].dataset_id
  role       = google_project_iam_custom_role.rol["instantanea_destino"].id
  member     = google_service_account.resguardo[0].member
}

locals {
  consulta_instantanea = <<-SQL
    EXECUTE IMMEDIATE FORMAT(
      'CREATE SNAPSHOT TABLE IF NOT EXISTS `${var.proyecto}.${local.dataset_resg}.eventos_auditoria_%s` CLONE `${var.proyecto}.${var.dataset}.eventos_auditoria`',
      FORMAT_TIMESTAMP('%Y%m%d', @run_time)
    );
  SQL
}

resource "google_bigquery_data_transfer_config" "instantanea_auditoria" {
  count = var.resguardo_auditoria ? 1 : 0

  project              = var.proyecto
  display_name         = "${local.base}-instantanea-auditoria"
  location             = var.region
  data_source_id       = "scheduled_query"
  schedule             = var.programacion_instantaneas
  service_account_name = google_service_account.resguardo[0].email

  params = {
    query = local.consulta_instantanea
  }

  depends_on = [
    google_bigquery_table_iam_member.resguardo_origen,
    google_bigquery_dataset_iam_member.resguardo_metadatos_origen,
    google_bigquery_dataset_iam_member.resguardo_destino,
    google_project_iam_member.consultas_resguardo,
  ]
}

# ----------------------------------------------------------------------------- detección: cambios que no son inserción

# La aplicación solo escribe eventos_auditoria por streaming (tabledata.insertAll, que no genera registro de
# auditoría). Generan la alerta:
# - acceso a datos: cambio de datos hecho por un trabajo (DML, consulta con tabla de destino, carga o copia) o que
#   borre o trunque filas;
# - actividad de administración y eventos del sistema: creación o reemplazo (CREATE OR REPLACE), cambio de esquema,
#   vencimiento u opciones y borrado (incluido el vencimiento) de la tabla; cambio de opciones o permisos y borrado
#   del dataset y del de resguardo; borrado de una instantánea que no sea por vencimiento.
locals {
  registro_auditoria = "projects/${var.proyecto}/logs/cloudaudit.googleapis.com%2F"
  tabla_auditoria    = "projects/${var.proyecto}/datasets/${var.dataset}/tables/eventos_auditoria"
  datasets_auditoria = concat(
    ["projects/${var.proyecto}/datasets/${var.dataset}"],
    var.resguardo_auditoria ? ["projects/${var.proyecto}/datasets/${local.dataset_resg}"] : [],
  )

  condiciones_auditoria = concat(
    [
      "(logName=\"${local.registro_auditoria}data_access\" AND protoPayload.resourceName:\"${local.tabla_auditoria}\" AND protoPayload.metadata.tableDataChange:* AND (protoPayload.metadata.tableDataChange.reason=(\"JOB\" OR \"QUERY\") OR protoPayload.metadata.tableDataChange.truncated=true OR (protoPayload.metadata.tableDataChange.deletedRowsCount:* AND NOT protoPayload.metadata.tableDataChange.deletedRowsCount=\"0\")))",
      "(logName=(\"${local.registro_auditoria}activity\" OR \"${local.registro_auditoria}system_event\") AND protoPayload.resourceName:\"${local.tabla_auditoria}\" AND (protoPayload.metadata.tableCreation:* OR protoPayload.metadata.tableChange:* OR protoPayload.metadata.tableDeletion:*))",
      "(logName=\"${local.registro_auditoria}activity\" AND protoPayload.resourceName=(${join(" OR ", [for d in local.datasets_auditoria : "\"${d}\""])}) AND (protoPayload.metadata.datasetChange:* OR protoPayload.metadata.datasetDeletion:*))",
    ],
    var.resguardo_auditoria ? [
      "(logName=\"${local.registro_auditoria}activity\" AND protoPayload.resourceName:\"projects/${var.proyecto}/datasets/${local.dataset_resg}/tables/\" AND protoPayload.metadata.tableDeletion:* AND NOT protoPayload.metadata.tableDeletion.reason=\"EXPIRED\")",
    ] : [],
  )

  filtro_auditoria = join(" AND ", [
    "protoPayload.metadata.\"@type\"=\"type.googleapis.com/google.cloud.audit.BigQueryAuditMetadata\"",
    "(${join(" OR ", local.condiciones_auditoria)})",
  ])
}

resource "google_logging_metric" "auditoria_modificada" {
  count = var.alerta_auditoria ? 1 : 0

  project     = var.proyecto
  name        = "${local.base_rol}_auditoria_modificada"
  description = "Cambios en eventos_auditoria distintos de la inserción por streaming, cambios o borrado de la tabla, de su dataset o del resguardo."
  filter      = local.filtro_auditoria

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
    unit        = "1"
  }

  depends_on = [google_project_service.apis]
}

resource "google_monitoring_alert_policy" "auditoria_modificada" {
  count = var.alerta_auditoria ? 1 : 0

  project               = var.proyecto
  display_name          = "${local.base} RAD-AUDITORIA-MODIFICADA"
  combiner              = "OR"
  notification_channels = var.canales_notificacion
  severity              = "CRITICAL"

  conditions {
    display_name = "Cambio en eventos_auditoria, su dataset o el resguardo que no es inserción"

    condition_threshold {
      filter          = "metric.type=\"logging.googleapis.com/user/${google_logging_metric.auditoria_modificada[0].name}\" AND resource.type=\"bigquery_dataset\""
      comparison      = "COMPARISON_GT"
      threshold_value = 0
      duration        = "0s"

      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_SUM"
      }

      trigger {
        count = 1
      }
    }
  }

  documentation {
    mime_type = "text/markdown"
    content   = "Se modificaron, borraron o reemplazaron filas de `eventos_auditoria` por una vía distinta de la inserción del servicio, o cambió o se borró la tabla, su dataset, el dataset de resguardo o una instantánea. Revisar en el registro de auditoría quién hizo el cambio (`protoPayload.authenticationInfo.principalEmail`), el evento (`tableDataChange`, `tableCreation`, `tableChange`, `tableDeletion`, `datasetChange` o `datasetDeletion` en `protoPayload.metadata`) y su trabajo (`jobName`); comparar con la última instantánea del dataset de resguardo y verificar los sellos con `cli auditoria`."
  }
}
