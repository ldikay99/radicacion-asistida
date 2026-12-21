data "google_storage_project_service_account" "gcs" {
  count = var.llave_kms_servicio != "" ? 1 : 0

  project = var.proyecto
}

resource "google_kms_crypto_key_iam_member" "gcs" {
  count = var.llave_kms_servicio != "" ? 1 : 0

  crypto_key_id = var.llave_kms_servicio
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:${data.google_storage_project_service_account.gcs[0].email_address}"
}

# Los anexos originales no se guardan en ningún bucket: el gestor documental es su único repositorio. El bucket de
# registros ya existe (lo administra la plataforma); aquí solo se envían a él los registros del servicio.
resource "google_logging_project_sink" "registros" {
  project                = var.proyecto
  name                   = "${local.base}-registros"
  destination            = "storage.googleapis.com/${var.bucket_registros}"
  filter                 = "resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"${local.nombre_servicio}\""
  unique_writer_identity = true

  depends_on = [google_project_service.apis]
}

resource "google_storage_bucket_iam_member" "registros" {
  bucket = var.bucket_registros
  role   = "roles/storage.objectCreator"
  member = google_logging_project_sink.registros.writer_identity
}

# Autoritativo para storage.googleapis.com en el proyecto: reemplaza la configuración existente de ese servicio con
# la de var.auditoria_storage. prevent_destroy evita que destroy o auditoria_storage = null la borren.
resource "google_project_iam_audit_config" "storage" {
  count = var.auditoria_storage != null ? 1 : 0

  project = var.proyecto
  service = "storage.googleapis.com"

  dynamic "audit_log_config" {
    for_each = var.auditoria_storage
    content {
      log_type         = audit_log_config.key
      exempted_members = audit_log_config.value
    }
  }

  lifecycle {
    prevent_destroy = true
  }
}
