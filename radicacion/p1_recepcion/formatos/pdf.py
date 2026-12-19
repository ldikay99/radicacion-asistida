"""PDF: único módulo que accede a librerías de PDF, detrás de `BackendPDF`."""
from __future__ import annotations

import ctypes
import hashlib
import io
import logging
import re
import threading
import zlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Protocol

from PIL import Image

from radicacion.p1_recepcion.formatos.base import (
    CONTENIDO_NEUTRALIZADO,
    DESBLOQUEADO,
    Aviso,
    Bloqueado,
    Contexto,
    Danado,
    DocumentoExtraido,
    Estado,
    Formato,
    PaginaExtraida,
    Protegido,
    RegionImagen,
)
from radicacion.p1_recepcion.formatos.despacho import extraer_hijo, incorporar_hijo
from radicacion.p1_recepcion.formatos.firmados import FirmasDeHijos
from radicacion.p1_recepcion.formatos.ocultos import (  # noqa: F401 - los códigos se reexportan
    TAMANO_MINIMO_VISIBLE_PT,
    TEXTO_OCULTO_CON_DATOS,
    TEXTO_OCULTO_OMITIDO,
    aviso_oculto,
    es_blanco,
)
from radicacion.p1_recepcion.ocr.metricas import UMBRALES, evaluar_texto
from radicacion.p1_recepcion.ocr.preprocesamiento import MAX_PIXELES_OCR, a_png, ampliar, enderezar

COBERTURA_DE_ESCANEO = 0.9
AMPLIACION_DE_ESCANEO = 2
PIXELES_HOJA_A_300 = 8_500_000

log = logging.getLogger(__name__)

MIME_PDF = "application/pdf"
MIN_TRAZOS_TEXTO_VECTORIAL = 50
PPP_OCR = 300
_CANDADO = threading.RLock()
_ERROR_CLAVE = 4
ESCALA_VISIBILIDAD = 1.5
_PRECISION = 64
MAX_PIXELES_VISIBILIDAD = 4_000_000
CONTRASTE_MINIMO_VISIBLE = 16
CONTRASTE_TINTA_ESCANEO, FRACCION_TINTA_ESCANEO, MIN_LETRAS_SIN_TINTA = 48, 0.02, 3

CajaPDF = tuple[float, float, float, float]


def _grises(mapa):
    import numpy as np

    pixeles = mapa.to_numpy()
    return (pixeles[..., 0] if pixeles.ndim == 3 else pixeles).astype(np.int16)


def _recortado_o_en_capa(objeto) -> bool:
    import pypdfium2.raw as pdfium_c

    recorte = pdfium_c.FPDFPageObj_GetClipPath(objeto)
    if recorte and pdfium_c.FPDFClipPath_CountPaths(recorte) > 0:
        return True
    nombre = ctypes.create_string_buffer(16)
    largo = ctypes.c_ulong()
    for k in range(pdfium_c.FPDFPageObj_CountMarks(objeto)):
        marca = pdfium_c.FPDFPageObj_GetMark(objeto, k)
        if pdfium_c.FPDFPageObjMark_GetName(marca, ctypes.cast(nombre, ctypes.POINTER(pdfium_c.FPDF_WCHAR)), 16, largo) \
                and nombre.raw[:max(largo.value - 2, 0)] == "OC".encode("utf-16-le"):
            return True
    return False


class PDFProtegido(Exception):
    ...


class PDFDanado(Exception):
    ...


@dataclass(frozen=True)
class ImagenPDF:
    caja: CajaPDF
    ancho_px: int
    alto_px: int


class PaginaPDF(Protocol):
    ancho: float
    alto: float

    def texto(self) -> str: ...
    def texto_en(self, caja: CajaPDF) -> str: ...
    def imagenes(self) -> list[ImagenPDF]: ...
    def trazos(self, maximo: int) -> int: ...
    def renderizar(self, ppp: int, max_pixeles: int) -> Image.Image: ...
    def texto_oculto(self) -> str: ...
    def ocultos(self) -> list[str]: ...


class DocumentoPDF(Protocol):
    paginas: int
    reparado: bool
    cifrado: bool
    desbloqueado: bool

    def pagina(self, indice: int) -> PaginaPDF: ...
    def cerrar(self) -> None: ...


class BackendPDF(Protocol):
    nombre: str

    def abrir(self, contenido: bytes, claves: tuple[str, ...] = ()) -> DocumentoPDF: ...


