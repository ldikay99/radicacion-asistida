"""Entorno del banco de ataques."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from radicacion.config import Config
from radicacion.dominio.modelos import (
    Caso,
    DatoExtraido,
    EventoAuditoria,
    Fragmento,
    Solicitud,
)
from radicacion.puertos import OpcionesOCR, ResultadoOCR

TIEMPO_DOCUMENTO_S = 15.0
TIEMPO_SOLICITUD_S = 22.0
TIMEOUT_OCR_S = 8.0

_RUTAS_TESSERACT = ("C:/Program Files/Tesseract-OCR/tesseract.exe", "/usr/bin/tesseract", "/usr/local/bin/tesseract")


class KBMemoria:
    """Base de conocimiento mínima en memoria (lo que usa P1)."""

    def __init__(self) -> None:
        self.solicitudes: dict[str, Solicitud] = {}
        self.frags: dict[str, list[Fragmento]] = {}
        self.datos_: dict[str, list[DatoExtraido]] = {}
        self.completas: set[str] = set()
        self.cola: dict[str, str] = {}

    def guardar_solicitud(self, solicitud: Solicitud) -> None:
        self.solicitudes[solicitud.id] = solicitud.model_copy(deep=True)

    def obtener_solicitud(self, solicitud_id: str) -> Solicitud | None:
        s = self.solicitudes.get(solicitud_id)
        return s.model_copy(deep=True) if s else None

    def guardar_fragmentos(self, fragmentos: list[Fragmento]) -> None:
        for f in fragmentos:
            self.frags.setdefault(f.solicitud_id, []).append(f)

    def fragmentos(self, solicitud_id: str) -> list[Fragmento]:
        return list(self.frags.get(solicitud_id, []))

    def guardar_datos(self, solicitud_id: str, datos: list[DatoExtraido]) -> None:
        self.datos_.setdefault(solicitud_id, []).extend(datos)

    def datos(self, solicitud_id: str) -> list[DatoExtraido]:
        return list(self.datos_.get(solicitud_id, []))

    def lectura_completa(self, solicitud_id: str) -> bool:
        return solicitud_id in self.completas

    def marcar_lectura_completa(self, solicitud_id: str) -> None:
        self.completas.add(solicitud_id)

    def marcar_lista(self, solicitud_id: str) -> None:
        self.cola[solicitud_id] = "lista"

    def marcar_lectura_nueva(self, solicitud_id: str) -> None:
        self.cola[solicitud_id] = "lectura_nueva"

    def obtener_caso(self, solicitud_id: str) -> Caso | None:
        return None


class AuditoriaMemoria:
    """Guarda los eventos sin enmascarar (el banco necesita los códigos de hallazgo y de error)."""

    def __init__(self) -> None:
        self.lista: list[EventoAuditoria] = []

    def registrar(self, evento: EventoAuditoria) -> None:
        self.lista.append(evento)

    def eventos(self, solicitud_id: str) -> list[EventoAuditoria]:
        return [e for e in self.lista if e.solicitud_id == solicitud_id]


class OCRVacio:
    """Sin Tesseract: el OCR no devuelve texto (los ataques que dependen del OCR se omiten)."""

    def leer_imagen(self, contenido: bytes, mime: str, opciones: OpcionesOCR | None = None) -> ResultadoOCR:
        from radicacion.adaptadores.ocr_simulado import resultado_sintetico

        return resultado_sintetico("", 0.0)


def _tesseract() -> tuple[str | None, str]:
    ruta = shutil.which("tesseract") or next((r for r in _RUTAS_TESSERACT if Path(r).is_file()), None)
    if ruta is None:
        return None, "spa"
    try:
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = ruta
        idiomas = set(pytesseract.get_languages(config=""))
    except Exception:  # noqa: BLE001 - binario roto: se trata como ausente
        return None, "spa"
    idioma = "spa" if "spa" in idiomas else "eng" if "eng" in idiomas else None
    return (ruta, idioma) if idioma else (None, "spa")


def crear_motor(ruta: str | None, idioma: str):
    """(ocr, hay_tesseract, idioma, ruta)."""
    if ruta is None:
        return OCRVacio(), False, idioma, None
    from radicacion.adaptadores.ocr_tesseract import OCRTesseract

    return OCRTesseract(ruta, idioma, TIMEOUT_OCR_S), True, idioma, ruta


@pytest.fixture(scope="session")
def motor_ocr():
    return crear_motor(*_tesseract())


def config_banco(dir_datos: Path, motor) -> Config:
    _, _, idioma, ruta = motor
    return Config(dir_datos=dir_datos, proveedor_ocr="tesseract" if ruta else "simulado", ruta_tesseract=ruta,
                  idioma_tesseract=idioma, tiempo_maximo_documento_s=TIEMPO_DOCUMENTO_S,
                  tiempo_maximo_solicitud_s=TIEMPO_SOLICITUD_S, timeout_ocr_s=TIMEOUT_OCR_S, vision_regiones=False)


@pytest.fixture(scope="session")
def ejecutor(tmp_path_factory, motor_ocr):
    """Proceso servidor del banco (se calienta al arrancar y se termina con todos sus trabajadores al final)."""
    from .ejecutor import Ejecutor

    servidor = Ejecutor(motor_ocr[3], motor_ocr[2], tmp_path_factory.mktemp("banco"))
    yield servidor
    servidor.cerrar()
