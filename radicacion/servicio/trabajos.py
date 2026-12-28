"""Registro de trabajos: cada solicitud en proceso queda tomada con su huella y un testigo que solo tiene quien la atiende."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, BinaryIO, Protocol


class Prioridad(int, Enum):
    PERSONA = 0
    FONDO = 1


class Estado(str, Enum):
    EN_TURNO = "en_turno"
    EN_PROCESO = "en_proceso"
    TERMINADO = "terminado"
    FALLIDO = "fallido"
    CANCELADO = "cancelado"
    REEMPLAZADO = "reemplazado"


ACTIVOS = (Estado.EN_TURNO, Estado.EN_PROCESO)


@dataclass(frozen=True)
class Trabajo:
    id: str
    clave: str
    huella: str
    prioridad: Prioridad
    estado: Estado
    intentos: int
    creado_en: float
    iniciado_en: float | None = None
    terminado_en: float | None = None
    error: str | None = None

    @property
    def activo(self) -> bool:
        return self.estado in ACTIVOS


@dataclass(frozen=True)
class Evento:
    n: int
    tipo: str
    momento: float
    datos: dict[str, Any]


@dataclass(frozen=True)
class Toma:
    """Trabajo tomado por un proceso. Sin el testigo vigente no se escribe avance ni resultado."""
    trabajo: Trabajo
    testigo: str


class RegistroTrabajos(Protocol):
    def solicitar(self, clave: str, huella: str, prioridad: Prioridad,
                  despues_de: str | None = None) -> tuple[Trabajo, bool]: ...
    def tomar(self, prioridad: Prioridad) -> Toma | None: ...
    def latir(self, toma: Toma) -> bool: ...
    def anotar(self, toma: Toma, eventos: list[tuple[str, float, dict[str, Any]]]) -> bool: ...
    def terminar(self, toma: Toma, estado: Estado, error: str | None = None) -> bool: ...
    def soltar(self, toma: Toma) -> bool: ...
    def cancelar(self, trabajo_id: str) -> bool: ...
    def trabajo(self, trabajo_id: str) -> Trabajo | None: ...
    def activo(self, clave: str) -> Trabajo | None: ...
    def ultimo(self, clave: str, estado: Estado | None = None) -> Trabajo | None: ...
    def ultimos(self, claves: Sequence[str]) -> dict[str, Trabajo]: ...
    def antes(self, trabajo_id: str) -> int: ...
    def eventos(self, trabajo_id: str, desde: int = 0, limite: int = 500) -> list[Evento]: ...
    def purgar(self, antes_de: float) -> list[str]:
        """Borra los trabajos cerrados antes de ese momento, con su avance. Devuelve sus ids."""


@dataclass(frozen=True)
class SolicitudRecibida:
    id: str
    cliente: str
    huella: str
    destino: str | None
    recibida_en: float


class RegistroSolicitudes(Protocol):
    def registrar(self, solicitud: SolicitudRecibida) -> None:
        """Con la misma huella conserva la fecha; sin destino, conserva el que tenía."""
    def obtener(self, solicitud_id: str) -> SolicitudRecibida | None: ...
    def anteriores(self, antes_de: float) -> list[str]: ...
    def borrar(self, solicitud_id: str) -> None: ...


@dataclass(frozen=True)
class Entrega:
    trabajo_id: str
    destino: str
    intentos: int


class RegistroEntregas(Protocol):
    def tomar(self, ahora: float, reserva_s: float) -> Entrega | None:
        """La siguiente pendiente, reservada para quien la pide durante `reserva_s`."""
    def cerrar(self, entrega: Entrega, estado: str, error: str | None, proximo_en: float) -> None: ...
    def estado(self, trabajo_id: str) -> str | None: ...


class Archivos(Protocol):
    """Contenido de las solicitudes y resultados. Cada archivo aparece completo o no aparece."""
    def guardar(self, ruta: str, origen: BinaryIO) -> None: ...
    def existe(self, ruta: str) -> bool: ...
    def abrir(self, ruta: str) -> BinaryIO | None: ...
    def borrar(self, prefijo: str) -> None: ...
