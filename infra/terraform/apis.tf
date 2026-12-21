locals {
  apis = toset(concat(
    [
      "aiplatform.googleapis.com",
      "bigquery.googleapis.com",
      "bigquerydatatransfer.googleapis.com",
      "iam.googleapis.com",
      "logging.googleapis.com",
      "monitoring.googleapis.com",
      "run.googleapis.com",
      "secretmanager.googleapis.com",
      "storage.googleapis.com",
    ],
    var.ocr_documentai ? ["documentai.googleapis.com"] : [],
    var.registro_trabajos == "firestore" ? ["firestore.googleapis.com"] : [],
    var.llave_kms_documentos != "" || var.llave_kms_bigquery != "" ? ["cloudkms.googleapis.com"] : [],
  ))
}

resource "google_project_service" "apis" {
  for_each = var.habilitar_apis ? local.apis : toset([])

  project            = var.proyecto
  service            = each.value
  disable_on_destroy = false
}
