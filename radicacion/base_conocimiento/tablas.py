"""Nombres de las tablas del dataset (`infra/bigquery/esquema.sql`): el código los toma solo de aquí."""
from __future__ import annotations

SOLICITUDES = "solicitudes"
FRAGMENTOS = "fragmentos"
PAGINAS_LEIDAS = "paginas_leidas"
DATOS_EXTRAIDOS = "datos_extraidos"
LECTURAS_COMPLETAS = "lecturas_completas"
COLA_ANALISIS = "cola_analisis"
CASOS = "casos"
CANDADOS_CORRIDA = "candados_corrida"
REFERENCIAS_RECEPCION = "referencias_recepcion"
VERIFICACIONES_EXTERNAS = "verificaciones_externas"
EVENTOS_AUDITORIA = "eventos_auditoria"
PARAMETROS_NEGOCIO = "parametros_negocio"
EJEMPLOS_CLASIFICACION = "ejemplos_clasificacion"
EJEMPLOS_LEXICO = "ejemplos_lexico"
EJEMPLOS_RECLASIFICACION = "ejemplos_reclasificacion"

TODAS = frozenset({
    SOLICITUDES, FRAGMENTOS, PAGINAS_LEIDAS, DATOS_EXTRAIDOS, LECTURAS_COMPLETAS, COLA_ANALISIS, CASOS,
    CANDADOS_CORRIDA, REFERENCIAS_RECEPCION, VERIFICACIONES_EXTERNAS, EVENTOS_AUDITORIA, PARAMETROS_NEGOCIO,
    EJEMPLOS_CLASIFICACION, EJEMPLOS_LEXICO, EJEMPLOS_RECLASIFICACION,
})