class _PaginaPdfium:
    def __init__(self, pagina) -> None:
        self._pagina = pagina
        self.ancho, self.alto = pagina.get_size()
        self._tp = None

    def _textpage(self):
        if self._tp is None:
            self._tp = self._pagina.get_textpage()
        return self._tp

    def texto(self) -> str:
        """Texto en orden de contenido; un salto doble separa bloques con espacio vertical (párrafos)."""
        with _CANDADO:
            tp = self._textpage()
            rects = [tp.get_rect(i) for i in range(tp.count_rects())]
            if not rects:
                return _limpiar(tp.get_text_range()) if tp.count_chars() else ""
            lineas: list[tuple[float, float, list[str]]] = []
            for izquierda, abajo, derecha, arriba in rects:
                trozo = _limpiar(tp.get_text_bounded(izquierda, abajo, derecha, arriba)).strip()
                if not trozo:
                    continue
                if lineas and abajo < lineas[-1][0] and arriba > lineas[-1][1]:
                    lineas[-1][2].append(trozo)
                else:
                    lineas.append((arriba, abajo, [trozo]))
        partes: list[str] = []
        for i, (arriba, abajo, trozos) in enumerate(lineas):
            if i:
                arriba_previa, abajo_previa, _ = lineas[i - 1]
                hueco = abajo_previa - arriba
                partes.append("\n\n" if hueco > 1.2 * max(arriba_previa - abajo_previa, 1.0) or hueco < -1 else "\n")
            partes.append(" ".join(trozos))
        return "".join(partes)

    def texto_en(self, caja: CajaPDF) -> str:
        x0, y0, x1, y1 = caja
        with _CANDADO:
            return _limpiar(self._textpage().get_text_bounded(x0, self.alto - y1, x1, self.alto - y0))

    def imagenes(self) -> list[ImagenPDF]:
        import pypdfium2.raw as pdfium_c

        resultado: list[ImagenPDF] = []
        with _CANDADO:
            for objeto in self._pagina.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE], max_depth=3):
                izquierda, abajo, derecha, arriba = objeto.get_bounds()
                ancho_px, alto_px = objeto.get_px_size()
                caja = (max(izquierda, 0.0), max(self.alto - arriba, 0.0),
                        min(derecha, self.ancho), min(self.alto - abajo, self.alto))
                if caja[2] > caja[0] and caja[3] > caja[1]:
                    resultado.append(ImagenPDF(caja, int(ancho_px), int(alto_px)))
        return resultado

    def trazos(self, maximo: int) -> int:
        import pypdfium2.raw as pdfium_c

        total = 0
        with _CANDADO:
            for _ in self._pagina.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_PATH], max_depth=2):
                total += 1
                if total >= maximo:
                    break
        return total

    def renderizar(self, ppp: int, max_pixeles: int) -> Image.Image:
        escala = ppp / 72
        pixeles = self.ancho * self.alto * escala * escala
        if pixeles > max_pixeles:
            escala *= (max_pixeles / pixeles) ** 0.5
        with _CANDADO:
            return self._pagina.render(scale=escala, grayscale=True).to_pil()

    def texto_oculto(self) -> str:
        return " ".join(t.strip() for t in self.ocultos())

    def ocultos(self) -> list[str]:
        import pypdfium2.raw as pdfium_c

        tramos: list[str] = []
        actual: list[str] = []
        letras: list[str] = []
        ocultas: list[bool] = []
        por_dibujo: list[tuple[int, float, float, float, float]] = []
        objetos: dict[int, object] = {}
        matriz: tuple[float, ...] | None = None
        r, g, b, a = (ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint())
        caja = (ctypes.c_double(), ctypes.c_double(), ctypes.c_double(), ctypes.c_double())
        holgada = pdfium_c.FS_RECTF()
        fondos: list[CajaPDF] | None = None
        imagenes: list[CajaPDF] | None = None
        graficos: bool | None = None
        dudosos: dict[int, bool] = {}
        capa: list[tuple[int, int, float, float, float, float, str]] = []
        palabra = 0
        with _CANDADO:
            tp = self._textpage()

            def debajo(i: int, cajas: list[CajaPDF]) -> bool:
                pdfium_c.FPDFText_GetCharBox(tp.raw, i, *caja)
                x, y = (caja[0].value + caja[1].value) / 2, (caja[2].value + caja[3].value) / 2
                return any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in cajas)

            for i in range(tp.count_chars()):
                if pdfium_c.FPDFText_IsGenerated(tp.raw, i) == 1:
                    palabra += 1
                    continue
                letra = chr(pdfium_c.FPDFText_GetUnicode(tp.raw, i))
                oculto = pdfium_c.FPDFText_GetFontSize(tp.raw, i) < TAMANO_MINIMO_VISIBLE_PT \
                    and bool(pdfium_c.FPDFText_GetLooseCharBox(tp.raw, i, holgada)) \
                    and abs(holgada.top - holgada.bottom) < 2
                objeto = pdfium_c.FPDFText_GetTextObject(tp.raw, i)
                invisible = bool(objeto) and \
                    pdfium_c.FPDFTextObj_GetTextRenderMode(objeto) == pdfium_c.FPDF_TEXTRENDERMODE_INVISIBLE
                if not oculto and invisible:
                    imagenes = self._fondos(solo_imagenes=True) if imagenes is None else imagenes
                    oculto = not debajo(i, imagenes)
                    if not oculto and not letra.isspace():
                        matriz = matriz or self._a_puntos()
                        pdfium_c.FPDFText_GetCharBox(tp.raw, i, *caja)
                        capa.append((len(letras), palabra, *(v.value for v in caja), letra))
                elif not oculto and pdfium_c.FPDFText_GetFillColor(tp.raw, i, r, g, b, a) \
                        and es_blanco(r.value, g.value, b.value):
                    fondos = self._fondos() if fondos is None else fondos
                    oculto = not debajo(i, fondos)
                if not oculto and not invisible and objeto and not letra.isspace():
                    matriz = matriz or self._a_puntos()
                    pdfium_c.FPDFText_GetCharBox(tp.raw, i, *caja)
                    izquierda, derecha, abajo, arriba = (v.value for v in caja)
                    x, y = (izquierda + derecha) / 2, (abajo + arriba) / 2
                    en_x = matriz[0] * x + matriz[2] * y + matriz[4]
                    en_y = matriz[1] * x + matriz[3] * y + matriz[5]
                    if not (-1 <= en_x <= self.ancho + 1 and -1 <= en_y <= self.alto + 1):
                        oculto = True
                    else:
                        if graficos is None:
                            graficos = self._con_graficos()
                        direccion = ctypes.addressof(objeto.contents)
                        if direccion not in dudosos:
                            dudosos[direccion] = graficos or _recortado_o_en_capa(objeto)
                        if dudosos[direccion]:
                            imagenes = self._fondos(solo_imagenes=True) if imagenes is None else imagenes
                            if not any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in imagenes):
                                objetos[direccion] = objeto
                                por_dibujo.append((len(letras), izquierda, derecha, abajo, arriba))
                if not invisible or letra.isspace():
                    palabra += 1
                letras.append(letra)
                ocultas.append(oculto)
            for posicion in self._sin_tinta(list(objetos.values()), por_dibujo, matriz):
                ocultas[posicion] = True
            for posicion in self._capa_sin_tinta(capa, matriz):
                ocultas[posicion] = True
        for letra, oculta in zip(letras, ocultas):
            if oculta:
                actual.append(letra)
            elif actual and not letra.isspace():
                tramos.append("".join(actual))
                actual = []
            elif actual:
                actual.append(letra)
        tramos.append("".join(actual))
        return [t for t in tramos if t.strip()]

    def _a_puntos(self) -> tuple[float, ...]:
        import pypdfium2.raw as pdfium_c

        x, y = ctypes.c_int(), ctypes.c_int()
        ancho, alto = max(round(self.ancho * _PRECISION), 1), max(round(self.alto * _PRECISION), 1)
        puntos = []
        for px, py in ((0.0, 0.0), (1000.0, 0.0), (0.0, 1000.0)):
            pdfium_c.FPDF_PageToDevice(self._pagina.raw, 0, 0, ancho, alto, 0, px, py, x, y)
            puntos.append((x.value / _PRECISION, y.value / _PRECISION))
        (ex, ey), (ax, ay), (cx, cy) = puntos
        return (ax - ex) / 1000, (ay - ey) / 1000, (cx - ex) / 1000, (cy - ey) / 1000, ex, ey

    def _con_graficos(self) -> bool:
        import pypdfium2.raw as pdfium_c

        relleno, trazo = ctypes.c_int(), ctypes.c_int()
        tipos = [pdfium_c.FPDF_PAGEOBJ_PATH, pdfium_c.FPDF_PAGEOBJ_SHADING]
        for objeto in self._pagina.get_objects(filter=tipos, max_depth=3):
            if objeto.type == pdfium_c.FPDF_PAGEOBJ_SHADING:
                return True
            if pdfium_c.FPDFPath_GetDrawMode(objeto.raw, relleno, trazo) and relleno.value:
                return True
        return False

    def _sin_tinta(self, objetos: list, letras: list[tuple[int, float, float, float, float]],
                   matriz: tuple[float, ...] | None) -> list[int]:
        import numpy as np
        import pypdfium2.raw as pdfium_c

        if not letras or matriz is None or not hasattr(pdfium_c, "FPDFPageObj_SetIsActive"):
            return []
        escala = min(ESCALA_VISIBILIDAD, (MAX_PIXELES_VISIBILIDAD / max(self.ancho * self.alto, 1.0)) ** 0.5)
        con = _grises(self._pagina.render(scale=escala, grayscale=True))
        try:
            for objeto in objetos:
                pdfium_c.FPDFPageObj_SetIsActive(objeto, False)
            sin = _grises(self._pagina.render(scale=escala, grayscale=True))
        finally:
            for objeto in objetos:
                pdfium_c.FPDFPageObj_SetIsActive(objeto, True)
        cambio = np.abs(con - sin) >= CONTRASTE_MINIMO_VISIBLE
        alto, ancho = cambio.shape
        suma = np.zeros((alto + 1, ancho + 1), dtype=np.int64)
        suma[1:, 1:] = cambio.cumsum(0).cumsum(1)
        cajas = np.array([c[1:] for c in letras], dtype=np.float64)
        a, b, c, d, e, f = matriz
        xs = np.stack([a * cajas[:, 0] + c * cajas[:, 3] + e, a * cajas[:, 1] + c * cajas[:, 2] + e]) * ancho / self.ancho
        ys = np.stack([b * cajas[:, 0] + d * cajas[:, 3] + f, b * cajas[:, 1] + d * cajas[:, 2] + f]) * alto / self.alto
        x0 = np.clip(np.floor(xs.min(0)).astype(int) - 1, 0, ancho)
        x1 = np.clip(np.ceil(xs.max(0)).astype(int) + 1, 0, ancho)
        y0 = np.clip(np.floor(ys.min(0)).astype(int) - 1, 0, alto)
        y1 = np.clip(np.ceil(ys.max(0)).astype(int) + 1, 0, alto)
        tinta = suma[y1, x1] - suma[y0, x1] - suma[y1, x0] + suma[y0, x0]
        return [letras[i][0] for i in np.flatnonzero(tinta == 0)]

    def _capa_sin_tinta(self, capa: list[tuple[int, int, float, float, float, float, str]],
                        matriz: tuple[float, ...] | None) -> list[int]:
        import numpy as np

        if not capa or matriz is None:
            return []
        escala = min(ESCALA_VISIBILIDAD, (MAX_PIXELES_VISIBILIDAD / max(self.ancho * self.alto, 1.0)) ** 0.5)
        grises = _grises(self._pagina.render(scale=escala, grayscale=True))
        papel = float(np.percentile(grises, 90))
        tinta = grises < papel - CONTRASTE_TINTA_ESCANEO
        alto, ancho = tinta.shape
        suma = np.zeros((alto + 1, ancho + 1), dtype=np.int64)
        suma[1:, 1:] = tinta.cumsum(0).cumsum(1)
        cajas = np.array([c[2:6] for c in capa], dtype=np.float64)
        a, b, c, d, e, f = matriz
        xs = np.stack([a * cajas[:, 0] + c * cajas[:, 3] + e, a * cajas[:, 1] + c * cajas[:, 2] + e]) * ancho / self.ancho
        ys = np.stack([b * cajas[:, 0] + d * cajas[:, 3] + f, b * cajas[:, 1] + d * cajas[:, 2] + f]) * alto / self.alto
        x0 = np.clip(np.floor(xs.min(0)).astype(int) - 1, 0, ancho)
        x1 = np.clip(np.ceil(xs.max(0)).astype(int) + 1, 0, ancho)
        y0 = np.clip(np.floor(ys.min(0)).astype(int) - 1, 0, alto)
        y1 = np.clip(np.ceil(ys.max(0)).astype(int) + 1, 0, alto)
        pixeles = (suma[y1, x1] - suma[y0, x1] - suma[y1, x0] + suma[y0, x0]).astype(np.float64)
        areas = np.maximum((x1 - x0) * (y1 - y0), 1).astype(np.float64)
        palabras = np.array([c[1] for c in capa])
        grupos = [np.flatnonzero(palabras == p) for p in np.unique(palabras)]
        sin_tinta = [pixeles[g].sum() < FRACCION_TINTA_ESCANEO * areas[g].sum() for g in grupos]
        # Una letra suelta sobre una mancha del escaneo no dice nada; una palabra sin tinta sí, y con ella las cortas
        # que la acompañan («C.C.» junto al número).
        ocultas = [s and sum(capa[i][6].isalnum() for i in g) >= MIN_LETRAS_SIN_TINTA for s, g in zip(sin_tinta, grupos)]
        cambio = True
        while cambio:
            cambio = False
            for k in range(len(grupos)):
                if sin_tinta[k] and not ocultas[k] and any(0 <= j < len(grupos) and ocultas[j] for j in (k - 1, k + 1)):
                    ocultas[k] = cambio = True
        return [capa[i][0] for g, oculta in zip(grupos, ocultas) if oculta for i in g]

    def _fondos(self, solo_imagenes: bool = False) -> list[CajaPDF]:
        """Imágenes y rellenos de color de la página (debajo de ellos un texto blanco sí se ve)."""
        import pypdfium2.raw as pdfium_c

        cajas: list[CajaPDF] = []
        r, g, b, a = (ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint())
        relleno, trazo = ctypes.c_int(), ctypes.c_int()
        tipos = [pdfium_c.FPDF_PAGEOBJ_IMAGE] + ([] if solo_imagenes else [pdfium_c.FPDF_PAGEOBJ_PATH])
        for objeto in self._pagina.get_objects(filter=tipos, max_depth=3):
            if objeto.type == pdfium_c.FPDF_PAGEOBJ_PATH:
                pdfium_c.FPDFPath_GetDrawMode(objeto.raw, relleno, trazo)
                if not relleno.value or not pdfium_c.FPDFPageObj_GetFillColor(objeto.raw, r, g, b, a) \
                        or min(r.value, g.value, b.value) > 240 or a.value < 16:
                    continue
            cajas.append(objeto.get_bounds())
        return cajas


