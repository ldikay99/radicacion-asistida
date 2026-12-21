# ----------------------------------------------------------------------------- ambiente

variable "proyecto" {
  description = "Proyecto de Google Cloud del ambiente."
  type        = string
}

variable "region" {
  description = "Región del ambiente: servicio, dataset, buckets, Firestore y secretos."
  type        = string
}

variable "ambiente" {
  description = "Ambiente (valor de RAD_AMBIENTE): dev, uat o prd."
  type        = string

  validation {
    condition     = contains(["dev", "uat", "prd"], var.ambiente)
    error_message = "ambiente debe ser dev, uat o prd."
  }
}

variable "prefijo" {
  description = "Prefijo de los nombres de los recursos. Los nombres quedan como <prefijo>-<ambiente>-<recurso>."
  type        = string
  default     = "rad"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,10}$", var.prefijo))
    error_message = "prefijo: de 2 a 11 caracteres, minúsculas, dígitos o guiones, empezando por letra."
  }
}

variable "etiquetas" {
  description = "Etiquetas adicionales para todos los recursos que las admiten."
  type        = map(string)
  default     = {}
}

variable "habilitar_apis" {
  description = "Habilita las APIs de Google Cloud que usa el sistema."
  type        = bool
  default     = true
}

# ----------------------------------------------------------------------------- BigQuery

variable "dataset" {
  description = "Dataset de la base de conocimiento (valor de RAD_DATASET_BIGQUERY)."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9_]+$", var.dataset)) && length(var.dataset) <= 1024
    error_message = "dataset: solo letras, dígitos y guion bajo."
  }
}

variable "horas_time_travel" {
  description = "Ventana de time travel del dataset, en horas (de 48 a 168, múltiplo de 24)."
  type        = number
  default     = 168

  validation {
    condition     = var.horas_time_travel >= 48 && var.horas_time_travel <= 168 && var.horas_time_travel % 24 == 0
    error_message = "horas_time_travel debe estar entre 48 y 168 y ser múltiplo de 24."
  }
}

variable "llave_kms_bigquery" {
  description = "Llave de Cloud KMS (projects/.../cryptoKeys/...) para el cifrado de los datasets. Vacío: cifrado administrado por Google."
  type        = string
  default     = ""
}

variable "aplicar_esquema" {
  description = "Ejecuta infra/bigquery/esquema.sql una sola vez, al crear el ambiente. Con false, el esquema se aplica a mano antes del apply."
  type        = bool
  default     = true
}

variable "ruta_esquema" {
  description = "Ruta de esquema.sql. Vacío: infra/bigquery/esquema.sql de este repositorio."
  type        = string
  default     = ""
}

variable "editores_parametros" {
  description = "Miembros (user:, group:) que agregan filas a parametros_negocio. Necesitan además bigquery.jobs.create en algún proyecto."
  type        = list(string)
  default     = []
}

# ----------------------------------------------------------------------------- auditoría

variable "resguardo_auditoria" {
  description = "Crea el dataset de resguardo y la instantánea diaria de eventos_auditoria."
  type        = bool
  default     = true
}

variable "dataset_resguardo" {
  description = "Dataset de las instantáneas de auditoría. Vacío: <dataset>_resguardo."
  type        = string
  default     = ""
}

variable "programacion_instantaneas" {
  description = "Programación de la instantánea de auditoría (formato de consultas programadas de BigQuery, UTC)."
  type        = string
  default     = "every day 05:17"
}

variable "dias_vigencia_instantaneas" {
  description = "Días que se conserva cada instantánea de auditoría. 0: sin vencimiento."
  type        = number
  default     = 0

  validation {
    condition     = var.dias_vigencia_instantaneas >= 0
    error_message = "dias_vigencia_instantaneas no puede ser negativo."
  }
}

variable "alerta_auditoria" {
  description = "Crea la métrica y la alerta de cambios en eventos_auditoria que no son inserciones por streaming."
  type        = bool
  default     = true
}

variable "canales_notificacion" {
  description = "Canales de notificación de Cloud Monitoring para la alerta de auditoría (ids completos)."
  type        = list(string)
  default     = []
}

# ----------------------------------------------------------------------------- Cloud Storage

variable "bucket_documentos" {
  description = "Nombre del bucket de los documentos originales (valor de RAD_BUCKET_DOCUMENTOS)."
  type        = string
}

variable "ubicacion_bucket" {
  description = "Ubicación del bucket. Vacío: la región del ambiente."
  type        = string
  default     = ""
}

variable "dias_retencion_documentos" {
  description = "Política de retención del bucket, en días. 0: sin política de retención."
  type        = number
  default     = 0

  validation {
    condition     = var.dias_retencion_documentos >= 0
    error_message = "dias_retencion_documentos no puede ser negativo."
  }
}

variable "bloquear_retencion_documentos" {
  description = "Bloquea la política de retención del bucket. Irreversible: el plazo no se puede reducir ni quitar."
  type        = bool
  default     = false
}

