locals {
  variables_comunes = {
    RAD_AMBIENTE          = var.ambiente
    RAD_PROYECTO_GCP      = var.proyecto
    RAD_REGION_GCP        = local.region_vertex
    RAD_DATASET_BIGQUERY  = var.dataset
    RAD_BUCKET_DOCUMENTOS = var.bucket_documentos
    RAD_TIMEOUT_CORRIDA_S = tostring(var.tiempo_maximo_s)
  }

  jobs = {
    # P1: un lector de OCR por vCPU, un proceso aislado más que lectores (1536 MB cada uno) y la mitad de los lectores
    # en correos a la vez: 1 GiB base + 8 × 512 MB + 9 × 1536 MB ≈ 18,5 GiB de 32 GiB.
    p1 = {
      cpu       = "8"
      memoria   = "32Gi"
      red       = var.red_p1
      variables = merge(var.variables_p1, local.variables_comunes, { RAD_JOB = "p1", RAD_HILOS_OCR = "8", RAD_PROCESOS_LECTURA = "9", RAD_CONCURRENCIA_RECEPCION = "4" })
    }
    p2 = {
      cpu       = "2"
      memoria   = "2Gi"
      red       = var.red_p2
      variables = merge(var.variables_p2, local.variables_comunes, { RAD_JOB = "p2", RAD_PROVEEDOR_IA = "gemini", RAD_SGDEA_GRANT = var.sgdea_grant, RAD_VERIFICACION_EXTERNA = var.verificacion_externa ? "true" : "false" })
    }
  }

  secretos_por_job = {
    for job in local.cuentas_job : job => {
      for variable, s in local.secretos : variable => s.id if contains(s.jobs, job)
    }
  }
}

resource "google_cloud_run_v2_job" "job" {
  for_each = var.crear_jobs ? local.jobs : {}

  project             = var.proyecto
  name                = local.nombres_jobs[each.key]
  location            = var.region
  launch_stage        = "GA"
  deletion_protection = var.proteccion_borrado_jobs

  template {
    task_count  = 1
    parallelism = 1

    template {
      service_account       = google_service_account.job[each.key].email
      timeout               = "${var.tiempo_maximo_s}s"
      max_retries           = 0
      execution_environment = "EXECUTION_ENVIRONMENT_GEN2"

      containers {
        image = var.imagen

        resources {
          limits = {
            cpu    = each.value.cpu
            memory = each.value.memoria
          }
        }

        dynamic "env" {
          for_each = each.value.variables
          content {
            name  = env.key
            value = env.value
          }
        }

        dynamic "env" {
          for_each = local.secretos_por_job[each.key]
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
      }

      dynamic "vpc_access" {
        for_each = each.value.red.modo == "ninguna" ? [] : [each.value.red]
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
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].template[0].containers[0].image,
    ]

    precondition {
      condition     = var.imagen != ""
      error_message = "imagen es obligatoria con crear_jobs = true."
    }

    precondition {
      condition = (
        each.value.red.modo == "ninguna" ||
        (each.value.red.modo == "conector" && each.value.red.conector != "") ||
        (each.value.red.modo == "directa" && each.value.red.subred != "")
      )
      error_message = "red: el modo conector requiere conector y el modo directa requiere subred."
    }
  }

  depends_on = [
    google_project_service.apis,
    google_secret_manager_secret_iam_member.acceso,
  ]
}
