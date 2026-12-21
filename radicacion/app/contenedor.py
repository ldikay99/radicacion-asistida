"""Ensamblado de dependencias por job y ambiente."""
from __future__ import annotations

import logging
from dataclasses import dataclass

from pydantic import SecretStr

from radicacion.config import IA_SIMULADA, IA_VERTEX, Config, cargar
from radicacion.dominio.modelos import Canal

log = logging.getLogger(__name__)


@dataclass
class ContenedorP1:
    cfg: Config
    fuente: object
    kb: object
    originales: object
    auditoria: object
    p1: object
    reclasificaciones: object = None


@dataclass
class ContenedorP2:
    cfg: Config
    kb: object
    originales: object
    auditoria: object
    ia: object
    formulario: object
    sgdea: object
    conciliacion: object
    parametros: object
    p2: object
    conciliador: object


class ConfiguracionIncompleta(RuntimeError):
    """Faltan parámetros o adaptadores para el ambiente solicitado."""


_PARAMETROS_GCP = ("proyecto_gcp", "dataset_bigquery", "llave_auditoria")
_PARAMETROS_P2 = ("llave_seudonimo",)
_PARAMETROS_P1 = ("graph_tenant_id", "graph_client_id", "graph_client_secret", "buzon")
_PARAMETROS_SGDEA = ("sgdea_url", "sgdea_token_url", "sgdea_client_id", "sgdea_usuario_creador")
SIMULADO = "simulado"
_SIN_DAR = object()
REGISTROS_PERSONAS: dict[str, tuple[str, str]] = {
    "adres": ("radicacion.adaptadores.registros.adres", "RegistroADRES"),
    "registraduria": ("radicacion.adaptadores.registros.registraduria", "VigenciaRegistraduria"),
}
REGISTROS_EMPRESAS: dict[str, tuple[str, str]] = {
    "datos_abiertos": ("radicacion.adaptadores.registros.datos_abiertos", "EmpresasDatosAbiertos"),
}
_LLAVE_LOCAL = b"huella-de-verificaciones-del-ambiente-local"


def construir_p1(cfg: Config | None = None, parametros=None, infra=None) -> ContenedorP1:
    cfg = cfg or cargar()
    if cfg.ambiente == "local":
        from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta
        kb, originales, auditoria = infra or _locales(cfg)
        fuente = FuenteCarpeta(cfg.dir_entrada, max_reintentos=cfg.correo_max_reintentos)
        return _ensamblar_p1(cfg, fuente, kb, originales, auditoria)
    from radicacion.adaptadores.fuente_graph import ConfigGraph, FuenteGraph
    _exigir(cfg, (*_PARAMETROS_GCP, *_PARAMETROS_P1))
    kb, originales, auditoria = infra or _gcp(cfg, "p1")
    mover = (lambda: parametros.obtener("mover_correos")) if parametros is not None else (lambda: True)
    return _ensamblar_p1(cfg, FuenteGraph(ConfigGraph.desde_config(cfg), mover=mover), kb, originales, auditoria)


def construir_p2(cfg: Config | None = None, parametros=None, *, formulario=None, sgdea=None,
                 conciliacion=None, infra=None, interruptores: bool = False) -> ContenedorP2:
    cfg = cfg or cargar()
    if cfg.ambiente == "local":
        from radicacion.adaptadores.conciliacion_local import ConciliacionSimulada
        from radicacion.adaptadores.formulario_local import FormularioLocal
        from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
        from radicacion.adaptadores.sgdea_simulado import SGDEASimulado
        from radicacion.parametros import Parametros, ParametrosArchivo

        kb, originales, auditoria = infra or _locales(cfg)
        return _ensamblar_p2(
            cfg, kb, originales, auditoria, formulario=formulario or FormularioLocal(cfg.dir_datos),
            sgdea=sgdea or SGDEASimulado(), fuente_institucional=FuenteInstitucionalLocal(),
            conciliacion=conciliacion or ConciliacionSimulada(cfg.dir_datos / "sgdea_radicados.json"),
            parametros=parametros or Parametros(ParametrosArchivo(cfg.dir_datos / "parametros.json"), ttl_s=5),
            interruptores=interruptores)

    from radicacion.adaptadores.parametros_bigquery import ParametrosBigQuery
    from radicacion.parametros import Parametros

    _exigir(cfg, (*_PARAMETROS_GCP, *_PARAMETROS_P2, *_PARAMETROS_SGDEA))
    config_sgdea(cfg)
    kb, originales, auditoria = infra or _gcp(cfg, "p2")
    radicacion, fuente_institucional, consulta, formulario_sgdea = construir_sgdea(cfg, originales, auditoria)
    return _ensamblar_p2(cfg, kb, originales, auditoria, formulario=formulario or formulario_sgdea,
                         sgdea=sgdea or radicacion,
                         fuente_institucional=fuente_institucional, conciliacion=conciliacion or consulta,
                         parametros=parametros or Parametros(ParametrosBigQuery(
                             cfg.proyecto_gcp, cfg.dataset_bigquery, job="p2",
                             max_bytes_facturados=cfg.bigquery_max_bytes)), interruptores=interruptores)


