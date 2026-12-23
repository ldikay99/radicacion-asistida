"""OCR local y gratuito con Tesseract 5 (Apache-2.0) vía `pytesseract` (Apache-2.0)."""
from __future__ import annotations

import logging
import os
import tempfile
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from radicacion.p1_recepcion.ocr.metricas import confianza_media
from radicacion.puertos import LineaOCR, OpcionesOCR, PalabraOCR, ResultadoOCR

log = logging.getLogger(__name__)
_EXTENSIONES = {"image/png": ".png", "image/jpeg": ".jpg", "image/tiff": ".tif", "image/bmp": ".bmp",
                "image/gif": ".gif", "image/webp": ".webp"}

CONFIANZA_PARA_GIRO = 0.60
MEJORA_POR_GIRO = 0.15
LADO_PARA_COMPARAR_GIROS = 1600
MIN_PALABRAS_GIRO = 5  # una imagen sin texto girada da basura con confianza
MIN_LETRAS_PALABRA = 3
CONFIANZA_LEGIBLE = 0.6
# Tesseract lee en columnas la página girada 90° a la derecha: sus palabras salen más altas que anchas.
ALTO_PALABRA_VERTICAL = 1.5
FRACCION_VERTICAL = 0.6
GIRO_DE_LO_VERTICAL = 270
ALTO_FRANJA = 0.35
MIN_TIEMPO_S = 1.0
PPP_DECLARADO = 200
PSM = {"pagina": 3, "bloque": 6, "linea": 7, "palabra": 8, "disperso": 11}

Ejecutor = Callable[[str, str, str, float], dict[str, list[Any]]]


def _pytesseract() -> Any:
    import pytesseract

    from radicacion.p1_recepcion.formatos.aislamiento import entorno_limpio

    # pytesseract le pasa a Tesseract este entorno: el del proceso principal lleva las credenciales.
    pytesseract.pytesseract.environ = entorno_limpio()
    return pytesseract


def _ejecutor_pytesseract(ruta: str, idioma: str, configuracion: str, timeout: float) -> dict[str, list[Any]]:
    pytesseract = _pytesseract()
    return pytesseract.image_to_data(ruta, lang=idioma, config=configuracion, timeout=timeout,
                                     output_type=pytesseract.Output.DICT)