class _DocumentoPdfium:
    def __init__(self, documento, reparado: bool, clave: str | None = None) -> None:
        import pypdfium2.raw as pdfium_c

        self._documento = documento
        self.reparado = reparado
        self.clave = clave
        self.desbloqueado = clave is not None
        self.paginas = len(documento)
        self.cifrado = pdfium_c.FPDF_GetSecurityHandlerRevision(documento.raw) != -1

    def pagina(self, indice: int) -> _PaginaPdfium:
        with _CANDADO:
            return _PaginaPdfium(self._documento[indice])

    def cerrar(self) -> None:
        with _CANDADO:
            self._documento.close()


class BackendPdfium:
    """pypdfium2 para leer; pikepdf (qpdf) para reparar lo que PDFium no abre."""

    nombre = "pypdfium2"

    def abrir(self, contenido: bytes, claves: tuple[str, ...] = ()) -> _DocumentoPdfium:
        import pypdfium2 as pdfium

        try:
            with _CANDADO:
                return _DocumentoPdfium(pdfium.PdfDocument(contenido), reparado=False)
        except pdfium.PdfiumError as e:
            if getattr(e, "err_code", None) == _ERROR_CLAVE:
                return self._probar_claves(contenido, claves)
        reparado = reparar(contenido)
        try:
            with _CANDADO:
                return _DocumentoPdfium(pdfium.PdfDocument(reparado), reparado=True)
        except pdfium.PdfiumError as e:
            raise PDFDanado("pdf_danado") from e

    @staticmethod
    def _probar_claves(contenido: bytes, claves: tuple[str, ...]) -> _DocumentoPdfium:
        import pypdfium2 as pdfium

        for clave in claves:
            try:
                with _CANDADO:
                    return _DocumentoPdfium(pdfium.PdfDocument(contenido, password=clave), reparado=False, clave=clave)
            except pdfium.PdfiumError:
                continue
        raise PDFProtegido("pdf_con_clave_usuario")


