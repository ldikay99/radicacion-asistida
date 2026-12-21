"""Ejecución de la evaluación."""
from __future__ import annotations

import hashlib
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta
from radicacion.adaptadores.ocr_simulado import OCRSimulado, resultado_sintetico
from radicacion.config import PROVEEDORES_IA, Config
from radicacion.dominio.modelos import EstadoConciliacion, EstadoSolicitud
from radicacion.evaluacion.etiquetas import CARPETA_SOLICITUDES, Etiqueta, cargar_etiquetas, id_externo
from radicacion.evaluacion.metricas import Observacion, PaginaOCR
from radicacion.p2_analisis.conciliacion import METODO_RESPUESTA
from radicacion.parametros import Parametros, ParametrosFijos
from radicacion.puertos import OCR, OpcionesOCR, ResultadoOCR
from radicacion.transversal.observabilidad import CONTADORES, LLAMADAS_IA

SUFIJO_CONFIANZA = ".ocr.conf"
PROVEEDORES_OCR = ("simulado", "tesseract")


class OCRCorpus(OCRSimulado):
    """OCR simulado con el texto (`<anexo>.ocr.txt`) y la confianza (`<anexo>.ocr.conf`) de cada anexo del corpus."""

    def __init__(self, carpeta: Path) -> None:
        super().__init__(carpeta)
        self._confianzas: dict[str, float] = {}

    def registrar_sidecar(self, ruta_archivo: Path | str) -> bool:
        ruta = Path(ruta_archivo)
        registrado = super().registrar_sidecar(ruta)
        conf = ruta.with_name(ruta.name + SUFIJO_CONFIANZA)
        if registrado and conf.is_file():
            self._confianzas[hashlib.sha256(ruta.read_bytes()).hexdigest()] = float(conf.read_text().strip())
        return registrado

    def leer_imagen(self, contenido: bytes, mime: str, opciones: OpcionesOCR | None = None) -> ResultadoOCR:
        opciones = opciones or OpcionesOCR()
        resultado = super().leer_imagen(contenido, mime, opciones)
        documento = (opciones.clave or "").rsplit(":", 1)[0]
        confianza = self._confianzas.get(hashlib.sha256(contenido).hexdigest(), self._confianzas.get(documento))
        if confianza is None:
            return resultado
        return resultado_sintetico(resultado.texto, confianza, resultado.calidad)


@dataclass(frozen=True)
class LlamadaOCR:
    clave: str
    reintento: bool
    confianza: float | None
    segundos: float


class OCRMedido:
    """Delegado del OCR que registra cada llamada: página (`clave`), reintento, confianza y duración."""

    def __init__(self, ocr: OCR) -> None:
        self._ocr = ocr
        self._candado = threading.Lock()
        self.llamadas: list[LlamadaOCR] = []

    def leer_imagen(self, contenido: bytes, mime: str, opciones: OpcionesOCR | None = None) -> ResultadoOCR:
        opciones = opciones or OpcionesOCR()
        inicio, resultado = time.perf_counter(), None
        try:
            resultado = self._ocr.leer_imagen(contenido, mime, opciones)
            return resultado
        finally:
            llamada = LlamadaOCR(opciones.clave or "", opciones.calidad_imagen,
                                 resultado.confianza_media if resultado else None, time.perf_counter() - inicio)
            with self._candado:
                self.llamadas.append(llamada)


def paginas_ocr(llamadas: list[LlamadaOCR], archivo_por_sha: dict[str, str]) -> list[PaginaOCR]:
    """Una entrada por página (o región) leída con OCR: primera confianza."""
    por_clave: dict[str, list[LlamadaOCR]] = {}
    for llamada in llamadas:
        por_clave.setdefault(llamada.clave, []).append(llamada)
    paginas = []
    for clave, grupo in por_clave.items():
        confianzas = [g.confianza for g in grupo if g.confianza is not None]
        primera = next((g.confianza for g in grupo if not g.reintento), None)
        paginas.append(PaginaOCR(archivo_por_sha.get(clave.split(":", 1)[0]), primera,
                                 max(confianzas) if confianzas else None, any(g.reintento for g in grupo),
                                 sum(g.segundos for g in grupo)))
    return paginas


@dataclass(frozen=True)
class Ejecucion:
    pares: list[tuple[Observacion, Etiqueta]]
    p1: dict[str, int]
    p2: dict[str, dict[str, int]]
    llamadas_ia: int
    paginas_ocr: list[PaginaOCR]


