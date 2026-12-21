locals {
  base     = "${var.prefijo}-${var.ambiente}"
  base_rol = replace(local.base, "-", "_")

  etiquetas = merge(var.etiquetas, {
    sistema  = "radicacion"
    ambiente = var.ambiente
  })

  region_vertex    = coalesce(var.region_vertex, var.region)
  region_secretos  = coalesce(var.region_secretos, var.region)
  ubicacion_bucket = coalesce(var.ubicacion_bucket, var.region)
  ruta_esquema     = coalesce(var.ruta_esquema, "${path.module}/../bigquery/esquema.sql")
  dataset_resg     = coalesce(var.dataset_resguardo, "${var.dataset}_resguardo")

  # Secretos del servicio: variable de entorno -> id del secreto.
  secretos = {
    for variable in concat(
      ["RAD_GRAPH_CLIENT_SECRET", "RAD_LLAVE_AUDITORIA", "RAD_LLAVE_SEUDONIMO",
      var.sgdea_grant == "password" ? "RAD_SGDEA_CONTRASENA" : "RAD_SGDEA_CLIENT_SECRET"],
      var.llaves_auditoria_anteriores ? ["RAD_LLAVES_AUDITORIA_ANTERIORES"] : [],
      var.firma_entregas ? ["RAD_SERVICIO_LLAVE_FIRMA"] : [],
    ) :
    variable => {
      id = "${local.base}-${replace(lower(trimprefix(variable, "RAD_")), "_", "-")}"
    }
  }

  # Rol por tabla: lectura (get, getData), escritura (get, getData, updateData). El servicio recibe, analiza y
  # concilia; parametros_negocio es de escritura porque ahí quedan los cambios de los interruptores, con quién y por qué.
  permisos_tablas = {
    solicitudes              = "escritura"
    fragmentos               = "escritura"
    paginas_leidas           = "escritura"
    datos_extraidos          = "escritura"
    lecturas_completas       = "escritura"
    referencias_recepcion    = "escritura"
    cola_analisis            = "escritura"
    casos                    = "escritura"
    candados_corrida         = "escritura"
    eventos_auditoria        = "escritura"
    parametros_negocio       = "escritura"
    verificaciones_externas  = "escritura"
    ejemplos_clasificacion   = "lectura"
    ejemplos_lexico          = "lectura"
    ejemplos_reclasificacion = "lectura"
  }

  nombre_servicio = coalesce(var.nombre_servicio, "${local.base}-servicio")
  bucket_servicio = coalesce(var.bucket_servicio, "${var.proyecto}-${local.base}-servicio")
  base_firestore  = coalesce(var.base_firestore, "${local.base}-servicio")
}
