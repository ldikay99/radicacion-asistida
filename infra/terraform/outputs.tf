output "cuentas_servicio" {
  description = "Correo de cada cuenta de servicio."
  value = merge(
    { for job, cuenta in google_service_account.job : job => cuenta.email },
    { disparador = google_service_account.disparador.email },
    var.resguardo_auditoria ? { resguardo = google_service_account.resguardo[0].email } : {},
  )
}

output "dataset" {
  description = "Dataset de la base de conocimiento (RAD_DATASET_BIGQUERY)."
  value       = google_bigquery_dataset.conocimiento.dataset_id
}

output "dataset_resguardo" {
  description = "Dataset de las instantáneas de auditoría."
  value       = var.resguardo_auditoria ? google_bigquery_dataset.resguardo[0].dataset_id : null
}

output "bucket_documentos" {
  description = "Bucket de los documentos originales (RAD_BUCKET_DOCUMENTOS)."
  value       = google_storage_bucket.documentos.name
}

output "secretos" {
  description = "Id del secreto de Secret Manager por variable de entorno."
  value       = { for variable, s in local.secretos : variable => google_secret_manager_secret.secreto[variable].secret_id }
}

output "jobs" {
  description = "Nombre de cada Cloud Run Job."
  value       = local.nombres_jobs
}

output "disparadores" {
  description = "Nombre de cada disparador de Cloud Scheduler."
  value       = { for job, d in google_cloud_scheduler_job.disparador : job => d.name }
}
