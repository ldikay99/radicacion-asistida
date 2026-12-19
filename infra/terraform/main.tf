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

  cuentas_job = toset(["p1", "p2"])

  # Secreto -> variable de entorno y jobs que lo leen.
  secretos = {
    for variable, jobs in merge(
      {
        RAD_GRAPH_CLIENT_SECRET                                                              = ["p1"]
        RAD_LLAVE_AUDITORIA                                                                  = ["p1", "p2"]
        RAD_LLAVE_SEUDONIMO                                                                  = ["p2"]
        (var.sgdea_grant == "password" ? "RAD_SGDEA_CONTRASENA" : "RAD_SGDEA_CLIENT_SECRET") = ["p2"]
      },
      var.llaves_auditoria_anteriores ? { RAD_LLAVES_AUDITORIA_ANTERIORES = ["p2"] } : {},
    ) :
    variable => {
      id   = "${local.base}-${replace(lower(trimprefix(variable, "RAD_")), "_", "-")}"
      jobs = jobs
    }
  }

  acceso_secretos = merge([
    for variable, s in local.secretos : {
      for job in s.jobs : "${variable}.${job}" => { variable = variable, job = job }
    }
  ]...)

  # Rol de tabla por job: lectura (get, getData), escritura (get, getData, updateData),
  # escritura_sin_lectura (get, updateData).
  permisos_tablas = {
    p1 = {
      solicitudes           = "escritura"
      fragmentos            = "escritura"
      paginas_leidas        = "escritura"
      datos_extraidos       = "escritura"
      lecturas_completas    = "escritura"
      referencias_recepcion = "escritura"
      cola_analisis         = "escritura"
      casos                 = "lectura"
      candados_corrida      = "escritura"
      eventos_auditoria     = "escritura_sin_lectura"
    }
    p2 = {
      solicitudes              = "lectura"
      fragmentos               = "lectura"
      datos_extraidos          = "lectura"
      lecturas_completas       = "lectura"
      cola_analisis            = "lectura"
      casos                    = "escritura"
      candados_corrida         = "escritura"
      eventos_auditoria        = "escritura"
      parametros_negocio       = "lectura"
      verificaciones_externas  = "escritura"
      ejemplos_clasificacion   = "lectura"
      ejemplos_lexico          = "lectura"
      ejemplos_reclasificacion = "lectura"
    }
  }

  permisos_tablas_planos = merge([
    for job, tablas in local.permisos_tablas : {
      for tabla, rol in tablas : "${job}.${tabla}" => { job = job, tabla = tabla, rol = rol }
    }
  ]...)

  nombres_jobs = {
    p1 = coalesce(var.nombre_job_p1, "${local.base}-p1")
    p2 = coalesce(var.nombre_job_p2, "${local.base}-p2")
  }

  programacion = {
    p1 = var.programacion_p1
    p2 = var.programacion_p2
  }
}