class OCRTesseract:
    motor = "tesseract"

    def __init__(self, ruta_binario: str | None = None, idioma: str = "spa", timeout_s: float = 60.0,
                 ppp: int = PPP_DECLARADO, ejecutor: Ejecutor | None = None, version: str | None = None) -> None:
        self._idioma = idioma
        self._timeout = timeout_s
        self._ppp = ppp
        self._ejecutor = ejecutor or _ejecutor_pytesseract
        self._version = version
        # Con varias páginas en paralelo, cada Tesseract con todos los núcleos (OpenMP) se estorban entre sí.
        os.environ.setdefault("OMP_THREAD_LIMIT", "1")
        if ruta_binario:
            import pytesseract

            pytesseract.pytesseract.tesseract_cmd = ruta_binario

    @property
    def version(self) -> str:
        if self._version is None:
            try:
                self._version = str(_pytesseract().get_tesseract_version())
            except Exception:  # noqa: BLE001 - binario ausente: la versión queda vacía, la llamada fallará
                self._version = ""
        return self._version

    def leer_imagen(self, contenido: bytes, mime: str, opciones: OpcionesOCR | None = None) -> ResultadoOCR:
        """La lectura y la búsqueda del giro comparten un mismo plazo."""
        opciones = opciones or OpcionesOCR()
        tiempo = self._timeout if opciones.tiempo_maximo_s is None else min(self._timeout, opciones.tiempo_maximo_s)
        limite = time.monotonic() + max(tiempo, MIN_TIEMPO_S)
        configuracion = self._configuracion(opciones)
        descriptor, ruta = tempfile.mkstemp(suffix=_EXTENSIONES.get(mime, ".png"))
        try:
            with os.fdopen(descriptor, "wb") as archivo:
                archivo.write(contenido)
            tamano = _dimensiones(ruta)
            if opciones.modo == "pagina" and opciones.buscar_giro and opciones.quiza_de_cabeza \
                    and self._de_cabeza(ruta, configuracion, limite, tamano):
                girado = self._leer_girado(ruta, configuracion, limite, 180)
                if girado is not None:
                    return girado
            resultado = self._leer(ruta, configuracion, _restante(limite))
            dudosa = (resultado.confianza_media or 0) < CONFIANZA_PARA_GIRO or _sentido(resultado, *tamano)[0]
            if opciones.modo == "pagina" and opciones.buscar_giro and dudosa \
                    and limite - time.monotonic() >= MIN_TIEMPO_S:
                resultado = self._mejor_giro(ruta, configuracion, limite, resultado, tamano)
        finally:
            os.unlink(ruta)
        return resultado

    def _configuracion(self, opciones: OpcionesOCR) -> str:
        partes = [f"--oem 1 --psm {PSM.get(opciones.modo, 3)} --dpi {self._ppp}"]
        if opciones.caracteres:
            partes.append(f"-c tessedit_char_whitelist={''.join(c for c in opciones.caracteres if not c.isspace())}")
        return " ".join(partes)

    def _leer(self, ruta: str, configuracion: str, tiempo: float) -> ResultadoOCR:
        datos = self._ejecutor(ruta, self._idioma, configuracion, tiempo)
        ancho, alto = _dimensiones(ruta)
        return convertir(datos, ancho, alto, self.version, self._idioma)

    def _de_cabeza(self, ruta: str, configuracion: str, limite: float, tamano: tuple[int, int]) -> bool:
        """Lee en los dos sentidos una franja del centro: evita la lectura completa de una página al revés."""
        from PIL import Image

        ancho, alto = tamano
        margen = int(alto * (1 - ALTO_FRANJA) / 2)
        notas = []
        try:
            with Image.open(ruta) as imagen:
                franja = imagen.convert("L").crop((0, margen, ancho, alto - margen))
            franja.thumbnail((LADO_PARA_COMPARAR_GIROS, LADO_PARA_COMPARAR_GIROS))
            for giro in (0, 180):
                descriptor, copia = tempfile.mkstemp(suffix=".png")
                os.close(descriptor)
                try:
                    franja.rotate(giro).save(copia, "PNG")
                    notas.append(_sentido(self._leer(copia, configuracion, _restante(limite)), *franja.size)[1])
                finally:
                    os.unlink(copia)
        except Exception as e:  # noqa: BLE001 - la comparación es una ayuda: sin ella se lee como viene
            log.info("Comparación de sentidos sin resultado (%s)", type(e).__name__)
            return False
        return notas[1] >= max(notas[0] + MEJORA_POR_GIRO, CONFIANZA_PARA_GIRO)

    def _mejor_giro(self, ruta: str, configuracion: str, limite: float, actual: ResultadoOCR,
                    tamano: tuple[int, int]) -> ResultadoOCR:
        """Lee derecha y de cabeza una copia reducida; solo el giro que gana con claridad se lee completo."""
        from PIL import Image

        reducidas: dict[int, str] = {}
        notas: dict[int, float] = {}
        try:
            with Image.open(ruta) as imagen:
                copia = imagen.copy()
            copia.thumbnail((LADO_PARA_COMPARAR_GIROS, LADO_PARA_COMPARAR_GIROS))
            for giro in (0, 180):
                descriptor, reducidas[giro] = tempfile.mkstemp(suffix=".png")
                os.close(descriptor)
                copia.rotate(-giro, expand=True).save(reducidas[giro], "PNG")
            for giro, reducida in reducidas.items():
                vertical, nota = _sentido(self._leer(reducida, configuracion, _restante(limite)),
                                          *_dimensiones(reducida))
                sentido = (giro + (GIRO_DE_LO_VERTICAL if vertical else 0)) % 360
                notas[sentido] = max(nota, notas.get(sentido, 0.0))
        except Exception as e:  # noqa: BLE001 - la comparación es una ayuda: sin ella queda la primera lectura
            log.info("Comparación de giros sin resultado (%s)", type(e).__name__)
            return actual
        finally:
            for reducida in reducidas.values():
                os.unlink(reducida)
        mejor = max(notas, key=lambda g: notas[g], default=0)
        if mejor == 0 or notas[mejor] < notas.get(0, 0.0) + MEJORA_POR_GIRO:
            return actual
        girado = self._leer_girado(ruta, configuracion, limite, mejor)
        if girado is None:
            return actual
        tamano_girado = tamano[::-1] if mejor % 180 else tamano
        return girado if _legibles(girado, *tamano_girado) > _legibles(actual, *tamano) else actual

    def _leer_girado(self, ruta: str, configuracion: str, limite: float, rotacion: int) -> ResultadoOCR | None:
        from PIL import Image

        descriptor, rotada = tempfile.mkstemp(suffix=".png")
        os.close(descriptor)
        try:
            with Image.open(ruta) as imagen:
                imagen.rotate(-rotacion, expand=True).save(rotada, "PNG")
            if limite - time.monotonic() < MIN_TIEMPO_S:
                return None
            return replace(self._leer(rotada, configuracion, _restante(limite)), giro=rotacion)
        finally:
            os.unlink(rotada)


