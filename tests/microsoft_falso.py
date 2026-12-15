"""Microsoft de mentira: ingreso con código y un buzón con carpetas, páginas, cambios y anexos."""
from __future__ import annotations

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
        if p.headers["Authorization"] != f"Bearer acceso-{self.accesos}":
            return httpx.Response(401)
        return self._buzon(url.path, {k: v[0] for k, v in parse_qs(url.query).items()})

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
        return httpx.Response(200, json={"access_token": f"acceso-{self.accesos}", "refresh_token": "renovar", "expires_in": 3600})

    def _buzon(self, ruta: str, consulta: dict[str, str]) -> httpx.Response:
        partes = [unquote(p) for p in ruta.split("/")[3:]]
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
            return self._delta(partes[1], consulta)
        mensaje = next((m for lista in self.mensajes.values() for m in lista if m["id"] == partes[1]), None)
        if mensaje is None:
            return httpx.Response(404)
        if partes[-1] == "attachments":
            return httpx.Response(200, json={"value": [{"name": a, "contentType": "application/pdf", "size": 2048,
                                                        "isInline": False} for a in mensaje["_adjuntos"]]})
        return httpx.Response(200, content=self.originales[mensaje["id"]])

    def _delta(self, carpeta: str, consulta: dict[str, str]) -> httpx.Response:
        base = f"{GRAPH}/me/mailFolders/{carpeta}/messages/delta"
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
