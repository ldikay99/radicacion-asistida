locals {
  # 4 vCPU y 16 GiB. Lectura compartida por todo el proceso: 1 GiB base + 4 lectores × 512 MB + 5 procesos aislados
  # × 1.536 MB = 10,5 GiB. En memoria, a lo sumo 2 correos del buzón y 2 trabajos de la API a la vez, con el tope de
  # RAD_TAMANO_MAXIMO_TOTAL_MB (1 GiB) cada uno: 4 GiB. Queda 1,5 GiB para el análisis y el resto del proceso.
  variables_servicio = merge(var.variables_servicio, {
    RAD_JOB                        = "servicio"
    RAD_FLUJO                      = "true"
    RAD_AMBIENTE                   = var.ambiente
    RAD_PROYECTO_GCP               = var.proyecto
    RAD_REGION_GCP                 = local.region_vertex
    RAD_DATASET_BIGQUERY           = var.dataset
    RAD_BUCKET_DOCUMENTOS          = var.bucket_documentos
    RAD_PROVEEDOR_IA               = "gemini"
    RAD_SGDEA_GRANT                = var.sgdea_grant
    RAD_VERIFICACION_EXTERNA       = var.verificacion_externa ? "true" : "false"
    RAD_HILOS_OCR                  = "4"
    RAD_PROCESOS_LECTURA           = "5"
    RAD_CONCURRENCIA_RECEPCION     = "2"
    RAD_SERVICIO_TRABAJOS_A_LA_VEZ = "2"
    RAD_SERVICIO_REGISTRO          = var.registro_trabajos
    RAD_CANDADO_CORRIDA_S          = "600"
    }, local.firestore ? {
    RAD_SERVICIO_BASE_FIRESTORE = local.base_firestore
    RAD_SERVICIO_BUCKET         = local.bucket_servicio
    } : {
    # Con sqlite el registro vive en el disco en memoria de la instancia: se conserva un día.
    RAD_SERVICIO_RETENCION_DIAS = "1"
  })
  firestore = var.registro_trabajos == "firestore"
}

resource "google_firestore_database" "servicio" {
  count = local.firestore && var.crear_firestore ? 1 : 0

  project                 = var.proyecto
  name                    = local.base_firestore
  location_id             = var.region
  type                    = "FIRESTORE_NATIVE"
  delete_protection_state = "DELETE_PROTECTION_ENABLED"
  deletion_policy         = "ABANDON"

  depends_on = [google_project_service.apis]
}

# Trabajos de la API y su avance; se purgan solos a los RAD_SERVICIO_RETENCION_DIAS.
resource "google_storage_bucket" "servicio" {
  count = local.firestore ? 1 : 0

  project                     = var.proyecto
  name                        = local.bucket_servicio
  location                    = local.ubicacion_bucket
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  dynamic "encryption" {
    for_each = var.llave_kms_documentos != "" ? [var.llave_kms_documentos] : []
    content {
      default_kms_key_name = encryption.value
    }
  }

  depends_on = [google_project_service.apis, google_kms_crypto_key_iam_member.gcs]
}

resource "google_storage_bucket_iam_member" "servicio" {
  count = local.firestore ? 1 : 0

  bucket = google_storage_bucket.servicio[0].name
  role   = "roles/storage.objectUser"
  member = google_service_account.servicio.member
}

resource "google_cloud_run_v2_service" "servicio" {
  project             = var.proyecto
  name                = local.nombre_servicio
  location            = var.region
  launch_stage        = "GA"
  ingress             = var.ingreso
  deletion_protection = var.proteccion_borrado_servicio

  template {
    service_account                  = google_service_account.servicio.email
    timeout                          = "3600s"
    execution_environment            = "EXECUTION_ENVIRONMENT_GEN2"
    max_instance_request_concurrency = 80

    scaling {
      min_instance_count = var.instancias_minimas
      max_instance_count = var.instancias_maximas
    }

    containers {
      image = var.imagen

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "4"
          memory = "16Gi"
        }
        # CPU siempre asignada: el flujo del buzón trabaja entre peticiones.
        cpu_idle          = false
        startup_cpu_boost = true
      }

      dynamic "env" {
        for_each = local.variables_servicio
        content {
          name  = env.key
          value = env.value
        }
      }

      dynamic "env" {
        for_each = local.secretos
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.secreto[env.key].secret_id
              version = "latest"
            }
          }
        }
      }

      startup_probe {
        initial_delay_seconds = 10
        period_seconds        = 10
        timeout_seconds       = 30
        failure_threshold     = 30
        http_get {
          path = "/listo"
        }
      }

      liveness_probe {
        period_seconds    = 30
        timeout_seconds   = 10
        failure_threshold = 3
        http_get {
          path = "/salud"
        }
      }
    }

    dynamic "vpc_access" {
      for_each = var.red.modo == "ninguna" ? [] : [var.red]
      content {
        connector = vpc_access.value.modo == "conector" ? vpc_access.value.conector : null
        egress    = vpc_access.value.salida

        dynamic "network_interfaces" {
          for_each = vpc_access.value.modo == "directa" ? [vpc_access.value] : []
          content {
            network    = network_interfaces.value.red
            subnetwork = network_interfaces.value.subred
            tags       = network_interfaces.value.etiquetas
          }
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].containers[0].image,
    ]

    precondition {
      condition     = var.imagen != ""
      error_message = "imagen es obligatoria."
    }

    precondition {
      condition     = local.firestore || var.instancias_maximas == 1
      error_message = "con registro_trabajos = sqlite, instancias_maximas debe ser 1."
    }

    precondition {
      condition = (
        var.red.modo == "ninguna" ||
        (var.red.modo == "conector" && var.red.conector != "") ||
        (var.red.modo == "directa" && var.red.subred != "")
      )
      error_message = "red: el modo conector requiere conector y el modo directa requiere subred."
    }
  }

  depends_on = [
    google_project_service.apis,
    google_secret_manager_secret_iam_member.acceso,
    google_bigquery_table_iam_member.servicio,
  ]
}

# Solo los miembros listados invocan el servicio (token de identidad de Google); nunca allUsers.
resource "google_cloud_run_v2_service_iam_member" "invocador" {
  for_each = toset(var.invocadores)

  project  = var.proyecto
  location = var.region
  name     = google_cloud_run_v2_service.servicio.name
  role     = "roles/run.invoker"
  member   = each.value
}