def ejecutar_corpus(corpus: Path, trabajo: Path, *, umbral: float, proveedor_ia: str = "simulado",
                    proveedor_ocr: str = "simulado", base: Config | None = None) -> Ejecucion:
    """Corre P1 y luego P2 sobre `corpus/solicitudes` con una base de conocimiento nueva en `trabajo`."""
    from radicacion.adaptadores.ocr_fabrica import construir_ocr, construir_vision
    from radicacion.app import job_p2
    from radicacion.app.contenedor import construir_p1, construir_p2
    from radicacion.app.job_p1 import ProcesadorRecepcion
    from radicacion.p1_recepcion.pipeline import ProyectoRecepcion

    if proveedor_ia not in PROVEEDORES_IA or proveedor_ocr not in PROVEEDORES_OCR:
        raise ValueError("proveedor de IA u OCR no soportado en la evaluación")
    etiquetas = cargar_etiquetas(corpus)
    entrada = trabajo / "entrada"
    shutil.copytree(corpus / CARPETA_SOLICITUDES, entrada, ignore=shutil.ignore_patterns(".*"))
    lote = len(etiquetas) + 1
    cfg = (base or Config()).model_copy(update={
        "ambiente": "local", "dir_datos": trabajo / "datos", "proveedor_ia": proveedor_ia,
        "proveedor_ocr": proveedor_ocr, "aislar_lectura": False, "lote_recepcion": lote, "lote_analisis": lote,
        "lote_pendientes": lote, "lote_conciliacion": lote})
    llamadas = CONTADORES.valor(LLAMADAS_IA)

    c1 = construir_p1(cfg)
    ocr = OCRMedido(OCRCorpus(entrada) if proveedor_ocr == "simulado" else construir_ocr(cfg))
    p1 = ProyectoRecepcion(cfg, c1.kb, c1.originales, ocr, c1.auditoria, vision=construir_vision(cfg))
    fuente = FuenteCarpeta(entrada)
    resumen_p1 = ProcesadorRecepcion(p1, fuente, max_fallas_seguidas=cfg.fallas_para_abrir_circuito).ejecutar(lote)
    c2 = construir_p2(cfg, Parametros(ParametrosFijos({"umbral_confianza": umbral})))
    resumen_p2 = job_p2.ejecutar(c2)

    desenlaces = fuente.desenlaces()
    pares: list[tuple[Observacion, Etiqueta]] = []
    archivo_por_sha: dict[str, str] = {}
    for archivo, etiqueta in etiquetas.items():
        desenlace = desenlaces.get(id_externo(entrada / archivo)) or {}
        solicitud_id = desenlace.get("solicitud_id")
        caso = c2.kb.obtener_caso(solicitud_id) if solicitud_id else None
        pares.append((Observacion.desde_caso(archivo, caso), etiqueta))
        solicitud = c2.kb.obtener_solicitud(solicitud_id) if solicitud_id else None
        archivo_por_sha.update({a.sha256: archivo for a in (solicitud.anexos if solicitud else []) if a.sha256})
    return Ejecucion(pares, resumen_p1, resumen_p2, CONTADORES.valor(LLAMADAS_IA) - llamadas,
                     paginas_ocr(ocr.llamadas, archivo_por_sha))


def pares_conciliados(kb, limite: int) -> list[tuple[Observacion, Etiqueta]]:
    """Casos conciliados con valores finales leídos de SGDEA: lo sugerido frente a lo radicado."""
    pares: list[tuple[Observacion, Etiqueta]] = []
    for caso in kb.casos_por_estado([EstadoSolicitud.RADICADA], limite):
        c = caso.conciliacion
        if c is None or c.estado != EstadoConciliacion.CONCILIADA or c.metodo == METODO_RESPUESTA:
            continue
        pares.append((Observacion.desde_caso(caso.solicitud_id, caso),
                      Etiqueta(archivo=caso.solicitud_id, campos=dict(c.valores_finales))))
    return pares


def base_conocimiento(cfg: Config):
    """Base de conocimiento del ambiente configurado (solo lectura de casos)."""
    if cfg.ambiente == "local":
        from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
        from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite

        return BaseConocimientoSQLite(cfg.dir_datos / "conocimiento.db", EmbeddingsLocal())
    from radicacion.adaptadores.embeddings_vertex import EmbeddingsVertex
    from radicacion.base_conocimiento.bigquery import BaseConocimientoBigQuery

    return BaseConocimientoBigQuery(cfg.proyecto_gcp, cfg.dataset_bigquery,
                                    EmbeddingsVertex(proyecto=cfg.proyecto_gcp, ubicacion=cfg.region_gcp,
                                                     timeout_s=cfg.timeout_ia_s), job="p2",
                                    max_bytes_facturados=cfg.bigquery_max_bytes)