def infraestructura(cfg: Config):
    if cfg.ambiente == "local":
        return _locales(cfg)
    _exigir(cfg, (*_PARAMETROS_GCP, *_PARAMETROS_P2))
    return _gcp(cfg, "p2")


def parametros_de_negocio(cfg: Config, vigencia_s: float):
    from radicacion.parametros import ParametrosArchivo, ParametrosServicio
    if cfg.ambiente == "local":
        return ParametrosServicio(ParametrosArchivo(cfg.dir_datos / "parametros.json"), ttl_s=vigencia_s)
    from radicacion.adaptadores.parametros_bigquery import ParametrosBigQuery
    return ParametrosServicio(ParametrosBigQuery(cfg.proyecto_gcp, cfg.dataset_bigquery, job="p2",
                                         max_bytes_facturados=cfg.bigquery_max_bytes), ttl_s=vigencia_s)


def _secreto(valor: SecretStr | None) -> str:
    return valor.get_secret_value() if valor else ""


def _exigir(cfg: Config, nombres: tuple[str, ...]) -> None:
    valores = {p: getattr(cfg, p) for p in nombres}
    faltantes = [p for p, v in valores.items() if (_secreto(v) if isinstance(v, SecretStr) else v) in (None, "")]
    if faltantes:
        raise ConfiguracionIncompleta("faltan parámetros: " + ", ".join(f"RAD_{p.upper()}" for p in faltantes))


def exigir_servicio(cfg: Config) -> None:
    """Fuera de local, lo que el servicio usa al atender cada solicitud: OCR, IA y la consulta de SGDEA."""
    if cfg.ambiente == "local":
        return
    if cfg.proveedor_ocr == "simulado":
        _solo_local(cfg, "RAD_PROVEEDOR_OCR=simulado", "tesseract o documentai")
    if cfg.proveedor_ocr == "documentai":
        _exigir(cfg, ("proyecto_gcp", "documentai_procesador"))
    if cfg.vision_regiones and not cfg.proyecto_gcp:
        raise ConfiguracionIncompleta("RAD_VISION_REGIONES requiere RAD_PROYECTO_GCP")
    if cfg.proveedor_ia == IA_SIMULADA:
        _solo_local(cfg, "RAD_PROVEEDOR_IA=simulado", IA_VERTEX)
    try:
        cfg.exigir_ia()
    except ValueError as error:
        raise ConfiguracionIncompleta(str(error)) from None
    config_sgdea(cfg)


def _solo_local(cfg: Config, opcion: str, alternativa: str) -> None:
    """Los simulados existen solo en local: fuera de local la configuración se rechaza al arrancar."""
    if cfg.ambiente != "local":
        raise ConfiguracionIncompleta(f"{opcion} solo se permite en local; en {cfg.ambiente} use {alternativa}")


def _circuito(cfg: Config, nombre: str):
    from radicacion.transversal.resiliencia import CortaCircuitos
    return CortaCircuitos(cfg.fallas_para_abrir_circuito, cfg.segundos_reapertura_circuito, nombre=nombre)


def _ia(cfg: Config):
    from radicacion.adaptadores.ia_fabrica import construir_ia
    if cfg.proveedor_ia == IA_SIMULADA:
        _solo_local(cfg, "RAD_PROVEEDOR_IA=simulado", IA_VERTEX)
    return construir_ia(cfg)


def construir_fuente_institucional(cfg: Config):
    """Fuente de personas y empresas, de solo lectura."""
    if cfg.ambiente == "local":
        from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
        return FuenteInstitucionalLocal()
    return construir_sgdea(cfg, originales=None)[1]


