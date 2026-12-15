"""Cadenas de respaldo de registros públicos."""
from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Protocol

from radicacion.puertos import (
    EmpresaVerificada,
    PersonaVerificada,
    ResultadoVerificacion,
)

log = logging.getLogger(__name__)


class FuentePersonas(Protocol):
    nombre: str
    def admite(self, tipo: str) -> bool: ...
    def consultar(self, tipo: str, numero: str) -> PersonaVerificada: ...


class FuenteEmpresas(Protocol):
    nombre: str
    def consultar(self, nit: str) -> EmpresaVerificada: ...


class CadenaPersonas:
    def __init__(self, fuentes: Sequence[FuentePersonas]) -> None:
        self._fuentes = tuple(fuentes)

    def admite(self, tipo: str) -> bool:
        return any(f.admite(tipo) for f in self._fuentes)

    def consultar(self, tipo: str, numero: str) -> PersonaVerificada:
        for fuente in self._fuentes:
            if not fuente.admite(tipo):
                continue
            try:
                respuesta = fuente.consultar(tipo, numero)
            except Exception as error:  # noqa: BLE001 - una fuente que falla no detiene la cadena
                log.warning("verificacion fuente=%s falla=%s", fuente.nombre, type(error).__name__)
                continue
            if respuesta.resultado != ResultadoVerificacion.NO_DISPONIBLE:
                return respuesta
        return PersonaVerificada(ResultadoVerificacion.NO_DISPONIBLE)


class CadenaEmpresas:
    def __init__(self, fuentes: Sequence[FuenteEmpresas]) -> None:
        self._fuentes = tuple(fuentes)

    def consultar(self, nit: str) -> EmpresaVerificada:
        for fuente in self._fuentes:
            try:
                respuesta = fuente.consultar(nit)
            except Exception as error:  # noqa: BLE001 - una fuente que falla no detiene la cadena
                log.warning("verificacion fuente=%s falla=%s", fuente.nombre, type(error).__name__)
                continue
            if respuesta.resultado != ResultadoVerificacion.NO_DISPONIBLE:
                return respuesta
        return EmpresaVerificada(ResultadoVerificacion.NO_DISPONIBLE)