variable "dias_versiones_anteriores" {
  description = "Días tras los cuales se borran las versiones no actuales de los objetos. 0: se conservan."
  type        = number
  default     = 0

  validation {
    condition     = var.dias_versiones_anteriores >= 0
    error_message = "dias_versiones_anteriores no puede ser negativo."
  }
}

variable "llave_kms_documentos" {
  description = "Llave de Cloud KMS (projects/.../cryptoKeys/...) para el cifrado del bucket. Vacío: cifrado administrado por Google."
  type        = string
  default     = ""
}

variable "auditoria_storage" {
  description = <<-EOT
    Configuración COMPLETA de los registros de auditoría de storage.googleapis.com en el proyecto: tipo de registro
    (ADMIN_READ, DATA_READ, DATA_WRITE) -> miembros exentos. Ejemplo: { DATA_WRITE = [] }. null (por defecto):
    Terraform no la toca.
    ADVERTENCIA: es autoritativa. Al aplicarla reemplaza la configuración de auditoría de storage.googleapis.com que
    ya tenga el proyecto (los tipos y exenciones que no estén aquí se pierden); antes de activarla, copiar aquí la
    configuración actual (gcloud projects get-iam-policy). El recurso tiene prevent_destroy: para dejar de
    administrarla sin borrarla, sacarlo del estado (state rm) y volver a null.
  EOT
  type        = map(list(string))
  default     = null

  validation {
    condition     = try(length(var.auditoria_storage) > 0 && alltrue([for tipo in keys(var.auditoria_storage) : contains(["ADMIN_READ", "DATA_READ", "DATA_WRITE"], tipo)]), var.auditoria_storage == null)
    error_message = "auditoria_storage: null o al menos un tipo, entre ADMIN_READ, DATA_READ y DATA_WRITE."
  }
}

# ----------------------------------------------------------------------------- secretos

variable "sgdea_grant" {
  description = "Valor de RAD_SGDEA_GRANT: define si el secreto de SGDEA es RAD_SGDEA_CLIENT_SECRET o RAD_SGDEA_CONTRASENA."
  type        = string
  default     = "client_credentials"

  validation {
    condition     = contains(["client_credentials", "password"], var.sgdea_grant)
    error_message = "sgdea_grant debe ser client_credentials o password."
  }
}

variable "verificacion_externa" {
  description = "Activa la verificación externa de identidad (RAD_VERIFICACION_EXTERNA=true). Las fuentes van en variables_servicio."
  type        = bool
  default     = false
}

variable "llaves_auditoria_anteriores" {
  description = "Crea el secreto de RAD_LLAVES_AUDITORIA_ANTERIORES (lista JSON con las llaves de auditoría retiradas) y lo entrega al servicio. Se activa al rotar RAD_LLAVE_AUDITORIA, con el valor ya cargado."
  type        = bool
  default     = false
}

variable "auditoria_secretos" {
  description = <<-EOT
    Configuración COMPLETA de los registros de auditoría de secretmanager.googleapis.com en el proyecto: tipo de
    registro (ADMIN_READ, DATA_READ, DATA_WRITE) -> miembros exentos. Ejemplo: { DATA_READ = [] } (quién lee el
    valor de un secreto). null (por defecto): Terraform no la toca.
    ADVERTENCIA: es autoritativa, con las mismas reglas que auditoria_storage.
  EOT
  type        = map(list(string))
  default     = null

  validation {
    condition     = try(length(var.auditoria_secretos) > 0 && alltrue([for tipo in keys(var.auditoria_secretos) : contains(["ADMIN_READ", "DATA_READ", "DATA_WRITE"], tipo)]), var.auditoria_secretos == null)
    error_message = "auditoria_secretos: null o al menos un tipo, entre ADMIN_READ, DATA_READ y DATA_WRITE."
  }
}

variable "region_secretos" {
  description = "Región de réplica de los secretos. Vacío: la región del ambiente."
  type        = string
  default     = ""
}

# ----------------------------------------------------------------------------- IA y OCR

variable "region_vertex" {
  description = "Región de Vertex AI (valor de RAD_REGION_GCP). Vacío: la región del ambiente."
  type        = string
  default     = ""
}

variable "rol_vertex" {
  description = "Rol de proyecto para invocar Vertex AI. Vacío: rol personalizado con aiplatform.endpoints.predict."
  type        = string
  default     = ""
}

variable "ocr_documentai" {
  description = "El OCR usa Document AI (RAD_PROVEEDOR_OCR=documentai): concede roles/documentai.apiUser al servicio."
  type        = bool
  default     = false
}

# ----------------------------------------------------------------------------- Cloud Run Service

variable "nombre_servicio" {
  description = "Nombre del Cloud Run Service. Vacío: <prefijo>-<ambiente>-servicio."
  type        = string
  default     = ""
}

variable "imagen" {
  description = "Imagen inicial del servicio. Después la actualiza el despliegue de la plataforma; Terraform no la revierte."
  type        = string
  default     = ""
}

