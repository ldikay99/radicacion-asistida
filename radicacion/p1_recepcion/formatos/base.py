"""Interfaz común de los extractores de formato."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum

from radicacion.config import Config
from radicacion.dominio.modelos import HallazgoSeguridad


class Estado(str, Enum):
    LEIDO = "leido"
    PROTEGIDO = "protegido"
    DANADO = "danado"
    NO_SOPORTADO = "no_soportado"
    BLOQUEADO = "bloqueado"
    EXCEDIDO = "excedido"
    VACIO = "vacio"


CONTENIDO_NEUTRALIZADO = "contenido_activo_neutralizado"
DESBLOQUEADO = "documento_desbloqueado"


class ErrorFormato(Exception):
    estado = Estado.DANADO


class Protegido(ErrorFormato):
    estado = Estado.PROTEGIDO


class Danado(ErrorFormato):
    estado = Estado.DANADO


class NoSoportado(ErrorFormato):
    estado = Estado.NO_SOPORTADO


class Excedido(ErrorFormato):
    estado = Estado.EXCEDIDO


class Bloqueado(ErrorFormato):
    estado = Estado.BLOQUEADO


class SinContenido(ErrorFormato):
    estado = Estado.VACIO


@dataclass
class RegionImagen:
    """Imagen incrustada en una página con texto nativo (10-60 % del área): va a OCR por separado."""
    imagen: bytes
    mime: str
    caja: tuple[float, float, float, float]
    baja_resolucion: bool = False


@dataclass
class PaginaExtraida:
    numero: int | None
    texto: str = ""
    imagen: bytes | None = None
    mime_imagen: str | None = None
    mixta: bool = False
    clave: str | None = None
    sufijo: str | None = None
    nombre_interno: str | None = None
    regiones: list[RegionImagen] = field(default_factory=list)


@dataclass
class Aviso:
    codigo: str
    detalle: str = ""
    sufijo: str | None = None


@dataclass
class DocumentoExtraido:
    estado: Estado = Estado.LEIDO
    motivo: str = ""
    paginas: list[PaginaExtraida] = field(default_factory=list)
    avisos: list[Aviso] = field(default_factory=list)
    total_paginas: int | None = None
    total_propio: int | None = None
    internos: dict[str, tuple[str, int | None]] = field(default_factory=dict)
    clave: str | None = field(default=None, repr=False)


    @property
    def paginas_propias(self) -> int | None:
        """Páginas del documento sin las de los que trae dentro; None en un contenedor o si no se sabe."""
        total = self.total_propio if self.internos else self.total_paginas
        return total or (1 if any(not p.sufijo for p in self.paginas) else None)


@dataclass(frozen=True)
class Contexto:
    cfg: Config
    nombre: str = ""
    desde: int = 0
    hasta: int | None = None
    profundidad: int = 0
    sha256: str = ""
    claves: tuple[str, ...] = ()
    recepcion: datetime | None = None
    validaciones: dict[tuple[str, str], list[HallazgoSeguridad]] = field(default_factory=dict, compare=False,
                                                                         repr=False)

    @property
    def inicio(self) -> bool:
        """Los documentos sin páginas se leen completos solo en el primer tramo."""
        return self.desde == 0

    def rango(self, total: int) -> range:
        fin = total if self.hasta is None else min(self.hasta, total)
        return range(min(self.desde, fin), fin)

    def derivado(self, **cambios) -> Contexto:
        return replace(self, **cambios)

    def clave(self, pagina: int | None) -> str:
        return f"{self.sha256}:{pagina or 0}"


Extractor = Callable[[bytes, Contexto], DocumentoExtraido]


@dataclass(frozen=True)
class Formato:
    nombre: str
    mimes: frozenset[str]
    extraer: Extractor
    paginado: bool = False
    por_bloques: bool = False
