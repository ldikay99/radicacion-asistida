from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from radicacion.config import PROVEEDORES_IA, cargar


def _imprimir(obj) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=2, default=str) + "\n")


def _procesar(cfg, carpeta: Path) -> list[dict]:
    from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta
    from radicacion.app import job_p2
    from radicacion.app.contenedor import construir_p1, construir_p2
    from radicacion.app.job_p1 import ProcesadorRecepcion

    p1 = ProcesadorRecepcion(construir_p1(cfg).p1, FuenteCarpeta(carpeta),
                             max_fallas_seguidas=cfg.fallas_para_abrir_circuito)
    p1.ejecutar(cfg.lote_recepcion)
    c2 = construir_p2(cfg)
    job_p2.ejecutar(c2)
    resumen = []
    for sid in p1.solicitudes:
        caso = c2.kb.obtener_caso(sid)
        resumen.append({
            "solicitud_id": sid,
            "estado": caso.estado if caso else None,
            "tipo_gestion": caso.sugerencia.tipo_gestion if caso and caso.sugerencia else None,
            "confianza": caso.validacion.confianza_ajustada if caso and caso.validacion else None,
            "decision": caso.origen_decision if caso else None,
            "area": caso.asignacion.area if caso and caso.asignacion else None,
            "radicado": caso.radicacion.numero_radicado if caso and caso.radicacion else None,
        })
    return resumen


def _conciliar(cfg) -> dict:
    from radicacion.app.contenedor import construir_p2
    from radicacion.dominio.modelos import EstadoConciliacion, EstadoSolicitud, ahora, referencia_solicitud
    from radicacion.p2_analisis.conciliacion import acierto_por_campo
    from radicacion.p2_analisis.pipeline import EN_FORMULARIO

    c = construir_p2(cfg)
    for caso in c.kb.casos_por_estado(list(EN_FORMULARIO), cfg.lote_conciliacion):
        resumen = c.formulario.resumen(caso.solicitud_id)
        marca = referencia_solicitud(caso.solicitud_id)
        ya = any(marca in t for r in c.conciliacion.radicados for t in r.textos)
        if resumen and not ya and caso.conciliacion and caso.conciliacion.estado == EstadoConciliacion.PENDIENTE:
            c.conciliacion.radicar_desde_formulario(resumen["resumen"])
    momento = ahora() + timedelta(seconds=cfg.conciliacion_espera_inicial_s)
    resultado = c.conciliador.ejecutar(cfg.lote_conciliacion, momento=momento)
    acierto = acierto_por_campo(c.kb.casos_por_estado([EstadoSolicitud.RADICADA], cfg.lote_conciliacion))
    return {"conciliacion": resultado,
            "acierto_por_campo": {k: {"comparados": v.comparados, "porcentaje": v.porcentaje}
                                  for k, v in sorted(acierto.items())}}


def _cerrar_sin_radicar(cfg, a) -> dict:
    from radicacion.app.contenedor import construir_p2
    from radicacion.p2_analisis.pipeline import CierreNoPermitido

    try:
        caso = construir_p2(cfg).p2.cerrar_sin_radicar(a.solicitud_id, a.por, a.categoria)
    except CierreNoPermitido as error:
        return {"error": str(error)}
    return {"solicitud_id": caso.solicitud_id, "estado": caso.estado.value,
            "cierre": caso.cierre.model_dump(mode="json") if caso.cierre else None}


def _recalcular_huellas(cfg) -> dict:
    """La base local no guarda la huella del documento: solo aplica en GCP."""
    if cfg.ambiente == "local":
        return {"casos": 0, "detalle": "la base local no guarda huellas"}
    from radicacion.app.contenedor import construir_p2
    return {"casos": construir_p2(cfg).kb.recalcular_huellas()}


