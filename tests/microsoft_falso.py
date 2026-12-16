"""Microsoft de mentira: ingreso con código o con clave y un buzón con carpetas, páginas, cambios, anexos y traslados."""
from __future__ import annotations

import base64
import json
import threading
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

from radicacion.adaptadores.buzon_lectura import GRAPH


class MicrosoftFalso:
    def __init__(self, *, por_pagina: int = 3) -> None:
        self.por_pagina = por_pagina
        self.carpetas = {"c-entrada": "Bandeja de entrada", "c-ml": "Radicación"}
        self.mensajes: dict[str, list[dict]] = {c: [] for c in self.carpetas}
        self.originales: dict[str, bytes] = {}
        self.cambios: dict[str, list[dict]] = {c: [] for c in self.carpetas}
        self.peticiones: list[tuple[str, str]] = []
        self.entro = threading.Event()
        self.errores: list[httpx.Response] = []
        self.ingreso_rechazado: str | None = None
        self.permiso_vencido = False
        self.marcador_vencido = False
        self.accesos = 0
        self.validos: set[str] = set()
        self.cuenta = "persona@ficticio.example"
        self.ajeno: MicrosoftFalso | None = None
        self.http = httpx.Client(transport=httpx.MockTransport(self._responder))

    def llega(self, mensaje_id: str, original: bytes, *, carpeta: str = "c-entrada", asunto: str = "Asunto",
              fecha: str = "2026-12-01T15:00:00Z", adjuntos: tuple[str, ...] = (), nombre: str = "Persona Ficticia") -> None:
        m = {"id": mensaje_id, "subject": asunto, "receivedDateTime": fecha, "hasAttachments": bool(adjuntos),
             "from": {"emailAddress": {"name": nombre, "address": "persona@ficticio.example"}},
             "bodyPreview": f"Texto de {asunto}", "_adjuntos": adjuntos}
        self.originales[mensaje_id] = original
        self.mensajes[carpeta].insert(0, m)
        self.cambios[carpeta].append(m)

    def sale(self, mensaje_id: str, carpeta: str = "c-entrada") -> None:
        self.mensajes[carpeta] = [m for m in self.mensajes[carpeta] if m["id"] != mensaje_id]
        self.cambios[carpeta].append({"id": mensaje_id, "@removed": {"reason": "deleted"}})

    def _responder(self, p: httpx.Request) -> httpx.Response:
        url = urlsplit(str(p.url))
        self.peticiones.append((p.method, f"{url.scheme}://{url.netloc}{url.path}"))
        if url.netloc == "login.microsoftonline.com":
            return self._ingreso(url.path, {k: v[0] for k, v in parse_qs(p.content.decode()).items()})
        assert str(p.url).startswith(GRAPH)
        if self.errores:
            return self.errores.pop(0)
        if p.headers["Authorization"].removeprefix("Bearer ") not in self.validos:
            return httpx.Response(401)
        consulta = {k: v[0] for k, v in parse_qs(url.query).items()}
        dueno = self.ajeno if self.ajeno and url.path.startswith("/v1.0/me/") else self
        if p.method == "POST":
            return dueno._mover(url.path, json.loads(p.content))
        return dueno._buzon(url.path, consulta)

    def _ingreso(self, ruta: str, datos: dict[str, str]) -> httpx.Response:
        if ruta.endswith("/devicecode"):
            self.permisos = datos["scope"]
            return httpx.Response(200, json={"user_code": f"COD-{datos['client_id'].upper()}", "device_code": "d", "interval": 0,
                                             "expires_in": 900, "verification_uri": "https://login.microsoft.com/device"})
        if datos["grant_type"] == "refresh_token" and self.permiso_vencido:
            return httpx.Response(400, json={"error": "invalid_grant"})
        if "device_code" in datos:
            if self.ingreso_rechazado:
                return httpx.Response(400, json={"error": "invalid_client", "error_description": self.ingreso_rechazado})
            if not self.entro.is_set():
                return httpx.Response(400, json={"error": "authorization_pending"})
        self.accesos += 1
        self.validos.add(f"acceso-{self.accesos}")
        if datos["grant_type"] == "client_credentials":
            return httpx.Response(200, json={"access_token": f"acceso-{self.accesos}", "expires_in": 3600})
        ficha = base64.urlsafe_b64encode(json.dumps({"preferred_username": self.cuenta}).encode()).decode().rstrip("=")
        return httpx.Response(200, json={"id_token": f"x.{ficha}.x", "access_token": f"acceso-{self.accesos}", "refresh_token": "renovar", "expires_in": 3600})

    def _buzon(self, ruta: str, consulta: dict[str, str]) -> httpx.Response:
        partes = _partes(ruta)
        if partes == ["mailFolders"]:
            return httpx.Response(200, json={"value": [
                {"id": c, "displayName": n, "totalItemCount": len(self.mensajes[c]), "childFolderCount": int(c == "c-entrada")}
                for c, n in self.carpetas.items() if c == "c-entrada"]})
        if partes[-1] == "childFolders":
            return httpx.Response(200, json={"value": [{"id": "c-ml", "displayName": "Radicación", "childFolderCount": 0,
                                                        "totalItemCount": len(self.mensajes["c-ml"])}]})
        if partes == ["mailFolders", "inbox"]:
            return httpx.Response(200, json={"id": "c-entrada"})
        if partes[-1] == "delta":
            return self._delta(f"{GRAPH}{ruta.removeprefix('/v1.0')}", partes[1], consulta)
        if partes[0] == "mailFolders" and partes[-1] == "messages":
            desde = consulta["$filter"].removeprefix("receivedDateTime ge ")
            return httpx.Response(200, json={"value": sorted(
                ({k: v for k, v in m.items() if not k.startswith("_")} for m in self.mensajes[partes[1]]
                 if m["receivedDateTime"] >= desde), key=lambda m: m["receivedDateTime"])})
        carpeta, mensaje = self._ubicar(partes[1])
        if mensaje is None:
            return httpx.Response(404)
        if "parentFolderId" in consulta.get("$select", ""):
            return httpx.Response(200, json={"parentFolderId": carpeta})
        if partes[-1] == "attachments":
            return httpx.Response(200, json={"value": [{"name": a, "contentType": "application/pdf", "size": 2048,
                                                        "isInline": False} for a in mensaje["_adjuntos"]]})
        return httpx.Response(200, content=self.originales[mensaje["id"]])

    def _ubicar(self, mensaje_id: str) -> tuple[str, dict | None]:
        return next(((c, m) for c, lista in self.mensajes.items() for m in lista if m["id"] == mensaje_id), ("", None))

    def _mover(self, ruta: str, cuerpo: dict) -> httpx.Response:
        partes = _partes(ruta)
        assert partes[0] == "messages" and partes[2] == "move" and set(cuerpo) == {"destinationId"}
        carpeta, mensaje = self._ubicar(partes[1])
        if mensaje is None or cuerpo["destinationId"] not in self.carpetas:
            return httpx.Response(404)
        self.sale(mensaje["id"], carpeta)
        self.mensajes[cuerpo["destinationId"]].insert(0, mensaje)
        self.cambios[cuerpo["destinationId"]].append(mensaje)
        return httpx.Response(201, json={"id": mensaje["id"]})

    def _delta(self, base: str, carpeta: str, consulta: dict[str, str]) -> httpx.Response:
        if "marcador" in consulta:
            if self.marcador_vencido:
                self.marcador_vencido = False
                return httpx.Response(410)
            lista, desde = self.cambios[carpeta][int(consulta["marcador"]):], 0
        else:
            lista, desde = self.mensajes[carpeta], int(consulta.get("desde", 0))
        lote = lista[desde:] if "marcador" in consulta else lista[desde:desde + self.por_pagina]
        cuerpo: dict = {"value": [{k: v for k, v in m.items() if not k.startswith("_")} for m in lote]}
        if "marcador" not in consulta and desde + self.por_pagina < len(lista):
            cuerpo["@odata.nextLink"] = f"{base}?desde={desde + self.por_pagina}"
        else:
            cuerpo["@odata.deltaLink"] = f"{base}?marcador={len(self.cambios[carpeta])}"
        return httpx.Response(200, content=json.dumps(cuerpo))


def _partes(ruta: str) -> list[str]:
    """Lo que va después de `/v1.0/me` o de `/v1.0/users/<dirección>`."""
    trozos = [unquote(p) for p in ruta.split("/")[2:]]
    return trozos[1:] if trozos[0] == "me" else trozos[2:]
