output "cuentas_servicio" {
  description = "Correo de cada cuenta de servicio."
  value = merge(
    { servicio = google_service_account.servicio.email },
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

output "sumidero_registros" {
  description = "Sumidero de Cloud Logging hacia el bucket de registros y la identidad con la que escribe."
  value       = { nombre = google_logging_project_sink.registros.name, identidad = google_logging_project_sink.registros.writer_identity }
}

output "secretos" {
  description = "Id del secreto de Secret Manager por variable de entorno."
  value       = { for variable, s in local.secretos : variable => google_secret_manager_secret.secreto[variable].secret_id }
}

output "servicio" {
  description = "Nombre y dirección interna del Cloud Run Service."
  value = {
    nombre    = google_cloud_run_v2_service.servicio.name
    direccion = google_cloud_run_v2_service.servicio.uri
  }
}

output "registro_servicio" {
  description = "Base de Firestore y bucket del registro de trabajos de la API."
  value = local.firestore ? {
    base_firestore = local.base_firestore
    bucket         = google_storage_bucket.servicio[0].name
  } : null
}
