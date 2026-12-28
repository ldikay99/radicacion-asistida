"""Sesiones del SGDEA de prueba: cada una con su persona y sus permisos, sin ms-auth."""
from __future__ import annotations

import base64
import json
from collections.abc import Iterable

from radicacion.servicio.identidad_sgdea import Identidad, TokenNoValido

URL_MS_AUTH = "http://ms-auth.example:8080"


def token(nombre: str) -> str:
    def parte(datos: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(datos).encode()).decode().rstrip("=")
    return f"{parte({'alg': 'RS256'})}.{parte({'n': nombre, 'exp': 4102444800})}.firma"


def con(nombre: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(nombre)}"}


class Sesiones:
    def __init__(self, personas: dict[str, str] | None = None, **permisos: Iterable[str]) -> None:
        self._abiertas = {token(n): Identidad((personas or {}).get(n, n), frozenset(p)) for n, p in permisos.items()}

    def conocida(self, dado: str) -> bool:
        return dado in self._abiertas

    def de(self, dado: str, maximo_s: float = 0) -> Identidad:
        if dado not in self._abiertas:
            raise TokenNoValido
        return self._abiertas[dado]
