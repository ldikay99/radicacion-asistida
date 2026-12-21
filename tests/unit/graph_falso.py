"""Buzón de Microsoft Graph simulado (httpx.MockTransport): categorías con ETag."""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from urllib.parse import unquote

import httpx

from radicacion.adaptadores.fuente_graph import ConfigGraph, FuenteGraph

BASE = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)


def mime(asunto: str, cuerpo: str = "Solicito información del caso.", adjuntos: tuple[tuple[str, bytes], ...] = (
        ("soporte.pdf", b"%PDF-1.4 prueba"),), remitente: str = "remitente@ejemplo.co") -> bytes:
    m = EmailMessage()
    m["From"] = remitente
    m["Subject"] = asunto
    m.set_content(cuerpo)
    for nombre, contenido in adjuntos:
        m.add_attachment(contenido, maintype="application", subtype="pdf", filename=nombre)
    return m.as_bytes()


@dataclass
class Mensaje:
    mime: bytes
    categorias: list[str] = field(default_factory=list)
    hilo: str | None = None
    carpeta: str = "entrada"
    version: int = 1
    recibido: datetime = BASE
    modificado: datetime = BASE

    @property
    def etag(self) -> str:
        return f'W/"v{self.version}"'


class BuzonGraph:
    """Servidor falso. `reloj` fija lastModifiedDateTime; `fallas` programa respuestas por tipo de operación."""

    def __init__(self, por_pagina: int = 2, ids_inmutables: bool = False) -> None:
        self.ids_inmutables = ids_inmutables
        self.mensajes: dict[str, Mensaje] = {}
        self.por_pagina = por_pagina
        self.ahora = BASE
        self.fallas: dict[str, list[int]] = {}
        self.peticiones: list[httpx.Request] = []
        self.movidos: dict[str, str] = {}
        self.antes_de_escribir: Callable[[str], None] | None = None
        self.tokens = 0

    def agregar(self, mensaje_id: str, contenido: bytes, *, hilo: str | None = None,
                categorias: list[str] | None = None, minutos: int = 0) -> None:
        recibido = BASE + timedelta(minutes=minutos or len(self.mensajes))
        self.mensajes[mensaje_id] = Mensaje(contenido, list(categorias or []), hilo, recibido=recibido,
                                            modificado=recibido)

    def categorias(self, mensaje_id: str) -> list[str]:
        return self.mensajes[self.movidos.get(mensaje_id, mensaje_id)].categorias

    def tocar(self, mensaje_id: str, categorias: list[str]) -> None:
        """Cambio externo (una persona u otro proceso): nueva versión."""
        m = self.mensajes[mensaje_id]
        m.categorias, m.version, m.modificado = list(categorias), m.version + 1, self.ahora

    def cliente(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))

    def fuente(self, **ajustes) -> FuenteGraph:
        cfg = ConfigGraph(**{"tenant_id": "t", "client_id": "c", "client_secret": "s", "buzon": "buzon@ejemplo.co",
                             "carpeta_entrada": "entrada", "carpeta_procesadas": "procesadas", **ajustes})
        return FuenteGraph(cfg, self.cliente(), dormir=lambda _s: None, reloj=lambda: self.ahora)

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.peticiones.append(req)
        ruta = unquote(req.url.path)
        if "oauth2/v2.0/token" in ruta:
            self.tokens += 1
            return httpx.Response(200, json={"access_token": f"t{self.tokens}", "expires_in": 3600})
        assert req.headers["Authorization"].startswith("Bearer t")
        operacion = self._operacion(req, ruta)
        if self.fallas.get(operacion):
            return httpx.Response(self.fallas[operacion].pop(0), headers={"Retry-After": "0"})
        if operacion == "listar":
            return self._listar(req, ruta)
        mensaje_id = ruta.split("/messages/")[1].split("/")[0]
        mensaje = self.mensajes.get(mensaje_id)
        if mensaje is None:
            return httpx.Response(404, json={"error": {"code": "ErrorItemNotFound"}})
        if operacion == "descargar":
            return httpx.Response(200, content=mensaje.mime)
        if operacion == "estado":
            return httpx.Response(200, json={"@odata.etag": mensaje.etag, "categories": mensaje.categorias})
        if operacion == "escribir":
            if self.antes_de_escribir:
                self.antes_de_escribir(mensaje_id)
            if req.headers.get("If-Match") not in (None, mensaje.etag):
                return httpx.Response(412, json={"error": {"code": "ErrorIrresolvableConflict"}})
            mensaje.categorias = list(json.loads(req.content)["categories"])
            mensaje.version += 1
            mensaje.modificado = self.ahora
            return httpx.Response(204)
        if operacion == "mover":
            destino = json.loads(req.content)["destinationId"]
            # Con el id inmutable pedido, Graph conserva el id al mover el mensaje de carpeta.
            inmutable = self.ids_inmutables and 'IdType="ImmutableId"' in req.headers.get("Prefer", "")
            nuevo = mensaje_id if inmutable else f"{mensaje_id}-{destino}"
            self.mensajes[nuevo] = self.mensajes.pop(mensaje_id)
            self.mensajes[nuevo].carpeta = destino
            self.movidos[mensaje_id] = nuevo
            return httpx.Response(201, json={"id": nuevo})
        return httpx.Response(400)

    @staticmethod
    def _operacion(req: httpx.Request, ruta: str) -> str:
        if "/mailFolders/" in ruta:
            return "listar"
        if ruta.endswith("/$value"):
            return "descargar"
        if ruta.endswith("/move"):
            return "mover"
        return "escribir" if req.method == "PATCH" else "estado"

    def _listar(self, req: httpx.Request, ruta: str) -> httpx.Response:
        carpeta = ruta.split("/mailFolders/")[1].split("/")[0]
        visibles = sorted((m.recibido, i) for i, m in self.mensajes.items() if m.carpeta == carpeta)
        desde = int(req.url.params.get("pagina", "0"))
        pagina = visibles[desde:desde + self.por_pagina]
        cuerpo: dict = {"value": [self._item(i) for _, i in pagina]}
        if desde + self.por_pagina < len(visibles):
            cuerpo["@odata.nextLink"] = str(req.url.copy_set_param("pagina", str(desde + self.por_pagina)))
        return httpx.Response(200, json=cuerpo)

    def _item(self, mensaje_id: str) -> dict:
        m = self.mensajes[mensaje_id]
        return {"id": mensaje_id, "@odata.etag": m.etag, "categories": list(m.categorias),
                "conversationId": m.hilo, "receivedDateTime": m.recibido.isoformat().replace("+00:00", "Z"),
                "lastModifiedDateTime": m.modificado.isoformat().replace("+00:00", "Z")}
