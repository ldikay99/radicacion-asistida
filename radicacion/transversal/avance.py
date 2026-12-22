from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from typing import Any, TypeVar

T = TypeVar("T")
EN_ESPERA = "en_espera"
Receptor = Callable[[str, dict[str, Any]], None]
_receptor: ContextVar[Receptor | None] = ContextVar("receptor_de_avance", default=None)


class Interrumpido(BaseException):
    """La solicitud se canceló o la tomó otro proceso. No es una falla: ningún `except Exception` debe absorberla."""


def emitir(tipo: str, /, **datos: Any) -> None:
    receptor = _receptor.get()
    if receptor is not None:
        receptor(tipo, datos)


def seguir() -> bool:
    """Mientras se espera turno: si el trabajo se canceló o lo tomó otro, sale con `Interrumpido`."""
    emitir(EN_ESPERA)
    return True


@contextmanager
def recibir(receptor: Receptor) -> Iterator[None]:
    ficha = _receptor.set(receptor)
    try:
        yield
    finally:
        _receptor.reset(ficha)


def enlazar(funcion: Callable[..., T]) -> Callable[..., T]:
    contexto = copy_context()
    return lambda *argumentos, **opciones: contexto.copy().run(funcion, *argumentos, **opciones)