def _palabras(resultado: ResultadoOCR, ancho: int, alto: int) -> tuple[list[PalabraOCR], list[PalabraOCR]]:
    """Palabras de al menos `MIN_LETRAS_PALABRA` caracteres: (horizontales, verticales)."""
    horizontales: list[PalabraOCR] = []
    verticales: list[PalabraOCR] = []
    for palabra in resultado.palabras:
        if len(palabra.texto) < MIN_LETRAS_PALABRA or palabra.caja is None:
            continue
        x0, y0, x1, y1 = palabra.caja
        alta = (y1 - y0) * alto > ALTO_PALABRA_VERTICAL * (x1 - x0) * ancho
        (verticales if alta else horizontales).append(palabra)
    return horizontales, verticales


def _sentido(resultado: ResultadoOCR, ancho: int, alto: int) -> tuple[bool, float]:
    """(se lee en columnas, nota de la lectura): sin `MIN_PALABRAS_GIRO` palabras la nota es 0."""
    horizontales, verticales = _palabras(resultado, ancho, alto)
    total = len(horizontales) + len(verticales)
    if len(resultado.palabras) < MIN_PALABRAS_GIRO or total < MIN_PALABRAS_GIRO:
        return False, 0.0
    if len(verticales) >= FRACCION_VERTICAL * total:
        return True, confianza_media(verticales) or 0.0
    return False, resultado.confianza_media or 0.0


def _legibles(resultado: ResultadoOCR, ancho: int, alto: int) -> int:
    return sum(1 for p in _palabras(resultado, ancho, alto)[0] if p.confianza >= CONFIANZA_LEGIBLE)


def _restante(limite: float) -> float:
    return max(limite - time.monotonic(), MIN_TIEMPO_S)


def _dimensiones(ruta: str) -> tuple[int, int]:
    from PIL import Image

    try:
        with Image.open(ruta) as imagen:
            return imagen.size
    except Exception:  # noqa: BLE001 - sin dimensiones no hay cajas normalizadas
        return 0, 0


def convertir(datos: dict[str, list[Any]], ancho: int, alto: int, version: str, idioma: str) -> ResultadoOCR:
    """Salida de `image_to_data` a `ResultadoOCR` (palabras, líneas y párrafos en orden)."""
    lineas: dict[tuple[int, int, int], list[PalabraOCR]] = {}
    for i, texto in enumerate(datos.get("text", [])):
        texto = str(texto).strip()
        confianza = float(datos["conf"][i])
        if not texto or confianza < 0:
            continue
        caja = None
        if ancho and alto:
            x, y, w, h = (int(datos[k][i]) for k in ("left", "top", "width", "height"))
            caja = (x / ancho, y / alto, (x + w) / ancho, (y + h) / alto)
        clave = (int(datos["block_num"][i]), int(datos["par_num"][i]), int(datos["line_num"][i]))
        lineas.setdefault(clave, []).append(PalabraOCR(texto, confianza / 100, caja))
    resultado_lineas: list[LineaOCR] = []
    partes: list[str] = []
    parrafo_previo: tuple[int, int] | None = None
    for (bloque, parrafo, _), palabras in lineas.items():
        texto_linea = " ".join(p.texto for p in palabras)
        cajas = [p.caja for p in palabras if p.caja]
        caja = (min(c[0] for c in cajas), min(c[1] for c in cajas), max(c[2] for c in cajas),
                max(c[3] for c in cajas)) if cajas else None
        resultado_lineas.append(LineaOCR(texto_linea, confianza_media(palabras) or 0.0, caja))
        if parrafo_previo is not None:
            partes.append("\n\n" if (bloque, parrafo) != parrafo_previo else "\n")
        partes.append(texto_linea)
        parrafo_previo = (bloque, parrafo)
    palabras = tuple(p for grupo in lineas.values() for p in grupo)
    return ResultadoOCR(texto="".join(partes), motor=OCRTesseract.motor, version=version, palabras=palabras,
                        lineas=tuple(resultado_lineas), confianza_media=confianza_media(palabras), idioma=idioma,
                        tamano=(ancho, alto) if ancho and alto else None)
