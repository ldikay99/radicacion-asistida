"""Envío de resultados a los sistemas suscritos: firmado, con reintentos y solo a direcciones configuradas."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import socket
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

from radicacion.seguridad.urls import ip_publica
from radicacion.servicio.trabajos import RegistroEntregas
from radicacion.transversal.observabilidad import ALERTA_SERVICIO_ENTREGA

log = logging.getLogger(__name__)

MAX_INTENTOS = 12
ESPERA_INICIAL_S = 15.0
ESPERA_MAXIMA_S = 3600.0
TIEMPO_ENVIO_S = 20.0


class DestinoInvalido(ValueError):
    pass


_SUFIJOS_INTERNOS = (".localhost", ".local", ".internal", ".lan", ".home.arpa")


def _escrita(host: str) -> str | None:
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        return socket.inet_ntoa(socket.inet_aton(host))
    except OSError:
        return None


def validar_destinos(destinos: dict[str, str], *, local: bool) -> dict[str, str]:
    for nombre, url in destinos.items():
        partes = urlsplit(url)
        if partes.username or partes.password or not partes.hostname or partes.scheme not in (
                ("https", "http") if local else ("https",)):
            raise DestinoInvalido(f"el destino {nombre!r} debe ser una dirección https sin credenciales")
        host = partes.hostname.rstrip(".")
        ip = _escrita(host)
        interno = not ip_publica(ip) if ip else "." not in host or host.endswith(_SUFIJOS_INTERNOS)
        if interno and not local:
            raise DestinoInvalido(f"el destino {nombre!r} debe ser una dirección pública, no del propio equipo ni de la red "
                                  "interna")
    return dict(destinos)


def destino_publico(url: str) -> str | None:
    partes = urlsplit(url)
    try:
        direcciones = {d[4][0].split("%")[0] for d in socket.getaddrinfo(partes.hostname, partes.port or 443,
                                                                         type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        return "destino_sin_resolver"
    return None if direcciones and all(map(ip_publica, direcciones)) else "destino_no_publico"


def firmar(llave: bytes, momento: str, cuerpo: bytes) -> str:
    return "sha256=" + hmac.new(llave, momento.encode() + b"." + cuerpo, hashlib.sha256).hexdigest()


class Entregas:
    """Cada trabajo cerrado con destino se entrega al menos una vez; quien recibe descarta repetidos por su id."""

    def __init__(self, registro: RegistroEntregas, destinos: dict[str, str], llave: bytes,
                 contenido: Callable[[str], dict[str, Any] | None], *, http: httpx.Client | None = None,
                 reloj: Callable[[], float] = time.time, revisar_s: float = 1.0,
                 comprobar: Callable[[str], str | None] | None = None) -> None:
        self._comprobar = comprobar
        self._registro = registro
        self._destinos = destinos
        self._llave = llave
        self._contenido = contenido
        self._http = http or httpx.Client(timeout=TIEMPO_ENVIO_S, follow_redirects=False, trust_env=False)
        self._reloj = reloj
        self._revisar_s = revisar_s
        self._fin = threading.Event()

    def iniciar(self) -> None:
        threading.Thread(target=self._ciclo, name="entregas", daemon=True).start()

    def detener(self) -> None:
        self._fin.set()

    def _ciclo(self) -> None:
        while not self._fin.wait(self._revisar_s):
            try:
                while not self._fin.is_set() and self.entregar_una():
                    pass
            except Exception as error:
                log.error("entregas interrumpidas error=%s", type(error).__name__)

    def entregar_una(self) -> bool:
        """Entrega la siguiente pendiente; False si no hay ninguna por enviar ahora."""
        entrega = self._registro.tomar(self._reloj(), 2 * TIEMPO_ENVIO_S)
        if entrega is None:
            return False
        error = self._enviar(entrega.trabajo_id, entrega.destino)
        agotada = error is not None and entrega.intentos >= MAX_INTENTOS
        estado = "entregada" if error is None else "agotada" if agotada else "pendiente"
        espera = min(ESPERA_INICIAL_S * 2 ** (entrega.intentos - 1), ESPERA_MAXIMA_S)
        self._registro.cerrar(entrega, estado, error, self._reloj() + espera)
        if error:
            log.log(logging.ERROR if agotada else logging.WARNING, "entrega fallida trabajo=%s destino=%s intentos=%d error=%s",
                    entrega.trabajo_id, entrega.destino, entrega.intentos, error,
                    extra={"alerta": ALERTA_SERVICIO_ENTREGA} if agotada else None)
        return True

    def _enviar(self, trabajo_id: str, destino: str) -> str | None:
        url, contenido = self._destinos.get(destino), self._contenido(trabajo_id)
        if url is None or contenido is None:
            return "destino_no_configurado" if url is None else "resultado_no_disponible"
        if self._comprobar is not None and (motivo := self._comprobar(url)):
            return motivo
        cuerpo = json.dumps(contenido, ensure_ascii=False, default=str).encode("utf-8")
        momento = str(int(self._reloj()))
        try:
            respuesta = self._http.post(url, content=cuerpo, headers={
                "Content-Type": "application/json; charset=utf-8", "X-Radicacion-Entrega": trabajo_id,
                "X-Radicacion-Momento": momento, "X-Radicacion-Firma": firmar(self._llave, momento, cuerpo)})
        except httpx.HTTPError as error:
            return type(error).__name__
        return None if respuesta.is_success else f"http_{respuesta.status_code}"
