# ----------------------------------------------------------------------------- cuentas de servicio

resource "google_service_account" "servicio" {
  project      = var.proyecto
  account_id   = "${local.base}-servicio"
  display_name = "Radicación servicio (${var.ambiente})"
  description  = "Cuenta de ejecución del Cloud Run Service de radicación asistida."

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
  project = var.proyecto
  role    = "roles/bigquery.jobUser"
  member  = google_service_account.servicio.member
}

resource "google_project_iam_member" "vertex" {
  project = var.proyecto
  role    = var.rol_vertex != "" ? var.rol_vertex : google_project_iam_custom_role.rol["invocacion_modelos"].id
  member  = google_service_account.servicio.member
}

resource "google_project_iam_member" "documentai" {
  count = var.ocr_documentai ? 1 : 0

  project = var.proyecto
  role    = "roles/documentai.apiUser"
  member  = google_service_account.servicio.member
}

# Registro de trabajos del servicio en Firestore (compartido entre instancias).
resource "google_project_iam_member" "firestore" {
  count = local.firestore ? 1 : 0

  project = var.proyecto
  role    = "roles/datastore.user"
  member  = google_service_account.servicio.member
}

resource "google_project_iam_member" "consultas_resguardo" {
  count = var.resguardo_auditoria ? 1 : 0

  project = var.proyecto
  role    = "roles/bigquery.jobUser"
  member  = google_service_account.resguardo[0].member
}

# ----------------------------------------------------------------------------- uso de la cuenta del servicio

resource "google_service_account_iam_member" "despliegue" {
  for_each = toset(var.cuentas_despliegue)

  service_account_id = google_service_account.servicio.name
  role               = "roles/iam.serviceAccountUser"
  member             = each.value
}