def construir_propuesta(cfg: Config, fuente_institucional,
                        compartidos: dict | None = None) -> tuple[ContenedorP1, ContenedorP2]:
    """P1 y P2 sobre `cfg.dir_datos`, sin salida a SGDEA: el resultado es una propuesta, nunca un radicado."""
    from radicacion.adaptadores.conciliacion_local import ConciliacionSimulada
    from radicacion.adaptadores.formulario_local import FormularioLocal
    from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta
    from radicacion.adaptadores.sgdea_simulado import SGDEASimulado
    from radicacion.parametros import Parametros, ParametrosFijos

    kb, originales, auditoria = _locales(cfg)
    p1 = _ensamblar_p1(cfg, FuenteCarpeta(cfg.dir_entrada), kb, originales, auditoria)
    p2 = _ensamblar_p2(cfg, kb, originales, auditoria, formulario=FormularioLocal(cfg.dir_datos), sgdea=SGDEASimulado(),
                       fuente_institucional=fuente_institucional,
                       conciliacion=ConciliacionSimulada(cfg.dir_datos / "radicados.json"),
                       parametros=Parametros(ParametrosFijos({"asignacion_automatica_activa": False})),
                       **(compartidos or {}))
    return p1, p2


def componentes_compartidos(cfg: Config) -> dict:
    return {"ia": _ia(cfg), "ejemplos": construir_ejemplos(cfg),
            "reclasificaciones": construir_ejemplos_reclasificacion(cfg)}


def originales_locales(cfg: Config):
    from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta
    from radicacion.adaptadores.originales import OriginalesEfimeros
    return OriginalesEfimeros([("", FuenteCarpeta(cfg.dir_entrada))], memoria=_memoria_originales(cfg))


def _memoria_originales(cfg: Config):
    from radicacion.transversal.memoria import MemoriaEfimera
    return MemoriaEfimera(cfg.originales_memoria_mb * 1024 * 1024, cfg.originales_memoria_s)


def _locales(cfg: Config):
    from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
    from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
    from radicacion.transversal.auditoria import AuditoriaJSONL

    cfg.dir_datos.mkdir(parents=True, exist_ok=True)
    return (BaseConocimientoSQLite(cfg.dir_datos / "conocimiento.db", EmbeddingsLocal()),
            originales_locales(cfg), AuditoriaJSONL(cfg.dir_datos / "auditoria.jsonl"))


def _gcp(cfg: Config, job: str):
    from radicacion.adaptadores.auditoria_bigquery import AuditoriaBigQuery
    from radicacion.adaptadores.embeddings_vertex import EmbeddingsVertex
    from radicacion.adaptadores.fuente_graph import PREFIJO_ID, ConfigGraph, FuenteGraph
    from radicacion.adaptadores.originales import OriginalesEfimeros
    from radicacion.base_conocimiento.bigquery import BaseConocimientoBigQuery

    proyecto, dataset, tope = cfg.proyecto_gcp, cfg.dataset_bigquery, cfg.bigquery_max_bytes
    if (proyecto, dataset) == (cfg.replica_sgdea_proyecto, cfg.replica_sgdea_dataset):
        raise ConfiguracionIncompleta("RAD_DATASET_BIGQUERY no puede ser el dataset de la réplica de SGDEA")
    _exigir(cfg, _PARAMETROS_P1)
    llave = _secreto(cfg.llave_seudonimo).encode("utf-8") if job == "p2" else None
    vectores = EmbeddingsVertex(proyecto=proyecto, ubicacion=cfg.region_gcp, timeout_s=cfg.timeout_ia_s)
    kb = BaseConocimientoBigQuery(proyecto, dataset, vectores, job=job, llave_seudonimo=llave,
                                  max_bytes_facturados=tope)
    # Los originales no se guardan: se piden otra vez al buzón por su id inmutable.
    originales = OriginalesEfimeros([(PREFIJO_ID, FuenteGraph(ConfigGraph.desde_config(cfg)))],
                                    memoria=_memoria_originales(cfg))
    return (kb, originales,
            AuditoriaBigQuery(proyecto, dataset, _secreto(cfg.llave_auditoria).encode("utf-8"), job=job,
                              max_bytes_facturados=tope,
                              llaves_anteriores=[_secreto(k).encode("utf-8") for k in cfg.llaves_auditoria_anteriores]))


