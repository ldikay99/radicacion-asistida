resource "google_cloud_run_v2_job_iam_member" "disparador" {
  for_each = var.crear_disparadores ? local.nombres_jobs : {}

  project  = var.proyecto
  location = var.region
  name     = each.value
  role     = "roles/run.invoker"
  member   = google_service_account.disparador.member

  depends_on = [google_cloud_run_v2_job.job]
}

resource "google_cloud_scheduler_job" "disparador" {
  for_each = var.crear_disparadores ? local.nombres_jobs : {}

  project          = var.proyecto
  region           = var.region
  name             = "${each.value}-disparador"
  description      = "Ejecuta el Cloud Run Job ${each.value}."
  schedule         = local.programacion[each.key]
  time_zone        = var.zona_horaria
  paused           = var.disparadores_pausados
  attempt_deadline = "180s"

  retry_config {
    retry_count = 0
  }

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/projects/${var.proyecto}/locations/${var.region}/jobs/${each.value}:run"

    oauth_token {
      service_account_email = google_service_account.disparador.email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }

  depends_on = [google_cloud_run_v2_job_iam_member.disparador]
}
