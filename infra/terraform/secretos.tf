# Solo el recurso y el acceso: las versiones (valores) se cargan fuera de Terraform.
resource "google_secret_manager_secret" "secreto" {
  for_each = local.secretos

  project   = var.proyecto
  secret_id = each.value.id

  replication {
    user_managed {
      replicas {
        location = local.region_secretos
      }
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "acceso" {
  for_each = local.acceso_secretos

  project   = var.proyecto
  secret_id = google_secret_manager_secret.secreto[each.value.variable].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.job[each.value.job].member
}

# Autoritativo para secretmanager.googleapis.com en el proyecto, igual que google_project_iam_audit_config.storage.
resource "google_project_iam_audit_config" "secretos" {
  count = var.auditoria_secretos != null ? 1 : 0

  project = var.proyecto
  service = "secretmanager.googleapis.com"

  dynamic "audit_log_config" {
    for_each = var.auditoria_secretos
    content {
      log_type         = audit_log_config.key
      exempted_members = audit_log_config.value
    }
  }

  lifecycle {
    prevent_destroy = true
  }
}