def _ensamblar_p1(cfg: Config, fuente, kb, originales, auditoria) -> ContenedorP1:
    from radicacion.adaptadores.ocr_fabrica import construir_ocr, construir_vision
    from radicacion.p1_recepcion.pipeline import ProyectoRecepcion

    if cfg.proveedor_ocr == "simulado":
        _solo_local(cfg, "RAD_PROVEEDOR_OCR=simulado", "tesseract o documentai")
    p1 = ProyectoRecepcion(cfg, kb, originales, construir_ocr(cfg), auditoria, vision=construir_vision(cfg))
    return ContenedorP1(cfg, fuente, kb, originales, auditoria, p1,
                        construir_reclasificaciones(cfg, recibidas=p1.recibidas))


def construir_reclasificaciones(cfg: Config, recibidas=None):
    if not cfg.replica_sgdea_proyecto or not cfg.canal_activo(Canal.RECLASIFICACION_PQRD):
        return None
    from radicacion.adaptadores.fuente_reclasificaciones import FuenteReclasificacionesSGDEA
    from radicacion.reglas.catalogo import cargar_catalogo
    return FuenteReclasificacionesSGDEA(cfg.replica_sgdea_proyecto, cfg.replica_sgdea_dataset,
                                        cargar_catalogo(cfg.dir_catalogos).esquema, cfg.proyecto_gcp,
                                        max_bytes_facturados=cfg.bigquery_max_bytes, recibidas=recibidas)


def construir_formulario_web(cfg: Config, job: str = "p1"):
    if not cfg.replica_sgdea_proyecto:
        return None
    from radicacion.adaptadores.fuente_formulario_web import FuenteFormularioWebSGDEA
    return FuenteFormularioWebSGDEA(cfg.replica_sgdea_proyecto, cfg.replica_sgdea_dataset, cfg.proyecto_gcp,
                                    max_bytes_facturados=cfg.bigquery_max_bytes, job=job,
                                    usuario_web=cfg.formulario_web_usuario)


def _ensamblar_p2(cfg: Config, kb, originales, auditoria, *, formulario, sgdea, fuente_institucional, conciliacion,
                  parametros, ia=None, ejemplos=_SIN_DAR, reclasificaciones=_SIN_DAR,
                  interruptores: bool = False) -> ContenedorP2:
    from radicacion.adaptadores.protegidos import RadicacionConInterruptor, RadicacionProtegida
    from radicacion.p2_analisis.conciliacion import Conciliador
    from radicacion.p2_analisis.pipeline import ProyectoAnalisis
    from radicacion.reglas.motor import MotorReglas

    ia = ia if ia is not None else _ia(cfg)
    salida = RadicacionProtegida(sgdea, _circuito(cfg, "sgdea"))
    if interruptores:
        salida = RadicacionConInterruptor(salida, lambda: parametros.obtener("radicar_activo"))
    p2 = ProyectoAnalisis(cfg, kb, ia, formulario, salida,
                          fuente_institucional, auditoria, MotorReglas(cfg.dir_catalogos), parametros=parametros,
                          leer_radicado_final=cfg.conciliar_automaticas and conciliacion.habilitada,
                          ejemplos=construir_ejemplos(cfg) if ejemplos is _SIN_DAR else ejemplos,
                          verificacion=construir_verificacion(cfg, kb),
                          reclasificaciones=construir_ejemplos_reclasificacion(cfg) if reclasificaciones is _SIN_DAR
                          else reclasificaciones,
                          radicados_web=construir_formulario_web(cfg, "p2"))
    conciliador = Conciliador(kb, conciliacion, p2.casos, auditoria, parametros, cfg)
    return ContenedorP2(cfg, kb, originales, auditoria, ia, formulario, sgdea, conciliacion, parametros, p2,
                        conciliador)


def embeddings_consulta(cfg: Config):
    if cfg.proyecto_gcp:
        from radicacion.adaptadores.embeddings_vertex import EmbeddingsVertex
        from radicacion.adaptadores.protegidos import EmbeddingsProtegidos
        return EmbeddingsProtegidos(EmbeddingsVertex(proyecto=cfg.proyecto_gcp, ubicacion=cfg.region_gcp,
                                                     timeout_s=cfg.timeout_ia_s))
    from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
    return EmbeddingsLocal()


def construir_ejemplos(cfg: Config):
    """Índice de casos históricos para la clasificación, o None (apagado por defecto)."""
    if not cfg.ejemplos_clasificacion:
        return None
    from radicacion.base_conocimiento.ejemplos import IndiceEjemplos

    if cfg.ambiente == "local":
        if cfg.ruta_ejemplos is None or not cfg.ruta_ejemplos.is_file():
            log.warning("ejemplos de clasificacion activos sin indice local: quedan apagados")
            return None
        from radicacion.adaptadores.ejemplos_sqlite import EjemplosSQLite
        fuente = EjemplosSQLite(cfg.ruta_ejemplos)
    else:
        from radicacion.adaptadores.ejemplos_bigquery import EjemplosBigQuery
        fuente = EjemplosBigQuery(cfg.proyecto_gcp, cfg.dataset_bigquery, job="p2",
                                  max_bytes_facturados=cfg.bigquery_max_bytes)
    return IndiceEjemplos(fuente, embeddings_consulta(cfg))


