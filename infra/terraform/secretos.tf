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
