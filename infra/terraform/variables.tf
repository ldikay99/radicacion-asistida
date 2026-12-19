# ----------------------------------------------------------------------------- ambiente

variable "proyecto" {
  description = "Proyecto de Google Cloud del ambiente."
  type        = string
}

variable "region" {
  description = "Región del ambiente: jobs, disparadores, dataset, bucket y secretos."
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
  description = "Activa en P2 la verificación externa de identidad (RAD_VERIFICACION_EXTERNA=true). Las fuentes van en variables_p2."
  type        = bool
  default     = false
}

variable "llaves_auditoria_anteriores" {
  description = "Crea el secreto de RAD_LLAVES_AUDITORIA_ANTERIORES (lista JSON con las llaves de auditoría retiradas) y lo entrega a P2. Se activa al rotar RAD_LLAVE_AUDITORIA, con el valor ya cargado."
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
  description = "P1 usa Document AI (RAD_PROVEEDOR_OCR=documentai): concede roles/documentai.apiUser a P1."
  type        = bool
  default     = false
}

# ----------------------------------------------------------------------------- Cloud Run Jobs

variable "crear_jobs" {
  description = "Crea los dos Cloud Run Jobs. Con false, los jobs los crea la plantilla del release con los mismos nombres."
  type        = bool
  default     = false
}

variable "nombre_job_p1" {
  description = "Nombre del job P1. Vacío: <prefijo>-<ambiente>-p1."
  type        = string
  default     = ""
}

variable "nombre_job_p2" {
  description = "Nombre del job P2. Vacío: <prefijo>-<ambiente>-p2."
  type        = string
  default     = ""
}

variable "imagen" {
  description = "Imagen inicial de los jobs (solo con crear_jobs). Después la actualiza el release."
  type        = string
  default     = ""
}

variable "tiempo_maximo_s" {
  description = "Tiempo máximo de la tarea, en segundos (igual a RAD_TIMEOUT_CORRIDA_S)."
  type        = number
  default     = 3600
}

variable "variables_p1" {
  description = "Variables RAD_* no secretas de P1 (configuracion.md). Las que fija este módulo tienen prioridad."
  type        = map(string)
  default     = {}

  validation {
    condition     = alltrue([for k in keys(var.variables_p1) : startswith(k, "RAD_") && !contains(["RAD_GRAPH_CLIENT_SECRET", "RAD_LLAVE_AUDITORIA", "RAD_LLAVES_AUDITORIA_ANTERIORES", "RAD_LLAVE_SEUDONIMO", "RAD_SGDEA_CLIENT_SECRET", "RAD_SGDEA_CONTRASENA", "RAD_SERVICIO_LLAVE_FIRMA"], k)])
    error_message = "variables_p1: solo variables RAD_* y ningún secreto."
  }
}

variable "variables_p2" {
  description = "Variables RAD_* no secretas de P2 (configuracion.md). Las que fija este módulo tienen prioridad."
  type        = map(string)
  default     = {}

  validation {
    condition     = alltrue([for k in keys(var.variables_p2) : startswith(k, "RAD_") && !contains(["RAD_GRAPH_CLIENT_SECRET", "RAD_LLAVE_AUDITORIA", "RAD_LLAVES_AUDITORIA_ANTERIORES", "RAD_LLAVE_SEUDONIMO", "RAD_SGDEA_CLIENT_SECRET", "RAD_SGDEA_CONTRASENA", "RAD_SERVICIO_LLAVE_FIRMA", "RAD_VERIFICACION_EXTERNA"], k)])
    error_message = "variables_p2: solo variables RAD_* y ningún secreto (RAD_VERIFICACION_EXTERNA va en verificacion_externa)."
  }
}

variable "red_p1" {
  description = "Salida de red de P1. modo: ninguna, conector (Serverless VPC Access) o directa (Direct VPC egress)."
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
    condition     = contains(["ninguna", "conector", "directa"], var.red_p1.modo) && contains(["ALL_TRAFFIC", "PRIVATE_RANGES_ONLY"], var.red_p1.salida)
    error_message = "red_p1: modo ninguna, conector o directa; salida ALL_TRAFFIC o PRIVATE_RANGES_ONLY."
  }
}

variable "red_p2" {
  description = "Salida de red de P2 hacia SGDEA y Keycloak. modo: ninguna, conector (Serverless VPC Access) o directa (Direct VPC egress)."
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
    condition     = contains(["ninguna", "conector", "directa"], var.red_p2.modo) && contains(["ALL_TRAFFIC", "PRIVATE_RANGES_ONLY"], var.red_p2.salida)
    error_message = "red_p2: modo ninguna, conector o directa; salida ALL_TRAFFIC o PRIVATE_RANGES_ONLY."
  }
}

variable "proteccion_borrado_jobs" {
  description = "Protección contra borrado de los jobs creados por este módulo."
  type        = bool
  default     = true
}

variable "cuentas_despliegue" {
  description = "Miembros que despliegan los jobs (p. ej. la identidad del release): reciben iam.serviceAccountUser sobre las cuentas de P1 y P2."
  type        = list(string)
  default     = []
}

# ----------------------------------------------------------------------------- Cloud Scheduler

variable "crear_disparadores" {
  description = "Crea los disparadores y el permiso de ejecución sobre los jobs. Los jobs deben existir."
  type        = bool
  default     = true
}

variable "programacion_p1" {
  description = "Programación (cron) del disparador de P1."
  type        = string
  default     = "*/5 * * * *"
}

variable "programacion_p2" {
  description = "Programación (cron) del disparador de P2."
  type        = string
  default     = "*/2 * * * *"
}

variable "zona_horaria" {
  description = "Zona horaria de los disparadores."
  type        = string
  default     = "Etc/UTC"
}

variable "disparadores_pausados" {
  description = "Crea o deja los disparadores en pausa."
  type        = bool
  default     = false
}