def construir_ejemplos_reclasificacion(cfg: Config):
    if not cfg.replica_sgdea_proyecto:
        return None
    from radicacion.base_conocimiento.ejemplos import IndiceEjemplos

    if cfg.ambiente == "local":
        if cfg.ruta_ejemplos_reclasificacion is None or not cfg.ruta_ejemplos_reclasificacion.is_file():
            return None
        from radicacion.adaptadores.ejemplos_sqlite import EjemplosSQLite
        fuente = EjemplosSQLite(cfg.ruta_ejemplos_reclasificacion)
    else:
        from radicacion.adaptadores.ejemplos_bigquery import EjemplosBigQuery
        from radicacion.base_conocimiento.tablas import EJEMPLOS_RECLASIFICACION
        fuente = EjemplosBigQuery(cfg.proyecto_gcp, cfg.dataset_bigquery, job="p2",
                                  max_bytes_facturados=cfg.bigquery_max_bytes, tabla=EJEMPLOS_RECLASIFICACION)
    return IndiceEjemplos(fuente, embeddings_consulta(cfg))


def construir_verificacion(cfg: Config, cache):
    """Verificación externa de identidad (None si `RAD_VERIFICACION_EXTERNA` está apagada)."""
    if not cfg.verificacion_externa:
        return None
    from radicacion.adaptadores.registros.cadena import CadenaEmpresas, CadenaPersonas
    from radicacion.p2_analisis.verificacion import TIPOS_ALTERNATIVOS, VerificacionExterna

    local = cfg.ambiente == "local"
    nombres_personas = cfg.verificacion_fuentes_personas or ((SIMULADO,) if local else ())
    nombres_empresas = cfg.verificacion_fuentes_empresas or ((SIMULADO,) if local else ())
    if not nombres_personas or not nombres_empresas:
        raise ConfiguracionIncompleta("con RAD_VERIFICACION_EXTERNA faltan RAD_VERIFICACION_FUENTES_PERSONAS o "
                                      "RAD_VERIFICACION_FUENTES_EMPRESAS")
    if not local:
        _exigir(cfg, ("llave_seudonimo",))
    personas = CadenaPersonas([_registro(cfg, n, REGISTROS_PERSONAS, "personas") for n in nombres_personas])
    empresas = CadenaEmpresas([_registro(cfg, n, REGISTROS_EMPRESAS, "empresas") for n in nombres_empresas])
    llave = _secreto(cfg.llave_seudonimo).encode("utf-8") or _LLAVE_LOCAL
    return VerificacionExterna(
        personas, empresas, cache, llave, cuando=cfg.verificacion_cuando,
        tipos_alternativos=TIPOS_ALTERNATIVOS, concurrencia=cfg.verificacion_concurrencia,
        vigencia_dias=cfg.verificacion_vigencia_dias)


def _registro(cfg: Config, nombre: str, registros: dict[str, tuple[str, str]], clase: str):
    """Adaptador de una fuente de la cadena por su nombre."""
    if nombre == SIMULADO:
        from radicacion.adaptadores.registros import simulado

        _solo_local(cfg, f"RAD_VERIFICACION_FUENTES_{clase.upper()}={SIMULADO}", "fuentes reales")
        return simulado.VerificadorPersonasSimulado() if clase == "personas" else simulado.VerificadorEmpresasSimulado()
    if nombre not in registros:
        raise ConfiguracionIncompleta(f"fuente de {clase} desconocida en RAD_VERIFICACION_FUENTES_{clase.upper()}: "
                                      f"{nombre} (disponibles: {', '.join(registros) or 'ninguna'})")
    from importlib import import_module

    from radicacion.adaptadores.registros.base import ConfigRegistro, RegistroNoDisponible
    from radicacion.transversal.resiliencia import CortaCircuitos

    modulo, nombre_clase = registros[nombre]
    adaptador = getattr(import_module(modulo), nombre_clase)
    circuito = CortaCircuitos(cfg.fallas_para_abrir_circuito, cfg.segundos_reapertura_circuito,
                              excepciones=(RegistroNoDisponible,), nombre=f"registro_{nombre}")
    return adaptador(ConfigRegistro(timeout_s=cfg.verificacion_timeout_s, ip_salida=cfg.verificacion_ip_salida,
                                    token_aplicacion=_secreto(cfg.token_datos_abiertos) or None),
                     circuito)