def sin_clave(contenido: bytes, claves: Iterable[str]) -> bytes:
    import pikepdf

    for clave in ("", *claves):
        try:
            with pikepdf.open(io.BytesIO(contenido), password=clave) as documento:
                if not clave:
                    return contenido
                salida = io.BytesIO()
                documento.save(salida)
                return salida.getvalue()
        except pikepdf.PasswordError:
            continue
        except pikepdf.PdfError:
            return contenido
    return contenido


def reparar(contenido: bytes) -> bytes:
    """Reescribe el PDF con qpdf (reconstruye la tabla de referencias). `PDFDanado` si no es posible."""
    import pikepdf

    try:
        with pikepdf.open(io.BytesIO(contenido)) as pdf:
            salida = io.BytesIO()
            pdf.save(salida)
            return salida.getvalue()
    except pikepdf.PasswordError as e:
        raise PDFProtegido("pdf_con_clave_usuario") from e
    except Exception as e:  # noqa: BLE001 - cualquier fallo de qpdf significa "no reparable"
        raise PDFDanado("pdf_danado") from e


_backend: BackendPDF = BackendPdfium()


def backend() -> BackendPDF:
    return _backend


@dataclass
class ArchivoEmbebido:
    nombre: str
    datos: bytes | None = None
    motivo: str = ""


def archivos_embebidos(pdf, max_objetos: int, max_archivo: int, max_total: int) -> list[ArchivoEmbebido]:
    import pikepdf

    from radicacion.seguridad.archivos import MAX_ENTRADAS_ZIP

    flujos: dict[tuple[int, int], tuple[pikepdf.Stream, str]] = {}
    for i, objeto in enumerate(pdf.objects):
        if i >= max_objetos:
            break
        try:
            if isinstance(objeto, pikepdf.Stream) and objeto.get("/Type") == pikepdf.Name.EmbeddedFile:
                flujos.setdefault(objeto.objgen, (objeto, ""))
            elif isinstance(objeto, (pikepdf.Dictionary, pikepdf.Array)):
                _especificaciones(objeto, flujos, pikepdf)
        except Exception:  # noqa: BLE001 - objeto dañado: se omite
            continue
    perdidos = _no_extraibles(pdf, flujos, max_objetos, pikepdf)
    archivos: list[ArchivoEmbebido] = []
    restante = max_total
    for indice, clave in enumerate(sorted(flujos), start=1):
        flujo, nombre = flujos[clave]
        archivo = ArchivoEmbebido(nombre or f"embebido_{indice}")
        if indice > MAX_ENTRADAS_ZIP:
            archivo.motivo = "excedido"
        else:
            archivo.datos, archivo.motivo = _decodificar(flujo, max(min(max_archivo, restante), 0), pikepdf)
            restante -= len(archivo.datos or b"")
        archivos.append(archivo)
    return archivos + [ArchivoEmbebido(nombre, motivo="danado") for nombre in perdidos]


def _especificaciones(objeto, flujos: dict, pikepdf) -> None:
    pendientes = [objeto]
    while pendientes:
        actual = pendientes.pop()
        if isinstance(actual, pikepdf.Dictionary):
            _registrar(actual, flujos, pikepdf)
            hijos = actual.values()
        else:
            hijos = list(actual)
        pendientes.extend(h for h in hijos if isinstance(h, (pikepdf.Dictionary, pikepdf.Array)) and not h.is_indirect)


def _registrar(especificacion, flujos: dict, pikepdf) -> bool:
    """Agrega los flujos de /EF de una especificación de archivo; False si declara /EF sin ningún flujo."""
    ef = especificacion.get("/EF")
    if ef is None:
        return True
    if not isinstance(ef, pikepdf.Dictionary):
        return False
    nombre = _nombre_archivo(especificacion, pikepdf)
    encontrado = False
    for valor in ef.values():
        if isinstance(valor, pikepdf.Stream):
            flujo, previo = flujos.get(valor.objgen, (valor, ""))
            flujos[valor.objgen] = (flujo, previo or nombre)
            encontrado = True
    return encontrado


def _no_extraibles(pdf, flujos: dict, max_objetos: int, pikepdf) -> list[str]:
    try:
        declarados = [(_nombre_archivo(adjunto.obj, pikepdf) or str(clave)[:200], adjunto.obj)
                      for clave, adjunto in pdf.attachments.items()]
    except Exception:  # noqa: BLE001 - árbol de nombres dañado
        return ["arbol_de_adjuntos"]
    for i, pagina in enumerate(pdf.pages):
        if i >= max_objetos:
            break
        try:
            for anotacion in pagina.obj.get("/Annots") or ():
                if anotacion.get("/Subtype") == pikepdf.Name.FileAttachment:
                    especificacion = anotacion.get("/FS")
                    if isinstance(especificacion, pikepdf.Dictionary):
                        declarados.append((_nombre_archivo(especificacion, pikepdf) or "anotacion", especificacion))
        except Exception:  # noqa: BLE001 - anotaciones dañadas de una página: se omiten
            continue
    return [nombre for nombre, especificacion in declarados if not _registrar(especificacion, flujos, pikepdf)]


