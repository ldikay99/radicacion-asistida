# Valores de ejemplo para el ambiente DEV. Copiar como dev.tfvars (excluido del control de versiones) y reemplazar.

proyecto = "proyecto-ejemplo-dev"
region   = "us-east1"
ambiente = "dev"
prefijo  = "rad"

etiquetas = {
  centro_costo = "ejemplo"
}

# BigQuery
dataset            = "radicacion_dev"
horas_time_travel  = 168
llave_kms_bigquery = ""
aplicar_esquema    = true
editores_parametros = [
  "group:parametros-radicacion@example.com",
]

# Auditoría
resguardo_auditoria        = true
programacion_instantaneas  = "every day 05:17"
dias_vigencia_instantaneas = 0
alerta_auditoria           = true
canales_notificacion = [
  "projects/proyecto-ejemplo-dev/notificationChannels/0000000000000000000",
]

# Cloud Storage
bucket_documentos             = "proyecto-ejemplo-dev-radicacion-documentos"
dias_retencion_documentos     = 0
bloquear_retencion_documentos = false
dias_versiones_anteriores     = 0
llave_kms_documentos          = ""
auditoria_storage             = null

# Secretos
sgdea_grant                 = "client_credentials"
llaves_auditoria_anteriores = false
auditoria_secretos          = null

# IA y OCR
region_vertex  = ""
rol_vertex     = ""
ocr_documentai = false

# Cloud Run Service
imagen             = "us-east1-docker.pkg.dev/proyecto-ejemplo-dev/radicacion/radicacion:inicial"
ingreso            = "INGRESS_TRAFFIC_INTERNAL_ONLY"
instancias_minimas = 1
instancias_maximas = 1
registro_trabajos  = "sqlite"
invocadores = [
  "serviceAccount:sistema-consumidor@proyecto-ejemplo-dev.iam.gserviceaccount.com",
]
firma_entregas = false

variables_servicio = {
  RAD_GRAPH_TENANT_ID       = "00000000-0000-0000-0000-000000000000"
  RAD_GRAPH_CLIENT_ID       = "00000000-0000-0000-0000-000000000000"
  RAD_BUZON                 = "radicacion@example.com"
  RAD_CARPETA_ENTRADA       = "inbox"
  RAD_CARPETA_PROCESADAS    = "procesadas"
  RAD_SGDEA_URL             = "https://sgdea.example.com/api"
  RAD_SGDEA_TOKEN_URL       = "https://sso.example.com/realms/ejemplo/protocol/openid-connect/token"
  RAD_SGDEA_CLIENT_ID       = "radicacion"
  RAD_SGDEA_USUARIO_CREADOR = "0"
  RAD_SERVICIO_CLAVES       = "{\"bandeja\":\"<sha256 de la clave>\"}"
  RAD_SERVICIO_PERMISOS     = "{\"bandeja\":[\"casos.leer\",\"casos.procesar\",\"casos.cerrar\",\"casos.radicar\"]}"
}

red = {
  modo   = "directa"
  red    = "projects/proyecto-ejemplo-dev/global/networks/red-ejemplo"
  subred = "projects/proyecto-ejemplo-dev/regions/us-east1/subnetworks/subred-ejemplo"
  salida = "ALL_TRAFFIC"
}

cuentas_despliegue = [
  "serviceAccount:despliegue@proyecto-ejemplo-dev.iam.gserviceaccount.com",
]
