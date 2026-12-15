data "google_storage_project_service_account" "gcs" {
  count = var.llave_kms_documentos != "" ? 1 : 0

  project = var.proyecto
}

resource "google_kms_crypto_key_iam_member" "gcs" {
  count = var.llave_kms_documentos != "" ? 1 : 0

  crypto_key_id = var.llave_kms_documentos
  role          = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
  member        = "serviceAccount:${data.google_storage_project_service_account.gcs[0].email_address}"
}

resource "google_storage_bucket" "documentos" {
  project                     = var.proyecto
  name                        = var.bucket_documentos
  location                    = local.ubicacion_bucket
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  versioning {
    enabled = true
  }

  dynamic "retention_policy" {
    for_each = var.dias_retencion_documentos > 0 ? [var.dias_retencion_documentos] : []
    content {
      retention_period = retention_policy.value * 86400
      is_locked        = var.bloquear_retencion_documentos
    }
  }

  dynamic "lifecycle_rule" {
    for_each = var.dias_versiones_anteriores > 0 ? [var.dias_versiones_anteriores] : []
    content {
      condition {
        days_since_noncurrent_time = lifecycle_rule.value
        with_state                 = "ARCHIVED"
      }
      action {
        type = "Delete"
      }
    }
  }

  dynamic "encryption" {
    for_each = var.llave_kms_documentos != "" ? [var.llave_kms_documentos] : []
    content {
      default_kms_key_name = encryption.value
    }
  }

  lifecycle {
    prevent_destroy = true
  }

  depends_on = [google_project_service.apis, google_kms_crypto_key_iam_member.gcs]
}

# P1 crea y lee objetos (sin borrar ni sobrescribir: la escritura usa if_generation_match=0). P2 solo lee.
resource "google_storage_bucket_iam_member" "p1_creacion" {
  bucket = google_storage_bucket.documentos.name
  role   = "roles/storage.objectCreator"
  member = google_service_account.job["p1"].member
}

resource "google_storage_bucket_iam_member" "lectura" {
  for_each = local.cuentas_job

  bucket = google_storage_bucket.documentos.name
  role   = "roles/storage.objectViewer"
  member = google_service_account.job[each.key].member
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
