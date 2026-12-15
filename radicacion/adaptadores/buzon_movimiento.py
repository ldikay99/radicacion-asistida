"""Mueve correos entre carpetas de un buzón de Microsoft 365. Es lo único que escribe: no borra, no marca y no envía."""
from __future__ import annotations

import time
from collections.abc import Callable
from urllib.parse import quote

import httpx

from radicacion.adaptadores.buzon_lectura import GRAPH, BuzonNoDisponible, Sesion

_INTENTOS = 4


class BuzonMovimiento:
    """`permitir` se consulta justo antes de cada envío y lanza una excepción si no se puede mover."""

    def __init__(self, sesion: Sesion, buzon: str, permitir: Callable[[], None], *, http: httpx.Client | None = None,
                 dormir: Callable[[float], None] = time.sleep) -> None:
        self._sesion = sesion
        self._raiz = f"{GRAPH}/users/{quote(buzon, safe='@.')}/messages"
        self._permitir = permitir
        self._http = http or httpx.Client(timeout=60.0)
        self._dormir = dormir

    def carpeta_de(self, mensaje_id: str) -> str:
        r = self._pedir("GET", f"{self._raiz}/{quote(mensaje_id, safe='')}?$select=parentFolderId")
        return r.json()["parentFolderId"]

    def mover(self, mensaje_id: str, destino: str) -> None:
        self._pedir("POST", f"{self._raiz}/{quote(mensaje_id, safe='')}/move", json={"destinationId": destino})

    def _pedir(self, metodo: str, url: str, **cuerpo) -> httpx.Response:
        renovar = False
        for intento in range(_INTENTOS):
            acceso = self._sesion.acceso(renovar=renovar)
            if metodo != "GET":
                self._permitir()
            try:
                r = self._http.request(metodo, url, headers={"Authorization": f"Bearer {acceso}",
                                                             "Prefer": 'IdType="ImmutableId"'}, **cuerpo)
            except httpx.HTTPError as error:
                raise BuzonNoDisponible("Se perdió la conexión al mover el correo: revise en qué carpeta quedó.") from error
            if r.is_success:
                return r
            renovar = r.status_code == 401
            if r.status_code not in (401, 429, 503) or intento == _INTENTOS - 1:
                break
            self._dormir(0 if renovar else 2.0 ** intento)
        raise BuzonNoDisponible({403: "No hay permiso para mover correos en este buzón.",
                                 404: "El correo o la carpeta de destino ya no existe."}.get(
                                     r.status_code, f"El buzón no aceptó mover el correo (código {r.status_code})."))
