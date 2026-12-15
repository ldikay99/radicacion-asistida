"""Resultado estructurado de un validador de campo."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

RECHAZO = "rechazo"
REVISION = "revision"


@dataclass(frozen=True)
class Resultado:
    """`valido` sin observaciones."""
    valido: bool
    normalizado: str | None = None
    motivo: str | None = None
    severidad: str | None = None
    detalle: Mapping[str, str] = field(default_factory=dict)

    @property
    def utilizable(self) -> bool:
        return self.severidad != RECHAZO


def ok(normalizado: str, **detalle: str) -> Resultado:
    return Resultado(True, normalizado, detalle=detalle)


def rechazo(motivo: str, normalizado: str | None = None, **detalle: str) -> Resultado:
    return Resultado(False, normalizado, motivo, RECHAZO, detalle)


def revision(motivo: str, normalizado: str, **detalle: str) -> Resultado:
    return Resultado(False, normalizado, motivo, REVISION, detalle)