def _nombre_archivo(especificacion, pikepdf) -> str:
    for clave in ("/UF", "/F"):
        valor = especificacion.get(clave)
        if isinstance(valor, pikepdf.String):
            return str(valor).replace("\\", "/").rsplit("/", 1)[-1].strip()[:200]
    return ""


def _filtros(flujo, pikepdf) -> list[str]:
    filtro = flujo.get("/Filter")
    return [str(f) for f in filtro] if isinstance(filtro, pikepdf.Array) else [str(filtro)] if filtro else []


def _decodificar(flujo, maximo: int, pikepdf) -> tuple[bytes | None, str]:
    """Bytes del archivo con tope `maximo`; solo flujos sin filtro o con FlateDecode sin parámetros."""
    filtros = _filtros(flujo, pikepdf)
    parametros = flujo.get("/DecodeParms")
    if filtros not in ([], ["/FlateDecode"]) or parametros:
        return None, "no_soportado"
    try:
        crudo = flujo.read_raw_bytes()
        datos = zlib.decompressobj().decompress(crudo, maximo + 1) if filtros else crudo
    except (zlib.error, pikepdf.PdfError):
        return None, "danado"
    return (None, "excedido") if len(datos) > maximo else (datos, "")


@dataclass
class InspeccionPDF:
    legible: bool = True
    nombres: set[str] = field(default_factory=set)
    accion_al_abrir: str = "ninguna"
    embebidos: list[ArchivoEmbebido] = field(default_factory=list)
    cifrado: bool = False
    clave_usuario: bool = False
    paginas: int | None = None
    texto_oculto: str = ""
    max_pixeles_imagen: int = 0
    enlaces: list[tuple[str, str]] = field(default_factory=list)
    bomba: bool = False
    objetos_excedidos: bool = False


def inspeccionar(contenido: bytes, max_objetos: int, max_paginas: int | None, clave: str = "", max_archivo: int = 0,
                 max_total: int = 0) -> InspeccionPDF:
    import pikepdf

    resultado = InspeccionPDF()
    try:
        pdf = pikepdf.open(io.BytesIO(contenido), password=clave)
    except pikepdf.PasswordError:
        resultado.cifrado = resultado.clave_usuario = True
        resultado.nombres = _nombres_en_bytes(contenido)
        return resultado
    except Exception:  # noqa: BLE001 - PDF que qpdf no interpreta: se revisa solo por bytes
        resultado.legible = False
        resultado.nombres = _nombres_en_bytes(contenido)
        return resultado
    with pdf:
        resultado.cifrado = pdf.is_encrypted
        resultado.paginas = len(pdf.pages)
        resultado.objetos_excedidos = len(pdf.objects) > max_objetos
        try:
            contenidos = contenidos_de_paginas(pdf, pikepdf)
        except Exception:  # noqa: BLE001 - árbol de páginas dañado: ningún flujo queda eximido por ser imagen
            contenidos = {o.objgen for o in pdf.objects if isinstance(o, pikepdf.Stream)}
        for i, objeto in enumerate(pdf.objects):
            if i >= max_objetos:
                break
            try:
                nombres = _nombres_de_objeto(objeto, pikepdf)
            except Exception:  # noqa: BLE001 - objeto dañado: se omite
                continue
            resultado.nombres |= nombres
            if not nombres.isdisjoint(_ACCIONES_CON_DESTINO):
                _destinos_de_acciones(objeto, pikepdf, resultado.enlaces, 0)
            resultado.bomba = resultado.bomba or _flujo_desproporcionado(objeto, pikepdf, contenidos)
        resultado.accion_al_abrir = _accion_al_abrir(pdf, pikepdf)
        resultado.embebidos = archivos_embebidos(pdf, max_objetos, max_archivo, max_total)
        restantes = max_objetos - len(pdf.objects)
    anteriores = _nombres_de_revisiones_anteriores(contenido, clave, restantes, pikepdf)
    resultado.nombres |= _nombres_en_bytes(contenido) if anteriores is None else anteriores
    if not resultado.bomba:
        _inspeccionar_paginas(contenido, max_paginas, resultado, clave)
    return resultado


def _nombres_de_objeto(objeto, pikepdf) -> set[str]:
    nombres: set[str] = set()
    pendientes = [objeto]
    while pendientes:
        actual = pendientes.pop()
        if isinstance(actual, pikepdf.Name):
            nombres.add(str(actual))
            continue
        if isinstance(actual, (pikepdf.Dictionary, pikepdf.Stream)):
            nombres.update(actual.keys())
            hijos = actual.values()
        elif isinstance(actual, pikepdf.Array):
            hijos = actual
        else:
            continue
        pendientes.extend(h for h in hijos if isinstance(h, pikepdf.Name)
                          or isinstance(h, (pikepdf.Dictionary, pikepdf.Array)) and not h.is_indirect)
    return nombres


_MAX_REVISIONES_PDF = 1000
_ESPACIOS_PDF = b"\x00\t\n\x0c\r "
_RE_FIN_DE_REVISION = re.compile(rb"%%EOF")


def _nombres_de_revisiones_anteriores(contenido: bytes, clave: str, restantes: int, pikepdf) -> set[str] | None:
    final = len(contenido.rstrip(_ESPACIOS_PDF))
    cortes = [m.end() for m in _RE_FIN_DE_REVISION.finditer(contenido, 0, final) if m.end() < final]
    if restantes < 0 or len(cortes) > _MAX_REVISIONES_PDF:
        return None
    nombres: set[str] = set()
    for corte in cortes:
        try:
            revision = pikepdf.open(io.BytesIO(contenido[:corte]), password=clave)
        except Exception:  # noqa: BLE001 - el corte no es una revisión legible
            continue
        with revision:
            restantes -= len(revision.objects)
            if restantes < 0:
                return None
            for objeto in revision.objects:
                try:
                    nombres |= _nombres_de_objeto(objeto, pikepdf)
                except Exception:  # noqa: BLE001 - objeto dañado: se omite
                    continue
    return nombres


_RE_NOMBRE_EN_BYTES = re.compile(rb"/([^\x00\t\n\x0c\r ()<>\[\]{}/%]*)")
_RE_ESCAPE_DE_NOMBRE = re.compile(rb"#([0-9A-Fa-f]{2})")
_RE_INICIO_DE_FLUJO = re.compile(rb"[%(]|>>[\x00\t\n\x0c\r ]{0,32}stream(?:\r\n|\r|\n)")
_RE_FIN_DE_LINEA = re.compile(rb"[\r\n]")
_RE_PARENTESIS = re.compile(rb"\\.|[()]", re.DOTALL)


def _nombres_en_bytes(contenido: bytes) -> set[str]:
    return {"/" + _RE_ESCAPE_DE_NOMBRE.sub(lambda h: bytes([int(h.group(1), 16)]), m.group(1)).decode("latin-1")
            for m in _RE_NOMBRE_EN_BYTES.finditer(_fuera_de_flujos(contenido))}


