"""Reintentos con espera exponencial + jitter y corta-circuitos para la IA y los sistemas externos."""
from __future__ import annotations

import math
import random
import sqlite3
import threading
import time
from collections.abc import Callable
from typing import TypeVar

from radicacion.transversal.observabilidad import CONTADORES

T = TypeVar("T")


class CircuitoAbierto(RuntimeError):
    """El servicio protegido está marcado como caído: no se intenta la llamada."""


def calcular_espera(intento: int, espera_base: float, espera_max: float, azar: Callable[[], float] = random.random) -> float:
    """Espera del intento n (desde 0): mitad fija + mitad aleatoria de base·2^n, con tope."""
    tope = min(espera_max, espera_base * (2 ** intento))
    return tope / 2 + azar() * tope / 2


def reintentar(fn: Callable[[], T], intentos: int = 3, espera_base: float = 0.5,
               excepciones: tuple[type[BaseException], ...] = (Exception,), *, espera_max: float = 30.0,
               dormir: Callable[[float], None] = time.sleep, azar: Callable[[], float] = random.random,
               si: Callable[[BaseException], bool] = lambda error: True) -> T:
    """Ejecuta `fn` hasta `intentos` veces."""
    if intentos < 1:
        raise ValueError("intentos debe ser >= 1")
    for intento in range(intentos):
        try:
            return fn()
        except CircuitoAbierto:
            raise
        except excepciones as error:
            if intento == intentos - 1 or not si(error):
                raise
            dormir(calcular_espera(intento, espera_base, espera_max, azar))
    raise AssertionError("inalcanzable")


class CortaCircuitos:
    """cerrado -> (fallas_max fallas seguidas) -> abierto -> (tiempo_reapertura) -> semiabierto -> 1 prueba."""

    CERRADO = "cerrado"
    ABIERTO = "abierto"
    SEMIABIERTO = "semiabierto"

    def __init__(self, fallas_max: int = 5, tiempo_reapertura: float = 60.0, *,
                 excepciones: tuple[type[BaseException], ...] = (Exception,),
                 reloj: Callable[[], float] = time.monotonic, nombre: str = "externo") -> None:
        self.fallas_max = fallas_max
        self.tiempo_reapertura = tiempo_reapertura
        self.excepciones = excepciones
        self.nombre = nombre
        self._reloj = reloj
        self._candado = threading.Lock()
        self._fallas = 0
        self._abierto_en: float | None = None
        self._prueba_en_curso = False

    @property
    def estado(self) -> str:
        with self._candado:
            return self._estado()

    def _estado(self) -> str:
        if self._abierto_en is None:
            return self.CERRADO
        if self._reloj() - self._abierto_en >= self.tiempo_reapertura:
            return self.SEMIABIERTO
        return self.ABIERTO

    def _permitir(self) -> None:
        with self._candado:
            estado = self._estado()
            if estado == self.ABIERTO or (estado == self.SEMIABIERTO and self._prueba_en_curso):
                raise CircuitoAbierto(f"{self.nombre}: circuito abierto, el caso pasa al radicador")
            if estado == self.SEMIABIERTO:
                self._prueba_en_curso = True

    def _exito(self) -> None:
        with self._candado:
            self._fallas, self._abierto_en, self._prueba_en_curso = 0, None, False

    def _falla(self) -> None:
        with self._candado:
            semiabierto = self._estado() == self.SEMIABIERTO
            self._fallas += 1
            self._prueba_en_curso = False
            if semiabierto or self._fallas >= self.fallas_max:
                self._abierto_en = self._reloj()

    def llamar(self, fn: Callable[..., T], *args: object, **kwargs: object) -> T:
        """Ejecuta `fn` protegida."""
        self._permitir()
        CONTADORES.incrementar(f"llamadas_{self.nombre}")
        try:
            resultado = fn(*args, **kwargs)
        except self.excepciones:
            self._falla()
            raise
        except BaseException:
            with self._candado:
                self._prueba_en_curso = False
            raise
        self._exito()
        return resultado

    def abrir(self) -> None:
        """Marca el servicio como caído de inmediato (p. ej. error de configuración o de permisos)."""
        with self._candado:
            self._fallas = max(self._fallas, self.fallas_max)
            self._abierto_en = self._reloj()
            self._prueba_en_curso = False

    def reiniciar(self) -> None:
        self._exito()


_TRANSITORIAS_POR_NOMBRE = frozenset({
    "TransportError", "ConnectTimeout", "ReadTimeout", "Timeout", "ConnectionError",
    "ServiceUnavailable", "TooManyRequests", "InternalServerError", "BadGateway", "GatewayTimeout",
    "DeadlineExceeded", "RetryError", "Aborted",
})
_HTTP_TRANSITORIOS = frozenset({401, 403, 408, 429})
_MENSAJES_TRANSITORIOS = ("could not serialize access to table", "due to concurrent update")


def es_falla_transitoria(error: BaseException) -> bool:
    if isinstance(error, (CircuitoAbierto, ConnectionError, TimeoutError, sqlite3.OperationalError)):
        return True
    mensaje = str(error).casefold()
    if any(m in mensaje for m in _MENSAJES_TRANSITORIOS):
        return True
    estado = getattr(getattr(error, "response", None), "status_code", None)
    if not isinstance(estado, int):
        estado = getattr(error, "code", None)
    if isinstance(estado, int):
        return estado in _HTTP_TRANSITORIOS or estado >= 500
    return any(c.__name__ in _TRANSITORIAS_POR_NOMBRE for c in type(error).__mro__)


_CAUSAS_HTTP = {400: "pedido_rechazado", 401: "clave_rechazada", 402: "sin_saldo", 403: "clave_rechazada",
                404: "modelo_no_disponible", 408: "sin_respuesta", 413: "solicitud_muy_larga", 429: "sin_cupo"}


def causa_de_falla(error: BaseException) -> str:
    """Por qué no respondió un servicio externo, en un código que la pantalla traduce."""
    if type(error).__name__ == "RespuestaIAInutil":
        return "respuesta_inutil"
    if isinstance(error, CircuitoAbierto):
        return "en_pausa"
    if isinstance(error, ImportError):
        return "falta_instalar"
    estado = getattr(getattr(error, "response", None), "status_code", None) or getattr(error, "code", None)
    if isinstance(estado, int):
        return _CAUSAS_HTTP.get(estado, "servicio_caido" if estado >= 500 else "pedido_rechazado")
    nombre = type(error).__name__
    if isinstance(error, TimeoutError) or "Timeout" in nombre:
        return "sin_respuesta"
    return "sin_conexion" if isinstance(error, ConnectionError) or "Connect" in nombre else "error"


class Presupuesto:
    """Tiempo disponible desde su creación. `segundos=None` no tiene límite."""

    def __init__(self, segundos: float | None = None, reloj: Callable[[], float] = time.monotonic) -> None:
        self._reloj = reloj
        self._limite = math.inf if segundos is None else reloj() + max(segundos, 0.0)

    def restante(self) -> float:
        return max(self._limite - self._reloj(), 0.0)

    def alcanza(self, segundos: float) -> bool:
        return self.restante() >= segundos
