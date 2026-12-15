# ----------------------------------------------------------------------------- cuentas de servicio

resource "google_service_account" "job" {
  for_each = local.cuentas_job

  project      = var.proyecto
  account_id   = "${local.base}-${each.key}"
  display_name = "Radicación ${upper(each.key)} (${var.ambiente})"
  description  = "Cuenta de ejecución del Cloud Run Job ${upper(each.key)}."

  depends_on = [google_project_service.apis]
}

resource "google_service_account" "disparador" {
  project      = var.proyecto
  account_id   = "${local.base}-disparador"
  display_name = "Radicación disparador (${var.ambiente})"
  description  = "Cuenta de Cloud Scheduler: ejecuta los jobs P1 y P2."

  depends_on = [google_project_service.apis]
}

resource "google_service_account" "resguardo" {
  count = var.resguardo_auditoria ? 1 : 0

  project      = var.proyecto
  account_id   = "${local.base}-resguardo"
  display_name = "Radicación resguardo de auditoría (${var.ambiente})"
  description  = "Cuenta de la consulta programada que crea las instantáneas de eventos_auditoria."

  depends_on = [google_project_service.apis]
}

# ----------------------------------------------------------------------------- roles personalizados

locals {
  roles_personalizados = merge(
    {
      lectura_tabla = {
        titulo   = "Lectura de tabla"
        permisos = ["bigquery.tables.get", "bigquery.tables.getData"]
      }
      escritura_tabla = {
        titulo   = "Lectura y escritura de datos de tabla"
        permisos = ["bigquery.tables.get", "bigquery.tables.getData", "bigquery.tables.updateData"]
      }
      escritura_sin_lectura_tabla = {
        titulo   = "Escritura de datos de tabla sin lectura"
        permisos = ["bigquery.tables.get", "bigquery.tables.updateData"]
      }
      invocacion_modelos = {
        titulo   = "Invocación de modelos de Vertex AI"
        permisos = ["aiplatform.endpoints.predict"]
      }
    },
    var.resguardo_auditoria ? {
      instantanea_origen = {
        titulo   = "Origen de instantáneas de tabla"
        permisos = ["bigquery.tables.get", "bigquery.tables.getData", "bigquery.tables.createSnapshot"]
      }
      metadatos_dataset = {
        titulo   = "Metadatos de dataset"
        permisos = ["bigquery.datasets.get"]
      }
      instantanea_destino = {
        titulo = "Destino de instantáneas de tabla"
        permisos = concat(
          ["bigquery.datasets.get", "bigquery.tables.create", "bigquery.tables.get", "bigquery.tables.updateData"],
          var.dias_vigencia_instantaneas > 0 ? ["bigquery.tables.deleteSnapshot"] : [],
        )
      }
    } : {},
  )

  rol_tabla = {
    lectura               = "lectura_tabla"
    escritura             = "escritura_tabla"
    escritura_sin_lectura = "escritura_sin_lectura_tabla"
  }
}

resource "google_project_iam_custom_role" "rol" {
  for_each = local.roles_personalizados

  project     = var.proyecto
  role_id     = "${local.base_rol}_${each.key}"
  title       = "Radicación ${var.ambiente}: ${each.value.titulo}"
  permissions = each.value.permisos
  stage       = "GA"

  depends_on = [google_project_service.apis]
}

# ----------------------------------------------------------------------------- permisos de proyecto

resource "google_project_iam_member" "consultas_bigquery" {
  for_each = local.cuentas_job

  project = var.proyecto
  role    = "roles/bigquery.jobUser"
  member  = google_service_account.job[each.key].member
}

resource "google_project_iam_member" "vertex" {
  for_each = local.cuentas_job

  project = var.proyecto
  role    = var.rol_vertex != "" ? var.rol_vertex : google_project_iam_custom_role.rol["invocacion_modelos"].id
  member  = google_service_account.job[each.key].member
}

resource "google_project_iam_member" "documentai" {
  count = var.ocr_documentai ? 1 : 0

  project = var.proyecto
  role    = "roles/documentai.apiUser"
  member  = google_service_account.job["p1"].member
}

resource "google_project_iam_member" "consultas_resguardo" {
  count = var.resguardo_auditoria ? 1 : 0

  project = var.proyecto
  role    = "roles/bigquery.jobUser"
  member  = google_service_account.resguardo[0].member
}

# ----------------------------------------------------------------------------- uso de las cuentas de los jobs

locals {
  despliegue = merge([
    for job in local.cuentas_job : {
      for miembro in var.cuentas_despliegue : "${job}.${miembro}" => { job = job, miembro = miembro }
    }
  ]...)
}

resource "google_service_account_iam_member" "despliegue" {
  for_each = local.despliegue

  service_account_id = google_service_account.job[each.value.job].name
  role               = "roles/iam.serviceAccountUser"
  member             = each.value.miembro
}