def _fuera_de_flujos(contenido: bytes) -> bytes:
    partes: list[bytes] = []
    inicio = pos = 0
    while (m := _RE_INICIO_DE_FLUJO.search(contenido, pos)) is not None:
        if m.group() == b"%":
            fin = _RE_FIN_DE_LINEA.search(contenido, m.end())
            partes.append(contenido[inicio:m.start()])
            inicio = pos = fin.start() if fin else len(contenido)
        elif m.group() == b"(":
            partes.append(contenido[inicio:m.start()] + b"()")
            inicio = pos = _fin_de_cadena(contenido, m.end())
        else:
            fin = contenido.find(b"endstream", m.end())
            if fin < 0:
                break
            partes.append(contenido[inicio:m.end()])
            inicio = pos = fin
    partes.append(contenido[inicio:])
    return b"".join(partes)


def _fin_de_cadena(contenido: bytes, pos: int) -> int:
    nivel = 1
    for m in _RE_PARENTESIS.finditer(contenido, pos):
        if m.group() == b"(":
            nivel += 1
        elif m.group() == b")":
            nivel -= 1
            if nivel == 0:
                return m.end()
    return len(contenido)


_BLOQUE_INFLADO = 256 * 1024


_ABREVIATURAS_FILTRO = {"/Fl": "/FlateDecode", "/LZW": "/LZWDecode", "/AHx": "/ASCIIHexDecode",
                        "/A85": "/ASCII85Decode", "/RL": "/RunLengthDecode", "/CCF": "/CCITTFaxDecode",
                        "/DCT": "/DCTDecode"}
_DESCOMPRESORES = frozenset({"/FlateDecode", "/LZWDecode", "/RunLengthDecode"})
_MAX_RATIO_RUNLENGTH = 64


def contenidos_de_paginas(pdf, pikepdf) -> set[tuple[int, int]]:
    """Objetos usados como `/Contents` de alguna página: PDFium los descomprime enteros sin importar su `/Subtype`."""
    ids: set[tuple[int, int]] = set()
    for pagina in pdf.pages:
        contenido = pagina.obj.get("/Contents")
        for flujo in (contenido if isinstance(contenido, pikepdf.Array) else [contenido]):
            if isinstance(flujo, pikepdf.Stream) and flujo.is_indirect:
                ids.add(flujo.objgen)
    return ids


def _flujo_desproporcionado(objeto, pikepdf, contenidos: set[tuple[int, int]] = frozenset()) -> bool:
    from radicacion.seguridad.archivos import MAX_BYTES_FLUJO_PDF, MAX_RATIO_COMPRESION, MIN_BYTES_PARA_RATIO

    if not isinstance(objeto, pikepdf.Stream):
        return False
    filtros = [_ABREVIATURAS_FILTRO.get(f, f) for f in _filtros(objeto, pikepdf)]
    if not _DESCOMPRESORES.intersection(filtros):
        return False
    if sum(f in _DESCOMPRESORES for f in filtros) > 1:
        return True
    if objeto.get("/Subtype") == pikepdf.Name.Image and _entero(objeto.get("/Width")) and \
            _entero(objeto.get("/Height")) and not (objeto.is_indirect and objeto.objgen in contenidos):
        return False
    try:
        crudo = objeto.read_raw_bytes()
        limite = min(MAX_BYTES_FLUJO_PDF, max(MAX_RATIO_COMPRESION * len(crudo), MIN_BYTES_PARA_RATIO - 1))
        for filtro in filtros:
            if filtro == "/ASCIIHexDecode":
                crudo = _ascii_hex(crudo)
            elif filtro == "/ASCII85Decode":
                crudo = _ascii85(crudo)
            elif filtro == "/FlateDecode":
                return _inflado_excede(crudo, limite)
            elif filtro == "/LZWDecode":
                parametros = objeto.get("/DecodeParms")
                temprano = _entero(parametros.get("/EarlyChange", 1)) if isinstance(parametros, pikepdf.Dictionary) \
                    else 1
                return _lzw_excede(crudo, limite, temprano)
            elif filtro == "/RunLengthDecode":
                return _MAX_RATIO_RUNLENGTH * len(crudo) > limite
            else:
                return True
    except (zlib.error, ValueError, pikepdf.PdfError):
        return False
    return False


def _entero(valor) -> int:
    try:
        return max(int(valor), 0)
    except (TypeError, ValueError):
        return 0


def _ascii_hex(datos: bytes) -> bytes:
    """ASCIIHexDecode: termina en `>`; los espacios se ignoran; un dígito final impar vale como seguido de 0."""
    texto = bytes(c for c in datos.split(b">", 1)[0] if c not in b" \t\r\n\f\x00")
    return bytes.fromhex((texto + (b"0" if len(texto) % 2 else b"")).decode("ascii"))


def _ascii85(datos: bytes) -> bytes:
    """ASCII85Decode: termina en `~>`; `<~` inicial opcional; espacios ignorados."""
    import base64

    texto = bytes(c for c in datos.split(b"~>", 1)[0] if c not in b" \t\r\n\f\x00")
    return base64.a85decode(texto.removeprefix(b"<~"))


def _lzw_excede(crudo: bytes, limite: int, temprano: int = 1) -> bool:
    """LZWDecode sin producir la salida: solo se suma el largo de la cadena de cada código (tabla de largos)."""
    largos: list[int] = [1] * 256 + [0, 0]
    ancho, bits, acumulado, total = 9, 0, 0, 0
    previo: int | None = None
    for byte in crudo:
        acumulado, bits = (acumulado << 8) | byte, bits + 8
        while bits >= ancho:
            bits -= ancho
            codigo = acumulado >> bits
            acumulado &= (1 << bits) - 1
            if codigo == 256:
                del largos[258:]
                ancho, previo = 9, None
                continue
            if codigo == 257:
                return False
            if codigo < len(largos):
                largo = largos[codigo]
            elif codigo == len(largos) and previo is not None:
                largo = largos[previo] + 1
            else:
                return False
            total += largo
            if total > limite:
                return True
            if previo is not None and len(largos) < 4096:
                largos.append(largos[previo] + 1)
            previo = codigo
            siguiente = len(largos) + temprano
            ancho = 12 if siguiente >= 2048 else 11 if siguiente >= 1024 else 10 if siguiente >= 512 else 9
    return False


