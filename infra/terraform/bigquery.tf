data "google_bigquery_default_service_account" "bq" {
  count = var.llave_kms_bigquery != "" ? 1 : 0

  project = var.proyecto
}

resource "google_kms_crypto_key_iam_member" "bigquery" {
  count = var.llave_kms_bigquery != "" ? 1 : 0

  crypto_key_id = var.llave_kms_bigquery
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = data.google_bigquery_default_service_account.bq[0].member
}

resource "google_bigquery_dataset" "conocimiento" {
  project                    = var.proyecto
  dataset_id                 = var.dataset
  location                   = var.region
  description                = "Base de conocimiento de recepción y radicación"
  max_time_travel_hours      = tostring(var.horas_time_travel)
  delete_contents_on_destroy = false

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

# Tablas y filas iniciales: infra/bigquery/esquema.sql, una sola vez al crear el ambiente.
# Los cambios posteriores de estructura se aplican con infra/bigquery/migraciones/.
locals {
  esquema_sql = templatefile(local.ruta_esquema, {
    PROYECTO = var.proyecto
    DATASET  = var.dataset
    REGION   = var.region
  })
}

resource "google_bigquery_job" "esquema" {
  count = var.aplicar_esquema ? 1 : 0

  project  = var.proyecto
  job_id   = "${local.base_rol}_${var.dataset}_esquema_${substr(sha256(local.esquema_sql), 0, 12)}"
  location = var.region

  query {
    query              = local.esquema_sql
    use_legacy_sql     = false
    create_disposition = ""
    write_disposition  = ""
  }

  lifecycle {
    ignore_changes = all
  }

  depends_on = [google_bigquery_dataset.conocimiento]
}

# ----------------------------------------------------------------------------- permisos por tabla

resource "google_bigquery_table_iam_member" "jobs" {
  for_each = local.permisos_tablas_planos

  project    = var.proyecto
  dataset_id = google_bigquery_dataset.conocimiento.dataset_id
  table_id   = each.value.tabla
  role       = google_project_iam_custom_role.rol[local.rol_tabla[each.value.rol]].id
  member     = google_service_account.job[each.value.job].member

  depends_on = [google_bigquery_job.esquema]
}

resource "google_bigquery_table_iam_member" "editores_parametros" {
  for_each = toset(var.editores_parametros)

  project    = var.proyecto
  dataset_id = google_bigquery_dataset.conocimiento.dataset_id
  table_id   = "parametros_negocio"
  role       = google_project_iam_custom_role.rol["escritura_tabla"].id
  member     = each.value

  depends_on = [google_bigquery_job.esquema]
}
