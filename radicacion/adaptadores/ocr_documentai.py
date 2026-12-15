"""Document AI Enterprise Document OCR como puerto `OCR`."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from radicacion.p1_recepcion.ocr.metricas import confianza_media
from radicacion.puertos import LineaOCR, OpcionesOCR, PalabraOCR, ResultadoOCR
from radicacion.transversal.resiliencia import reintentar

log = logging.getLogger(__name__)
MAX_PIXELES = 40_000_000
_CAMPOS = ["text", "pages.pageNumber", "pages.tokens", "pages.lines", "pages.imageQualityScores",
           "pages.detectedLanguages"]


class OCRDocumentAI:
    motor = "documentai"

    def __init__(self, proyecto: str, procesador: str, region: str = "us",
                 version: str = "pretrained-ocr-v2.1-2024-08-07", timeout_s: float = 60.0, intentos: int = 3,
                 cliente: Any = None, transitorias: tuple[type[BaseException], ...] | None = None,
                 dormir: Callable[[float], None] | None = None) -> None:
        if region not in ("us", "eu"):
            raise ValueError("Document AI: la región debe ser 'us' o 'eu'")
        self.version = version
        self._nombre = (f"projects/{proyecto}/locations/{region}/processors/{procesador}"
                        f"/processorVersions/{version}")
        self._region = region
        self._timeout = timeout_s
        self._intentos = intentos
        self._cliente = cliente
        self._transitorias = transitorias
        self._dormir = dormir

    def leer_imagen(self, contenido: bytes, mime: str, opciones: OpcionesOCR | None = None) -> ResultadoOCR:
        opciones = opciones or OpcionesOCR()
        contenido, mime = _limitar_pixeles(contenido, mime)
        solicitud = {
            "name": self._nombre,
            "raw_document": {"content": contenido, "mime_type": mime},
            "process_options": {"ocr_config": {
                "hints": {"language_hints": [opciones.idioma]},
                "enable_image_quality_scores": opciones.calidad_imagen,
                "enable_native_pdf_parsing": mime == "application/pdf",
            }},
            "field_mask": {"paths": _CAMPOS},
        }
        extra = {"dormir": self._dormir} if self._dormir else {}
        respuesta = reintentar(lambda: self._obtener_cliente().process_document(request=solicitud,
                                                                                timeout=self._timeout),
                               intentos=self._intentos, excepciones=self._errores_transitorios(), **extra)
        return convertir(respuesta.document, self.version)

    def _obtener_cliente(self) -> Any:
        if self._cliente is None:
            from google.api_core.client_options import ClientOptions
            from google.cloud import documentai

            self._cliente = documentai.DocumentProcessorServiceClient(
                client_options=ClientOptions(api_endpoint=f"{self._region}-documentai.googleapis.com"))
        return self._cliente

    def _errores_transitorios(self) -> tuple[type[BaseException], ...]:
        if self._transitorias is None:
            from google.api_core import exceptions

            self._transitorias = (exceptions.TooManyRequests, exceptions.InternalServerError,
                                  exceptions.ServiceUnavailable, exceptions.DeadlineExceeded)
        return self._transitorias


def _limitar_pixeles(contenido: bytes, mime: str) -> tuple[bytes, str]:
    if not mime.startswith("image/"):
        return contenido, mime
    from radicacion.p1_recepcion.ocr.preprocesamiento import a_png, abrir, normalizar

    imagen = abrir(contenido)
    if imagen.width * imagen.height <= MAX_PIXELES:
        return contenido, mime
    return a_png(normalizar(imagen)), "image/png"


def _texto(documento: Any, layout: Any) -> str:
    segmentos = getattr(getattr(layout, "text_anchor", None), "text_segments", None) or []
    return "".join(documento.text[int(getattr(s, "start_index", 0) or 0):int(s.end_index)] for s in segmentos)


def _caja(layout: Any):
    vertices = getattr(getattr(layout, "bounding_poly", None), "normalized_vertices", None) or []
    if not vertices:
        return None
    xs, ys = [v.x for v in vertices], [v.y for v in vertices]
    return min(xs), min(ys), max(xs), max(ys)


def convertir(documento: Any, version: str) -> ResultadoOCR:
    palabras: list[PalabraOCR] = []
    lineas: list[LineaOCR] = []
    calidad, defectos, idioma = None, {}, None
    for pagina in documento.pages:
        for token in pagina.tokens:
            texto = _texto(documento, token.layout).strip()
            if texto:
                palabras.append(PalabraOCR(texto, float(token.layout.confidence), _caja(token.layout)))
        for linea in pagina.lines:
            lineas.append(LineaOCR(_texto(documento, linea.layout).strip(), float(linea.layout.confidence),
                                   _caja(linea.layout)))
        puntajes = getattr(pagina, "image_quality_scores", None)
        if puntajes is not None and getattr(puntajes, "quality_score", None) is not None:
            calidad = float(puntajes.quality_score)
            defectos = {d.type_.removeprefix("quality/defect_"): float(d.confidence)
                        for d in puntajes.detected_defects}
        if getattr(pagina, "detected_languages", None):
            idioma = pagina.detected_languages[0].language_code
    return ResultadoOCR(texto=documento.text, motor=OCRDocumentAI.motor, version=version, palabras=tuple(palabras),
                        lineas=tuple(lineas), confianza_media=confianza_media(palabras), calidad=calidad,
                        defectos=defectos, idioma=idioma)


def construir_desde_config(cfg) -> OCRDocumentAI:
    if not (cfg.proyecto_gcp and cfg.documentai_procesador):
        raise ValueError("Document AI requiere RAD_PROYECTO_GCP y RAD_DOCUMENTAI_PROCESADOR")
    return OCRDocumentAI(cfg.proyecto_gcp, cfg.documentai_procesador, cfg.documentai_region, cfg.documentai_version,
                         cfg.timeout_ocr_s)
