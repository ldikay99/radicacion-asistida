"""OCR simulado y determinista para desarrollo y pruebas."""
from __future__ import annotations

import hashlib
import logging
import threading
from pathlib import Path

from radicacion.config import RAIZ
from radicacion.puertos import LineaOCR, OpcionesOCR, PalabraOCR, ResultadoOCR

log = logging.getLogger(__name__)
SUFIJO_SIDECAR = ".ocr.txt"
MOTOR = "simulado"
VERSION = "1"


class OCRSimulado:
    """Implementa el puerto `OCR`. Por defecto busca sidecars en `muestras/` (carga perezosa)."""

    def __init__(self, dir_sidecars: Path | str | None = None, confianza: float = 0.95,
                 confianza_reintento: float | None = None, calidad: float | None = None) -> None:
        self._dir = Path(dir_sidecars) if dir_sidecars else RAIZ / "muestras"
        self.confianza = confianza
        self.confianza_reintento = confianza if confianza_reintento is None else confianza_reintento
        self.calidad = calidad
        self._textos: dict[str, str] = {}
        self._cargado = False
        self._lock = threading.Lock()
        self.llamadas: list[OpcionesOCR] = []

    def registrar(self, contenido: bytes, texto: str) -> None:
        with self._lock:
            self._textos[hashlib.sha256(contenido).hexdigest()] = texto

    def registrar_sidecar(self, ruta_archivo: Path | str) -> bool:
        """Registra `<ruta_archivo>.ocr.txt` para los bytes de `ruta_archivo`. Devuelve si existía."""
        ruta = Path(ruta_archivo)
        sidecar = ruta.with_name(ruta.name + SUFIJO_SIDECAR)
        if not (ruta.is_file() and sidecar.is_file()):
            return False
        self.registrar(ruta.read_bytes(), sidecar.read_text(encoding="utf-8"))
        return True

    def cargar_carpeta(self, carpeta: Path | str) -> int:
        """Registra todos los sidecars bajo `carpeta`. Devuelve cuántos registró."""
        base = Path(carpeta)
        if not base.is_dir():
            return 0
        return sum(self.registrar_sidecar(s.with_name(s.name[: -len(SUFIJO_SIDECAR)]))
                   for s in base.rglob(f"*{SUFIJO_SIDECAR}"))

    def leer_imagen(self, contenido: bytes, mime: str, opciones: OpcionesOCR | None = None) -> ResultadoOCR:
        opciones = opciones or OpcionesOCR()
        self._cargar_una_vez()
        with self._lock:
            self.llamadas.append(opciones)
            texto = self._textos.get(hashlib.sha256(contenido).hexdigest()) or self._por_clave(opciones.clave)
        if not texto:
            log.info("OCR simulado sin texto registrado para imagen %s", mime)
        confianza = self.confianza_reintento if opciones.calidad_imagen else self.confianza
        return resultado_sintetico(texto, confianza, self.calidad if opciones.calidad_imagen else None)

    def _por_clave(self, clave: str | None) -> str:
        if not clave or ":" not in clave:
            return ""
        documento, pagina = clave.rsplit(":", 1)
        paginas = self._textos.get(documento, "").split("\f")
        indice = int(pagina) - 1 if pagina.isdigit() and int(pagina) > 0 else 0
        return paginas[indice] if indice < len(paginas) else ""

    def _cargar_una_vez(self) -> None:
        if self._cargado:
            return
        self._cargado = True
        n = self.cargar_carpeta(self._dir)
        log.debug("OCR simulado: %d sidecars cargados", n)


def resultado_sintetico(texto: str, confianza: float, calidad: float | None = None) -> ResultadoOCR:
    """Resultado con una línea por renglón del texto y cajas apiladas de arriba abajo."""
    renglones = [r for r in texto.splitlines() if r.strip()]
    alto = 1 / max(len(renglones), 1)
    lineas = tuple(LineaOCR(r, confianza, (0.05, i * alto, 0.95, (i + 1) * alto)) for i, r in enumerate(renglones))
    palabras = tuple(PalabraOCR(p, confianza, linea.caja) for linea in lineas for p in linea.texto.split())
    return ResultadoOCR(texto=texto, motor=MOTOR, version=VERSION, palabras=palabras, lineas=lineas,
                        confianza_media=confianza if palabras else None, calidad=calidad)