variable "ingreso" {
  description = "Ingreso del servicio: solo la red interna o, además, un balanceador interno. Nunca público."
  type        = string
  default     = "INGRESS_TRAFFIC_INTERNAL_ONLY"

  validation {
    condition     = contains(["INGRESS_TRAFFIC_INTERNAL_ONLY", "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER"], var.ingreso)
    error_message = "ingreso: INGRESS_TRAFFIC_INTERNAL_ONLY o INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER."
  }
}

variable "invocadores" {
  description = "Miembros (serviceAccount:, group:) con roles/run.invoker: los sistemas que llaman a la API desde la red interna."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for m in var.invocadores : !contains(["allUsers", "allAuthenticatedUsers"], m)])
    error_message = "invocadores: el servicio no se expone a allUsers ni a allAuthenticatedUsers."
  }
}

variable "instancias_minimas" {
  description = "Instancias siempre encendidas: al menos 1 para que el buzón se lea sin peticiones."
  type        = number
  default     = 1

  validation {
    condition     = var.instancias_minimas >= 1
    error_message = "instancias_minimas debe ser al menos 1."
  }
}

variable "instancias_maximas" {
  description = "Instancias máximas. Con registro_trabajos = sqlite, 1. Recepción y análisis los hace una sola a la vez (candado); las demás atienden la API."
  type        = number
  default     = 1

  validation {
    condition     = var.instancias_maximas >= var.instancias_minimas
    error_message = "instancias_maximas no puede ser menor que instancias_minimas."
  }
}

variable "variables_servicio" {
  description = "Variables RAD_* no secretas del servicio (configuracion.md). Las que fija este módulo tienen prioridad."
  type        = map(string)
  default     = {}

  validation {
    condition     = alltrue([for k in keys(var.variables_servicio) : startswith(k, "RAD_") && !contains(["RAD_GRAPH_CLIENT_SECRET", "RAD_LLAVE_AUDITORIA", "RAD_LLAVES_AUDITORIA_ANTERIORES", "RAD_LLAVE_SEUDONIMO", "RAD_SGDEA_CLIENT_SECRET", "RAD_SGDEA_CONTRASENA", "RAD_SERVICIO_LLAVE_FIRMA", "RAD_VERIFICACION_EXTERNA"], k)])
    error_message = "variables_servicio: solo variables RAD_* y ningún secreto (RAD_VERIFICACION_EXTERNA va en verificacion_externa)."
  }
}

variable "firma_entregas" {
  description = "Crea el secreto de RAD_SERVICIO_LLAVE_FIRMA (obligatorio si RAD_SERVICIO_DESTINOS tiene destinos)."
  type        = bool
  default     = false
}

variable "red" {
  description = "Salida de red del servicio hacia SGDEA y Keycloak. modo: ninguna, conector (Serverless VPC Access) o directa (Direct VPC egress)."
  type = object({
    modo      = optional(string, "ninguna")
    conector  = optional(string, "")
    red       = optional(string, "")
    subred    = optional(string, "")
    etiquetas = optional(list(string), [])
    salida    = optional(string, "ALL_TRAFFIC")
  })
  default = {}

  validation {
    condition     = contains(["ninguna", "conector", "directa"], var.red.modo) && contains(["ALL_TRAFFIC", "PRIVATE_RANGES_ONLY"], var.red.salida)
    error_message = "red: modo ninguna, conector o directa; salida ALL_TRAFFIC o PRIVATE_RANGES_ONLY."
  }
}

variable "registro_trabajos" {
  description = "Registro de trabajos de la API (RAD_SERVICIO_REGISTRO): sqlite (disco de la instancia: exige instancias_maximas = 1; los trabajos se pierden al reemplazarla) o firestore (varias instancias)."
  type        = string
  default     = "sqlite"

  validation {
    condition     = contains(["firestore", "sqlite"], var.registro_trabajos)
    error_message = "registro_trabajos: firestore o sqlite."
  }
}

variable "crear_firestore" {
  description = "Con registro_trabajos = firestore, crea la base de Firestore. Con false, la base ya existe con el nombre de base_firestore."
  type        = bool
  default     = true
}

variable "base_firestore" {
  description = "Base de Firestore del registro de trabajos (RAD_SERVICIO_BASE_FIRESTORE). Vacío: <prefijo>-<ambiente>-servicio."
  type        = string
  default     = ""
}

variable "bucket_servicio" {
  description = "Bucket de las solicitudes y resultados de la API (RAD_SERVICIO_BUCKET). Vacío: <bucket_documentos>-servicio."
  type        = string
  default     = ""
}

variable "proteccion_borrado_servicio" {
  description = "Protección contra borrado del servicio."
  type        = bool
  default     = true
}

variable "cuentas_despliegue" {
  description = "Miembros que despliegan el servicio (la identidad del despliegue): reciben iam.serviceAccountUser sobre su cuenta."
  type        = list(string)
  default     = []
}