def _inflado_excede(crudo: bytes, limite: int) -> bool:
    """Descomprime por bloques (entrada y salida acotadas) y corta en cuanto la salida pasa de `limite` bytes."""
    descompresor = zlib.decompressobj()
    total = 0
    for inicio in range(0, len(crudo), _BLOQUE_INFLADO):
        datos = crudo[inicio:inicio + _BLOQUE_INFLADO]
        while datos:
            total += len(descompresor.decompress(datos, _BLOQUE_INFLADO))
            if total > limite:
                return True
            datos = descompresor.unconsumed_tail
        if descompresor.eof:
            break
    return False


_ACCIONES_CON_DESTINO = {"/URI": "/URI", "/GoToR": "/F", "/GoToE": "/F", "/Launch": "/F", "/Thread": "/F",
                         "/SubmitForm": "/F", "/ImportData": "/F"}
_CLAVES_DE_ARCHIVO = ("/F", "/UF", "/DOS", "/Mac", "/Unix")
_MAX_PROFUNDIDAD_ACCION = 8


def _destinos_de_acciones(objeto, pikepdf, salida: list[tuple[str, str]], profundidad: int) -> None:
    if profundidad > _MAX_PROFUNDIDAD_ACCION:
        return
    if isinstance(objeto, pikepdf.Dictionary):
        tipo = str(objeto.get("/S", ""))
        if tipo in _ACCIONES_CON_DESTINO:
            accion = tipo.lstrip("/").lower()
            salida += [(accion, d) for d in _cadenas(objeto.get(_ACCIONES_CON_DESTINO[tipo]), pikepdf)]
            salida += [(accion, d) for d in _cadenas(objeto.get("/Win"), pikepdf)]
        hijos = list(objeto.values())
    elif isinstance(objeto, pikepdf.Array):
        hijos = list(objeto)
    else:
        return
    for hijo in hijos:
        if isinstance(hijo, (pikepdf.Dictionary, pikepdf.Array)) and not hijo.is_indirect:
            _destinos_de_acciones(hijo, pikepdf, salida, profundidad + 1)


def _cadenas(valor, pikepdf) -> list[str]:
    if isinstance(valor, pikepdf.String):
        return [str(valor)]
    if isinstance(valor, pikepdf.Dictionary):
        return [str(valor[c]) for c in _CLAVES_DE_ARCHIVO if isinstance(valor.get(c), pikepdf.String)]
    return []


def _accion_al_abrir(pdf, pikepdf) -> str:
    """/OpenAction con un destino ([página /Fit]) o /GoTo es navegación; cualquier otra acción es ejecutable."""
    try:
        accion = pdf.Root.get("/OpenAction")
    except Exception:  # noqa: BLE001
        return "accion"
    if accion is None:
        return "ninguna"
    if isinstance(accion, pikepdf.Array):
        return "navegacion"
    if isinstance(accion, pikepdf.Dictionary) and accion.get("/S") == pikepdf.Name.GoTo:
        return "navegacion"
    return "accion"


def _inspeccionar_paginas(contenido: bytes, max_paginas: int | None, resultado: InspeccionPDF, clave: str) -> None:
    try:
        documento = backend().abrir(contenido, (clave,) if clave else ())
    except (PDFProtegido, PDFDanado):
        return
    try:
        ocultos: list[str] = []
        for i in range(documento.paginas if max_paginas is None else min(documento.paginas, max_paginas)):
            try:
                pagina = documento.pagina(i)
                ocultos.append(pagina.texto_oculto())
                for imagen in pagina.imagenes():
                    resultado.max_pixeles_imagen = max(resultado.max_pixeles_imagen, imagen.ancho_px * imagen.alto_px)
            except Exception:  # noqa: BLE001 - página dañada: se omite
                continue
        resultado.texto_oculto = " ".join(t for t in ocultos if t)
    finally:
        documento.cerrar()