def _evaluar(cfg, a) -> int:
    from radicacion.evaluacion.informe import evaluar_conciliacion, evaluar_corpus, texto
    from radicacion.parametros import Parametros, ParametrosArchivo
    from radicacion.transversal.registro_logs import configurar_logging

    configurar_logging("WARNING")
    umbral = a.umbral if a.umbral is not None else \
        Parametros(ParametrosArchivo(cfg.dir_datos / "parametros.json")).umbral_confianza
    if a.conciliacion:
        informe = evaluar_conciliacion(cfg, umbral=umbral, tolerancia=a.tolerancia, limite=a.limite)
    else:
        informe = evaluar_corpus(Path(a.corpus) if a.corpus else None, umbral=umbral, tolerancia=a.tolerancia,
                                 proveedor_ia=a.ia, proveedor_ocr=a.ocr, base=cfg,
                                 sintetico="sintetico_escaneos" if a.escaneos else "sintetico")
    salida = Path(a.salida) if a.salida else cfg.dir_datos / "evaluacion" / "informe.json"
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.write_text(json.dumps(informe, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sys.stdout.write(texto(informe) + f"\nInforme JSON: {salida}\n")
    return 0


def _evaluar_ocr(cfg, a) -> int:
    from radicacion.evaluacion import banco_ocr
    from radicacion.evaluacion.banco_metricas import Tolerancias
    from radicacion.transversal.registro_logs import configurar_logging

    configurar_logging("WARNING")
    informe = banco_ocr.ejecutar(a.perfil, cfg, trabajadores=a.trabajadores,
                                 carpeta_documentos=Path(a.documentos) if a.documentos else None)
    linea_base = Path(a.linea_base) if a.linea_base else banco_ocr.RUTA_LINEA_BASE
    tolerancias = Tolerancias(cer=a.tolerancia_cer, campos=a.tolerancia_campos, tiempo=a.tolerancia_tiempo)
    comparacion = banco_ocr.comparar_con_linea_base(informe, linea_base, tolerancias,
                                                    estricta=a.comparacion == "estricta")
    salida = Path(a.salida) if a.salida else cfg.dir_datos / "evaluacion" / f"banco_ocr_{a.perfil}.json"
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.write_text(json.dumps({**informe, "comparacion": comparacion}, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    sys.stdout.write(banco_ocr.texto(informe, comparacion) + f"\nInforme JSON: {salida}\n")
    if a.actualizar_linea_base:
        sys.stdout.write(f"Línea base actualizada: {banco_ocr.guardar_linea_base(informe, linea_base)}\n")
        return 0
    return 1 if comparacion and comparacion["regresiones"] else 0


def _evaluar_disposicion(cfg, a) -> int:
    from radicacion.evaluacion import banco_disposicion
    from radicacion.transversal.registro_logs import configurar_logging

    configurar_logging("WARNING")
    informe = banco_disposicion.ejecutar(cfg, cantidad=a.semillas, trabajadores=a.trabajadores, filtro=a.filtro)
    salida = Path(a.salida) if a.salida else cfg.dir_datos / "evaluacion" / "banco_disposicion.json"
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.write_text(json.dumps(informe, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sys.stdout.write(banco_disposicion.texto(informe) + f"\nInforme JSON: {salida}\n")
    return 0


def _evaluar_campos(cfg, a) -> int:
    import tempfile

    from radicacion.evaluacion import banco_campos_ejecucion, banco_campos_metricas
    from radicacion.transversal.registro_logs import configurar_logging

    configurar_logging("WARNING")
    with tempfile.TemporaryDirectory(prefix="banco_campos_") as temporal:
        trabajo = Path(a.trabajo) if a.trabajo else Path(temporal)
        ejecucion = banco_campos_ejecucion.ejecutar(
            a.perfil, trabajo, base=cfg, umbral=a.umbral, proveedor_ocr=a.ocr, trabajadores=a.trabajadores,
            variantes_ia=tuple(a.ia or banco_campos_ejecucion.VARIANTES_IA),
            modos_fuente=tuple(a.fuente or banco_campos_ejecucion.MODOS_FUENTE))
    informe = banco_campos_metricas.evaluar(ejecucion)
    salida = Path(a.salida) if a.salida else cfg.dir_datos / "evaluacion" / f"banco_campos_{a.perfil}.json"
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.write_text(json.dumps(informe, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sys.stdout.write(banco_campos_metricas.texto(informe) + f"\nInforme JSON: {salida}\n")
    return 1 if informe["errados_automaticos"] else 0


def _evaluar_reales(cfg, a) -> int:
    from radicacion.evaluacion import reales, reales_diagnostico
    from radicacion.transversal.registro_logs import configurar_logging

    configurar_logging("WARNING")
    carpeta = Path(a.casos).expanduser()
    destino = carpeta / "_evaluacion"
    casos = reales.cargar_casos(carpeta, reales.leer_lista(Path(a.lista)) if a.lista else None)
    opciones = reales.Opciones(
        ia=a.ia, fuente=Path(a.fuente).expanduser() if a.fuente else None, incluir_propio=a.incluir_propio,
        antes_del_caso=a.fuente_antes_del_caso,
        umbral=a.umbral if a.umbral is not None else reales.UMBRAL_PRODUCCION,
        cache_ia=Path(a.cache_ia).expanduser() if a.cache_ia else destino / "cache_ia", trabajadores=a.trabajadores,
        reusar_lectura=a.reusar_lectura, ejemplos=Path(a.ejemplos).expanduser() if a.ejemplos else None,
        corridas_p1=a.corridas_p1, replica=_replica(cfg) if a.historial_replica else None)
    trabajo = Path(a.trabajo).expanduser() if a.trabajo else destino / "trabajo"
    resultados = reales.releer(casos, trabajo) if a.releer else reales.ejecutar(casos, trabajo, cfg, opciones)
    informe = reales_diagnostico.evaluar(resultados, a.conjunto or "", reales.fuente_cargada(opciones))
    informe["opciones"] = {"ia": a.ia, "fuente": "archivo" if a.fuente else "sintetica",
                           "incluye_registros_del_caso": a.incluir_propio,
                           "fuente_antes_del_caso": a.fuente_antes_del_caso,
                           "historial_replica": bool(a.historial_replica), "umbral": opciones.umbral,
                           "ejemplos": bool(a.ejemplos)}
    salida = Path(a.salida).expanduser() if a.salida else destino / f"informe{'_' + a.conjunto if a.conjunto else ''}.json"
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.write_text(json.dumps(informe, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    sys.stdout.write(reales_diagnostico.texto(informe) + f"\nInforme JSON (con valores de los casos): {salida}\n")
    return 0


def _replica(cfg) -> tuple[str, str, str]:
    from radicacion.app.contenedor import ConfiguracionIncompleta

    if not cfg.replica_sgdea_proyecto:
        raise ConfiguracionIncompleta("faltan parámetros: RAD_REPLICA_SGDEA_PROYECTO")
    return cfg.replica_sgdea_proyecto, cfg.replica_sgdea_dataset, cfg.proyecto_gcp or cfg.replica_sgdea_proyecto


def _cargar_ejemplos(cfg, a) -> dict:
    from radicacion.adaptadores.historico_sgdea import CANAL_MAIL, HistoricoSGDEA
    from radicacion.app.carga_ejemplos import cargar
    from radicacion.app.contenedor import ConfiguracionIncompleta, embeddings_consulta
    from radicacion.evaluacion.reales import leer_lista
    from radicacion.reglas.catalogo import cargar_catalogo

    if not cfg.replica_sgdea_proyecto or not cfg.proyecto_gcp:
        raise ConfiguracionIncompleta("faltan parámetros: RAD_REPLICA_SGDEA_PROYECTO y RAD_PROYECTO_GCP (vectores)")
    if cfg.ambiente == "local":
        from radicacion.adaptadores.ejemplos_sqlite import EjemplosSQLite
        destino = EjemplosSQLite(Path(a.destino).expanduser() if a.destino else
                                 cfg.ruta_ejemplos or cfg.dir_datos / "ejemplos.db")
    else:
        from radicacion.adaptadores.ejemplos_bigquery import EjemplosBigQuery
        if not cfg.dataset_bigquery:
            raise ConfiguracionIncompleta("faltan parámetros: RAD_DATASET_BIGQUERY")
        destino = EjemplosBigQuery(cfg.proyecto_gcp, cfg.dataset_bigquery, job="carga",
                                   max_bytes_facturados=cfg.bigquery_max_bytes)
    historico = HistoricoSGDEA(cfg.replica_sgdea_proyecto, cfg.replica_sgdea_dataset,
                               max_bytes_facturados=cfg.bigquery_max_bytes, proyecto_consultas=cfg.proyecto_gcp)
    return cargar(historico, destino, embeddings_consulta(cfg), cargar_catalogo(cfg.dir_catalogos),
                  desde=a.desde, hasta=a.hasta, excluir=leer_lista(Path(a.excluir)) if a.excluir else (),
                  excluir_usuarios=a.excluir_usuario or (), canales=a.canal or (CANAL_MAIL,))


def _cargar_reclasificaciones(cfg, a) -> dict:
    from radicacion.adaptadores.fuente_reclasificaciones import FuenteReclasificacionesSGDEA
    from radicacion.adaptadores.historico_sgdea import HistoricoSGDEA
    from radicacion.app.carga_reclasificaciones import cargar
    from radicacion.app.contenedor import ConfiguracionIncompleta, embeddings_consulta
    from radicacion.base_conocimiento.tablas import EJEMPLOS_RECLASIFICACION
    from radicacion.reglas.catalogo import cargar_catalogo

    if not cfg.replica_sgdea_proyecto or not cfg.proyecto_gcp:
        raise ConfiguracionIncompleta("faltan parámetros: RAD_REPLICA_SGDEA_PROYECTO y RAD_PROYECTO_GCP (vectores)")
    if cfg.ambiente == "local":
        from radicacion.adaptadores.ejemplos_sqlite import EjemplosSQLite
        destino = EjemplosSQLite(Path(a.destino).expanduser() if a.destino else
                                 cfg.ruta_ejemplos_reclasificacion or cfg.dir_datos / "reclasificaciones.db")
    else:
        from radicacion.adaptadores.ejemplos_bigquery import EjemplosBigQuery
        if not cfg.dataset_bigquery:
            raise ConfiguracionIncompleta("faltan parámetros: RAD_DATASET_BIGQUERY")
        destino = EjemplosBigQuery(cfg.proyecto_gcp, cfg.dataset_bigquery, job="carga",
                                   max_bytes_facturados=cfg.bigquery_max_bytes, tabla=EJEMPLOS_RECLASIFICACION)
    fuente = FuenteReclasificacionesSGDEA(cfg.replica_sgdea_proyecto, cfg.replica_sgdea_dataset,
                                          cargar_catalogo(cfg.dir_catalogos).esquema, cfg.proyecto_gcp,
                                          max_bytes_facturados=cfg.bigquery_max_bytes)
    historico = HistoricoSGDEA(cfg.replica_sgdea_proyecto, cfg.replica_sgdea_dataset,
                               max_bytes_facturados=cfg.bigquery_max_bytes, proyecto_consultas=cfg.proyecto_gcp)
    return cargar(fuente, destino, embeddings_consulta(cfg), lexico=historico.lexico_nombres(), desde=a.desde,
                  hasta=a.hasta)


def _auditoria(cfg, a) -> dict:
    """Local: la cadena completa del historial JSONL."""
    from radicacion.app.contenedor import construir_p2

    auditoria = construir_p2(cfg).auditoria
    if not hasattr(auditoria, "verificar_rango"):
        return {"integra": auditoria.verificar_integridad()}
    if a.solicitud:
        return {"integra": auditoria.verificar_integridad(a.solicitud), "solicitud_id": a.solicitud}
    hasta = a.hasta or date.today()
    desde = a.desde or hasta - timedelta(days=30)
    informe = auditoria.verificar_rango(desde, hasta)
    if a.resguardo is not None:
        resguardo = auditoria.verificar_contra_resguardo(
            a.resguardo or f"{cfg.dataset_bigquery}_resguardo",
            a.instantanea or datetime.now(timezone.utc).date(), desde, hasta)
        informe = {**informe, "integra": informe["integra"] and resguardo["integra"], "resguardo": resguardo}
    return informe


def _probar_ia(cfg) -> list[dict]:
    from radicacion.adaptadores.ia_fabrica import proveedor
    from radicacion.dominio.modelos import Fragmento, TipoDocumento
    from radicacion.p2_analisis.herramientas import HerramientasCaso
    from radicacion.p2_analisis.sugerencia import parsear
    from radicacion.transversal.resiliencia import causa_de_falla

    cfg.exigir_ia()
    fragmento = Fragmento(id="f1", solicitud_id="prueba", documento_id="d1", documento_nombre="cedula.pdf", tipo_documento=TipoDocumento.ANEXO, orden=0,
                          texto="NUMERO 1.000.234.567 APELLIDOS PRUEBA NOMBRES ANA SEXO F", pagina=1)
    instrucciones = ('Lee el documento D1 con la herramienta "leer" y responde solo con un objeto JSON: {"tipo_gestion": '
                     '"no_determinado", "subtipo": null, "confianza": 0, "justificacion": "", "evidencias_clasificacion": '
                     '[], "datos": [{"campo": "genero_afectado", "valor": "HOMBRE o MUJER", "fragmento_id": "F1", "cita": '
                     '"texto literal"}], "discrepancias": []}')
    ia, herramientas = proveedor(cfg), HerramientasCaso("prueba", [fragmento])
    resultado = {"proveedor": cfg.proveedor_ia, "modelo": getattr(ia, "modelo", None), "funciona": False}
    try:
        respuesta = parsear(ia.generar_con_herramientas(instrucciones, "¿Qué sexo indica la cédula?", herramientas),
                            [fragmento], reales=herramientas.real)
        resultado["funciona"] = bool(respuesta and any(d.valor == "MUJER" for d in respuesta.datos))
        if not resultado["funciona"]:
            resultado["causa"] = "respuesta_inutil"
    except Exception as error:
        resultado |= {"causa": causa_de_falla(error), "detalle": f"{type(error).__name__}: {error}"[:400]}
    return [resultado]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="radicacion")
    sub = p.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("procesar")
    pr.add_argument("carpeta", nargs="?", help="sin valor, RAD_DIR_ENTRADA")
    es = sub.add_parser("estado")
    es.add_argument("solicitud_id")
    sub.add_parser("bandeja")
    sub.add_parser("conciliar")
    cs = sub.add_parser("cerrar-sin-radicar", help="el radicador confirmó que no corresponde a Medicina Laboral")
    cs.add_argument("solicitud_id")
    cs.add_argument("--por", required=True, help="usuario radicador que lo confirma (queda en la auditoría)")
    cs.add_argument("--categoria", help="qué es, del catálogo no_corresponde; sin valor, la que propuso la IA")
    au = sub.add_parser("auditoria")
    au.add_argument("--solicitud", help="verifica solo los eventos de esa solicitud")
    au.add_argument("--desde", type=date.fromisoformat,
                    help="BigQuery: primer día del rango a verificar (AAAA-MM-DD); por defecto, hace 30 días")
    au.add_argument("--hasta", type=date.fromisoformat, help="BigQuery: último día del rango; por defecto, hoy")
    au.add_argument("--resguardo", nargs="?", const="", metavar="DATASET",
                    help="BigQuery: además busca los eventos de la instantánea que ya no están en la tabla; "
                         "sin valor, <dataset>_resguardo")
    au.add_argument("--instantanea", type=date.fromisoformat,
                    help="BigQuery: día (UTC) de la instantánea a comparar (AAAA-MM-DD); por defecto, la de hoy")
    sub.add_parser("recalcular-huellas")
    sub.add_parser("probar-ia", help="una consulta ficticia a la IA de RAD_PROVEEDOR_IA (costo mínimo)")
    ev = sub.add_parser("evaluar")
    ev.add_argument("corpus", nargs="?", help="carpeta con solicitudes/ y etiquetas.json; sin valor, el sintético")
    ev.add_argument("--escaneos", action="store_true",
                    help="sin corpus: el sintético de escaneos degradados (para medir el OCR con --ocr tesseract)")
    ev.add_argument("--conciliacion", action="store_true", help="evaluar los casos conciliados del ambiente")
    ev.add_argument("--umbral", type=float, help="umbral de la corrida; sin valor, el parámetro de negocio vigente")
    ev.add_argument("--tolerancia", type=float, default=0.0,
                    help="tasa máxima de radicación automática equivocada para recomendar el umbral")
    ev.add_argument("--ia", choices=PROVEEDORES_IA, default="simulado",
                    help="cualquiera distinto de simulado usa la IA real (con costo)")
    ev.add_argument("--ocr", choices=("simulado", "tesseract"), default="simulado")
    ev.add_argument("--limite", type=int, default=1000, help="casos conciliados como máximo")
    ev.add_argument("--salida", help="ruta del informe JSON")
    eo = sub.add_parser("evaluar-ocr")
    eo.add_argument("--perfil", choices=("rapido", "completo"), default="rapido")
    eo.add_argument("--trabajadores", type=int, help="documentos en paralelo; por defecto, hasta 4")
    eo.add_argument("--linea-base", help="archivo de la línea base; por defecto, el versionado en el repositorio")
    eo.add_argument("--actualizar-linea-base", action="store_true",
                    help="guarda los agregados de esta corrida como línea base del perfil")
    eo.add_argument("--documentos", help="carpeta donde dejar cada documento generado con su verdad y su lectura")
    eo.add_argument("--comparacion", choices=("estricta", "global"), default="estricta",
                    help="estricta: global, por familia y tiempos con las tolerancias dadas (solo con el mismo motor; "
                         "con otro motor pasa a global); global: totales con tolerancias amplias, sin tiempos")
    eo.add_argument("--tolerancia-cer", type=float, default=0.02, help="aumento permitido del CER medio")
    eo.add_argument("--tolerancia-campos", type=float, default=0.05,
                    help="caída permitida de la exactitud de campos críticos")
    eo.add_argument("--tolerancia-tiempo", type=float, default=0.5,
                    help="aumento permitido (proporción) de la mediana y el p95 del tiempo por página")
    eo.add_argument("--salida", help="ruta del informe JSON")
    ed = sub.add_parser("evaluar-disposicion")
    ed.add_argument("--semillas", type=int, default=2, help="variantes de cada documento sintético")
    ed.add_argument("--trabajadores", type=int, default=4, help="documentos en paralelo")
    ed.add_argument("--filtro", default="", help="solo las muestras cuyo nombre contiene este texto")
    ed.add_argument("--salida", help="ruta del informe JSON")
    ec = sub.add_parser("evaluar-campos")
    ec.add_argument("--perfil", choices=("rapido", "completo"), default="rapido")
    ec.add_argument("--umbral", type=float, help="umbral de la corrida; sin valor, el de producción (0,90)")
    ec.add_argument("--ocr", choices=("tesseract", "simulado"), default="tesseract",
                    help="simulado: lectura perfecta de los escaneos (referencia sin OCR)")
    ec.add_argument("--ia", action="append", choices=("reglas", "lectora"),
                    help="variante de la IA simulada (se puede repetir); por defecto, las dos")
    ec.add_argument("--fuente", action="append",
                    choices=("sin_vecinos", "vecinos_otro_nombre", "vecinos_mismo_apellido"),
                    help="modo de la fuente institucional (se puede repetir); por defecto, los tres")
    ec.add_argument("--trabajadores", type=int, default=1, help="solicitudes leídas en paralelo en P1")
    ec.add_argument("--trabajo", help="carpeta donde quedan el corpus, las bases y la verdad (por defecto, temporal)")
    ec.add_argument("--salida", help="ruta del informe JSON")
    er = sub.add_parser("evaluar-reales")
    er.add_argument("--casos", required=True, help="carpeta con una subcarpeta por caso (mensaje.eml y verdad.json)")
    er.add_argument("--ia", choices=("simulada", "real"), default="simulada",
                    help="real: RAD_PROVEEDOR_IA=gemini y RAD_PROYECTO_GCP (con costo; las respuestas quedan en caché)")
    er.add_argument("--fuente", help="archivo JSON o YAML de la fuente institucional local; sin valor, la sintética")
    er.add_argument("--incluir-propio", action="store_true",
                    help="no excluir de la fuente los registros que provienen solo del caso evaluado")
    er.add_argument("--fuente-antes-del-caso", action="store_true",
                    help="cada caso ve de la fuente solo lo radicado antes de su día (la fuente debe traer las fechas)")
    er.add_argument("--historial-replica", action="store_true",
                    help="correos radicados de cada entidad desde la réplica de SGDEA (RAD_REPLICA_SGDEA_PROYECTO), "
                         "solo lectura, en lugar de los del archivo de la fuente")
    er.add_argument("--lista", help="archivo con los identificadores de los casos a evaluar, uno por línea")
    er.add_argument("--conjunto", help="nombre del conjunto (va en el informe y en el nombre del archivo)")
    er.add_argument("--umbral", type=float, help="umbral de la corrida; sin valor, el de producción (0,90)")
    er.add_argument("--trabajadores", type=int, default=1, help="casos en paralelo")
    er.add_argument("--trabajo", help="carpeta de trabajo; por defecto CASOS/_evaluacion/trabajo")
    er.add_argument("--cache-ia", help="caché de respuestas de la IA real; por defecto CASOS/_evaluacion/cache_ia")
    er.add_argument("--salida", help="informe JSON; por defecto CASOS/_evaluacion/informe[_CONJUNTO].json")
    er.add_argument("--reusar-lectura", action="store_true",
                    help="toma la lectura de P1 guardada en la carpeta de trabajo (rehace solo las reglas) y corre P2")
    er.add_argument("--ejemplos", help="índice local de casos históricos para la clasificación (cargar-ejemplos)")
    er.add_argument("--corridas-p1", type=int, default=1,
                    help="corridas de P1 por caso; las siguientes releen lo cortado por tiempo, como el job en "
                         "producción (se detiene antes si ya no queda nada por releer)")
    er.add_argument("--releer", action="store_true",
                    help="no corre los casos: rehace el diagnóstico con lo guardado en la carpeta de trabajo")
    ce = sub.add_parser("cargar-ejemplos")
    ce.add_argument("--desde", type=date.fromisoformat, required=True, help="primer día de radicación (AAAA-MM-DD)")
    ce.add_argument("--hasta", type=date.fromisoformat, required=True, help="último día de radicación (AAAA-MM-DD)")
    ce.add_argument("--excluir", help="archivo con números de radicado que no entran (uno por línea); tampoco entran "
                                      "los demás radicados de sus afectados")
    ce.add_argument("--excluir-usuario", type=int, action="append",
                    help="id de usuario creador cuyos radicados no entran (p. ej. una integración); se puede repetir")
    ce.add_argument("--canal", type=int, action="append", help="canal de radicación de SGDEA; por defecto 1 (Mail)")
    ce.add_argument("--destino", help="local: archivo SQLite del índice; por defecto RAD_RUTA_EJEMPLOS o "
                                      "RAD_DIR_DATOS/ejemplos.db")
    cr = sub.add_parser("cargar-reclasificaciones")
    cr.add_argument("--desde", type=date.fromisoformat, required=True, help="primer día de respuesta (AAAA-MM-DD)")
    cr.add_argument("--hasta", type=date.fromisoformat, required=True, help="último día de respuesta (AAAA-MM-DD)")
    cr.add_argument("--destino", help="local: archivo SQLite del índice; por defecto RAD_RUTA_EJEMPLOS_RECLASIFICACION "
                                      "o RAD_DIR_DATOS/reclasificaciones.db")
    a = p.parse_args(argv)

    from radicacion.transversal.registro_logs import configurar_logging
    configurar_logging("INFO")
    cfg = cargar()

    if a.cmd == "procesar":
        _imprimir(_procesar(cfg, Path(a.carpeta) if a.carpeta else cfg.dir_entrada))
    elif a.cmd == "estado":
        from radicacion.app.contenedor import construir_p2
        caso = construir_p2(cfg).kb.obtener_caso(a.solicitud_id)
        _imprimir(caso.model_dump(mode="json") if caso else {"error": "no existe"})
    elif a.cmd == "bandeja":
        _imprimir(sorted(p.stem for p in (cfg.dir_datos / "bandeja").glob("*.json")))
    elif a.cmd == "conciliar":
        _imprimir(_conciliar(cfg))
    elif a.cmd == "cerrar-sin-radicar":
        resultado = _cerrar_sin_radicar(cfg, a)
        _imprimir(resultado)
        return 1 if "error" in resultado else 0
    elif a.cmd == "auditoria":
        informe = _auditoria(cfg, a)
        _imprimir(informe)
        return 0 if informe["integra"] else 1
    elif a.cmd == "recalcular-huellas":
        _imprimir(_recalcular_huellas(cfg))
    elif a.cmd == "probar-ia":
        resultados = _probar_ia(cfg)
        _imprimir(resultados)
        return 0 if all(r["funciona"] for r in resultados) else 1
    elif a.cmd == "evaluar":
        return _evaluar(cfg, a)
    elif a.cmd == "evaluar-ocr":
        return _evaluar_ocr(cfg, a)
    elif a.cmd == "evaluar-disposicion":
        return _evaluar_disposicion(cfg, a)
    elif a.cmd == "evaluar-campos":
        return _evaluar_campos(cfg, a)
    elif a.cmd == "evaluar-reales":
        return _evaluar_reales(cfg, a)
    elif a.cmd == "cargar-ejemplos":
        _imprimir(_cargar_ejemplos(cfg, a))
    elif a.cmd == "cargar-reclasificaciones":
        _imprimir(_cargar_reclasificaciones(cfg, a))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