def config_sgdea(cfg: Config):
    """Conexión a SGDEA del ambiente. Falla si falta un parámetro o una URL no es https."""
    from radicacion.adaptadores.sgdea_cliente import ConfigSGDEA

    _exigir(cfg, _PARAMETROS_SGDEA)
    try:
        return ConfigSGDEA(
            url=cfg.sgdea_url, token_url=cfg.sgdea_token_url, client_id=cfg.sgdea_client_id, grant=cfg.sgdea_grant,
            client_secret=cfg.sgdea_client_secret.get_secret_value() if cfg.sgdea_client_secret else None,
            usuario=cfg.sgdea_usuario,
            contrasena=cfg.sgdea_contrasena.get_secret_value() if cfg.sgdea_contrasena else None,
            url_personas=cfg.sgdea_url_personas, url_empresas=cfg.sgdea_url_empresas, scope=cfg.sgdea_scope,
            timeout_s=cfg.sgdea_timeout_s, timeout_radicacion_s=cfg.sgdea_timeout_radicacion_s)
    except ValueError as error:
        raise ConfiguracionIncompleta(str(error)) from None


def construir_historial_correos(cfg: Config):
    if not cfg.replica_sgdea_proyecto:
        return None
    from radicacion.adaptadores.historial_correos_sgdea import HistorialCorreosSGDEA
    return HistorialCorreosSGDEA(cfg.replica_sgdea_proyecto, cfg.replica_sgdea_dataset, cfg.proyecto_gcp,
                                 max_bytes_facturados=cfg.bigquery_max_bytes)


def construir_verificacion_replica(cfg: Config):
    if not cfg.replica_sgdea_proyecto:
        return None
    from radicacion.adaptadores.verificacion_replica_sgdea import VerificacionReplicaSGDEA
    return VerificacionReplicaSGDEA(cfg.replica_sgdea_proyecto, cfg.replica_sgdea_dataset, cfg.proyecto_gcp,
                                    max_bytes_facturados=cfg.bigquery_max_bytes)


def construir_sgdea(cfg: Config, originales, auditoria=None, http=None):
    from radicacion.adaptadores.fuente_institucional_sgdea import FuenteInstitucionalSGDEA
    from radicacion.adaptadores.sgdea_cliente import ClienteSGDEA, ErrorSGDEA
    from radicacion.adaptadores.sgdea_conciliacion import ConciliacionSGDEA
    from radicacion.adaptadores.sgdea_formulario import FormularioSGDEA
    from radicacion.adaptadores.sgdea_radicacion import (
        ParametrosRadicacion,
        RadicacionSGDEA,
        motivos_bloqueo_desde_auditoria,
    )
    from radicacion.reglas.catalogo import cargar_catalogo
    from radicacion.transversal.resiliencia import CortaCircuitos

    cliente = ClienteSGDEA(config_sgdea(cfg), http=http)
    catalogo = cargar_catalogo(cfg.dir_catalogos)
    parametros = ParametrosRadicacion(usuario_creador=cfg.sgdea_usuario_creador,
                                      max_verificaciones=cfg.sgdea_max_verificaciones,
                                      max_intentos_adjuntos=cfg.sgdea_max_intentos_adjuntos)
    motivos_bloqueo = motivos_bloqueo_desde_auditoria(auditoria) if auditoria else None
    radicacion = RadicacionSGDEA(cliente, originales, catalogo, parametros, motivos_bloqueo=motivos_bloqueo,
                                 verificacion=construir_verificacion_replica(cfg), activos=cfg.tipos_activos)
    circuito = CortaCircuitos(cfg.fallas_para_abrir_circuito, cfg.segundos_reapertura_circuito,
                              excepciones=(ErrorSGDEA,), nombre="sgdea_fuente")
    return (radicacion, FuenteInstitucionalSGDEA(cliente, circuito, historial=construir_historial_correos(cfg)),
            ConciliacionSGDEA(cliente, catalogo, cfg.conciliacion_ventana_dias),
            FormularioSGDEA(cliente, originales, catalogo, motivos_bloqueo=motivos_bloqueo))