def extraer_pdf(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    try:
        documento = backend().abrir(contenido, ctx.claves)
    except PDFProtegido as e:
        raise Protegido(str(e)) from e
    except PDFDanado as e:
        raise Danado(str(e)) from e
    resultado = DocumentoExtraido()
    try:
        if documento.desbloqueado:
            activos = _revisar_desbloqueado(contenido, documento.clave, ctx)
            resultado.clave = documento.clave
            if ctx.inicio:
                resultado.avisos.append(Aviso(DESBLOQUEADO, "abierto con una contraseña candidata de la solicitud"))
                if activos:
                    resultado.avisos.append(Aviso(CONTENIDO_NEUTRALIZADO, ",".join(activos)))
        if documento.reparado and ctx.inicio:
            resultado.avisos.append(Aviso("pdf_reparado", "la estructura se reconstruyó al abrir"))
        limite = min(documento.paginas, ctx.cfg.max_paginas_pdf)
        resultado.total_paginas = limite
        rango = ctx.rango(limite)
        for i in rango:
            pagina, quitado = _extraer_pagina(documento.pagina(i), i + 1, ctx)
            resultado.paginas.append(pagina)
            if quitado:
                resultado.avisos.append(aviso_oculto(quitado, f"pagina {i + 1}"))
        if documento.paginas > ctx.cfg.max_paginas_pdf and len(rango) and rango.stop == limite:
            resultado.avisos.append(Aviso("paginas_truncadas", f"max_paginas_pdf={ctx.cfg.max_paginas_pdf}"))
        clave = documento.clave if documento.desbloqueado else ""
    finally:
        documento.cerrar()
    firmas_hijos = FirmasDeHijos(ctx)
    for indice, archivo in enumerate(_embebidos(contenido, clave, ctx), start=1):
        if archivo.datos is None:
            hijo = DocumentoExtraido(Estado(archivo.motivo), f"pdf_embebido_{archivo.motivo}")
        else:
            hijo = extraer_hijo(archivo.nombre, archivo.datos, ctx)
            firmas_hijos.agregar(str(indice), archivo.nombre, archivo.datos, hijo)
        incorporar_hijo(resultado, hijo, str(indice), archivo.nombre, ctx)
    resultado.avisos += firmas_hijos.avisos()
    return resultado


def _limites_embebidos(ctx: Contexto) -> tuple[int, int]:
    return ctx.cfg.tamano_maximo_anexo_mb * 1024 * 1024, ctx.cfg.tamano_maximo_total_mb * 1024 * 1024


def _embebidos(contenido: bytes, clave: str, ctx: Contexto) -> list[ArchivoEmbebido]:
    """Un PDF que qpdf no interpreta no tiene embebidos legibles (la validación ya lo marcó)."""
    import pikepdf

    from radicacion.seguridad.archivos import MAX_OBJETOS_PDF

    try:
        with pikepdf.open(io.BytesIO(contenido), password=clave) as pdf:
            return archivos_embebidos(pdf, MAX_OBJETOS_PDF, *_limites_embebidos(ctx))
    except Exception:  # noqa: BLE001 - cualquier fallo de qpdf al abrir significa "sin embebidos legibles"
        return []


_DESBLOQUEADOS: dict[tuple[str, str], tuple[str, ...]] = {}
_MAX_DESBLOQUEADOS = 32


def _revisar_desbloqueado(contenido: bytes, clave: str | None, ctx: Contexto) -> list[str]:
    """Un PDF abierto con contraseña no pasó la inspección de seguridad completa: se hace ahora."""
    from radicacion.seguridad.archivos import (
        MAX_OBJETOS_PDF,
        MAX_PAGINAS_TEXTO_OCULTO,
        codigos_bloqueantes_pdf,
        es_neutralizable,
    )

    llave = (hashlib.sha256(contenido).hexdigest(), hashlib.sha256((clave or "").encode()).hexdigest())
    codigos = _DESBLOQUEADOS.get(llave)
    if codigos is None:
        inspeccion = inspeccionar(contenido, MAX_OBJETOS_PDF, MAX_PAGINAS_TEXTO_OCULTO, clave or "",
                                  *_limites_embebidos(ctx))
        codigos = tuple(codigos_bloqueantes_pdf(inspeccion, ctx.cfg, ctx.validaciones))
        if len(_DESBLOQUEADOS) >= _MAX_DESBLOQUEADOS:
            _DESBLOQUEADOS.pop(next(iter(_DESBLOQUEADOS)))
        _DESBLOQUEADOS[llave] = codigos
    bloqueantes = [c for c in codigos if not es_neutralizable(c)]
    if bloqueantes:
        raise Bloqueado(",".join(bloqueantes))
    return [c for c in codigos if es_neutralizable(c)]


def _pixeles_para_leer(imagenes: list[ImagenPDF], area: float) -> int:
    """Una página que es un escaneo no se amplía mucho más allá de la resolución del escaneo: no gana lectura."""
    escaneo = max(imagenes, key=lambda i: _area(i.caja), default=None)
    if escaneo is None or _area(escaneo.caja) / area < COBERTURA_DE_ESCANEO or not escaneo.ancho_px:
        return MAX_PIXELES_OCR
    propios = escaneo.ancho_px * escaneo.alto_px * area / _area(escaneo.caja)
    return int(min(MAX_PIXELES_OCR, max(PIXELES_HOJA_A_300, AMPLIACION_DE_ESCANEO ** 2 * propios)))


def _extraer_pagina(pagina: PaginaPDF, numero: int, ctx: Contexto) -> tuple[PaginaExtraida, str]:
    texto, quitado = sin_ocultos(pagina.texto(), pagina.ocultos())
    area = max(pagina.ancho * pagina.alto, 1.0)
    problema = evaluar_texto(texto)
    imagenes = pagina.imagenes()
    sin_texto = [i for i in imagenes if _area(i.caja) / area >= UMBRALES.cobertura_region[0]
                 and not pagina.texto_en(i.caja).strip()] if problema is None else []
    minimo, maximo = UMBRALES.cobertura_region
    mixta = any(_area(i.caja) / area > maximo for i in sin_texto)
    regiones = [] if mixta else sorted((i for i in sin_texto if minimo <= _area(i.caja) / area <= maximo),
                                       key=lambda i: _area(i.caja), reverse=True)[:UMBRALES.max_regiones_imagen]
    requiere_ocr = mixta or (problema is not None and (
        bool(imagenes) or problema != "texto_insuficiente"
        or (not texto.strip() and pagina.trazos(MIN_TRAZOS_TEXTO_VECTORIAL) >= MIN_TRAZOS_TEXTO_VECTORIAL)))
    render = pagina.renderizar(PPP_OCR, _pixeles_para_leer(imagenes, area)) if requiere_ocr or regiones else None
    extraida = PaginaExtraida(numero, texto, a_png(enderezar(render)) if requiere_ocr else None,
                              "image/png" if requiere_ocr else None, mixta, ctx.clave(numero))
    for imagen in regiones:
        extraida.regiones.append(_region(render, imagen, pagina))
    return extraida, quitado


def sin_ocultos(texto: str, ocultos: list[str]) -> tuple[str, str]:
    """El texto que una persona no ve no es dato; un tramo intercalado con otro texto se quita por partes."""
    quitados: list[str] = []
    desde = 0
    for tramo in ocultos:
        letras = [c for c in _limpiar(tramo) if not c.isspace()]
        while letras:
            largo, m = _parte_mas_larga(texto, letras, desde)
            if m is None:
                break
            quitados.append(m.group(0))
            texto = texto[:m.start()] + " " + texto[m.end():]
            desde = m.start() + 1
            letras = letras[largo:]
    return texto, " ".join(quitados)


_MIN_PARTE_OCULTA = 4


def _parte_mas_larga(texto: str, letras: list[str], desde: int) -> tuple[int, re.Match | None]:
    """El tramo entero (después del anterior); si la página lo parte, su comienzo más largo de al menos 4 letras."""
    def buscar(n: int, en_todo: bool) -> re.Match | None:
        patron = re.compile(r"\s*".join(map(re.escape, letras[:n])))
        return patron.search(texto, desde) or (patron.search(texto) if en_todo else None)

    completo = buscar(len(letras), len(letras) >= _MIN_PARTE_OCULTA)
    if completo is not None or len(letras) <= _MIN_PARTE_OCULTA:
        return len(letras), completo
    bajo, alto = 0, len(letras) - 1
    while bajo < alto:
        medio = (bajo + alto + 1) // 2
        bajo, alto = (medio, alto) if buscar(medio, True) else (bajo, medio - 1)
    return (bajo, buscar(bajo, True)) if bajo >= _MIN_PARTE_OCULTA else (0, None)


def _area(caja: CajaPDF) -> float:
    return max(caja[2] - caja[0], 0.0) * max(caja[3] - caja[1], 0.0)


def _region(render: Image.Image, imagen: ImagenPDF, pagina: PaginaPDF) -> RegionImagen:
    x0, y0, x1, y1 = imagen.caja
    caja = (x0 / pagina.ancho, y0 / pagina.alto, x1 / pagina.ancho, y1 / pagina.alto)
    recorte = render.crop((int(caja[0] * render.width), int(caja[1] * render.height),
                           int(caja[2] * render.width) + 1, int(caja[3] * render.height) + 1))
    ppp_efectivo = min(imagen.ancho_px / max((x1 - x0) / 72, 1e-6), imagen.alto_px / max((y1 - y0) / 72, 1e-6))
    return RegionImagen(a_png(ampliar(recorte)), "image/png", caja, ppp_efectivo <= UMBRALES.ppp_baja_resolucion)


def _limpiar(texto: str) -> str:
    return texto.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "").replace("￾", "").replace("\x02", "-")


FORMATOS = (Formato("pdf", frozenset({MIME_PDF}), extraer_pdf, paginado=True, por_bloques=True),)
