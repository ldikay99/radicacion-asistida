"""Buzón de Microsoft 365 en solo lectura, con el ingreso de una persona."""
from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

GRAPH = "https://graph.microsoft.com/v1.0"
INGRESO = "https://login.microsoftonline.com"
_REINTENTABLES = {429, 500, 502, 503, 504}
_INTENTOS = 5
_ESPERA_MAXIMA_S = 60.0
_POR_PAGINA = 200
_CAMPOS = "subject,from,receivedDateTime,hasAttachments,bodyPreview,conversationId"


class BuzonNoDisponible(RuntimeError):
    """El mensaje se le muestra a la persona."""


class IngresoRequerido(BuzonNoDisponible):
    pass


class MarcadorVencido(BuzonNoDisponible):
    """Microsoft ya no acepta el punto de partida: hay que volver a listar la carpeta."""


@dataclass(frozen=True)
class Codigo:
    codigo: str
    direccion: str
    vence_en: float


class SesionMicrosoft:
    """Ingreso con código: la persona entra en la página de Microsoft y aquí solo llega el permiso de leer."""

    def __init__(self, tenant: str, aplicaciones: tuple[str, ...], archivo: Path, *, compartido: bool = False,
                 http: httpx.Client | None = None, reloj: Callable[[], float] = time.time) -> None:
        self._url = f"{INGRESO}/{quote(tenant)}/oauth2/v2.0"
        self._aplicaciones = aplicaciones
        self._archivo = archivo
        self._permisos = f"https://graph.microsoft.com/Mail.Read{'.Shared' if compartido else ''} offline_access"
        self._http = http or httpx.Client(timeout=30.0)
        self._reloj = reloj
        self._candado = threading.Lock()
        self._acceso, self._vence = "", 0.0
        self._pendiente: dict[str, Any] | None = None
        self._guardado = self._leer()

    @property
    def abierta(self) -> bool:
        return bool(self._guardado)

    @property
    def formas(self) -> int:
        return len(self._aplicaciones)

    def pedir_codigo(self, aplicacion: int = 0) -> Codigo:
        app = self._aplicaciones[aplicacion]
        datos = self._enviar("devicecode", client_id=app, scope=self._permisos)
        if "device_code" not in datos:
            raise BuzonNoDisponible(_motivo(datos))
        self._pendiente = {"aplicacion": app, "codigo": datos["device_code"], "cada_s": float(datos.get("interval", 5))}
        return Codigo(datos["user_code"], datos["verification_uri"], self._reloj() + float(datos["expires_in"]))

    def esperar_ingreso(self, seguir: Callable[[], bool]) -> bool:
        """True cuando la persona entró; False si `seguir` dejó de ser cierto."""
        pendiente = self._pendiente or {}
        pausa = pendiente.get("cada_s", 5.0)
        while seguir():
            datos = self._enviar("token", grant_type="urn:ietf:params:oauth:grant-type:device_code",
                                 client_id=pendiente["aplicacion"], device_code=pendiente["codigo"])
            if "access_token" in datos:
                self._recibir(datos, pendiente["aplicacion"])
                return True
            if datos.get("error") == "slow_down":
                pausa += 5
            elif datos.get("error") != "authorization_pending":
                raise BuzonNoDisponible(_motivo(datos))
            limite = time.monotonic() + pausa
            while seguir() and time.monotonic() < limite:
                time.sleep(min(0.25, pausa))
        return False

    def acceso(self, *, renovar: bool = False) -> str:
        with self._candado:
            if not self._guardado:
                raise IngresoRequerido("Hay que conectar el buzón.")
            if renovar or self._reloj() >= self._vence:
                datos = self._enviar("token", grant_type="refresh_token", client_id=self._guardado["aplicacion"],
                                     refresh_token=self._guardado["renovacion"], scope=self._permisos)
                if "access_token" not in datos:
                    if datos.get("error") in ("invalid_grant", "interaction_required"):
                        self._olvidar()
                        raise IngresoRequerido("El permiso venció: hay que conectar el buzón de nuevo.")
                    raise BuzonNoDisponible(_motivo(datos))
                self._recibir(datos, self._guardado["aplicacion"])
            return self._acceso

    def cerrar(self) -> None:
        with self._candado:
            self._olvidar()

    def _enviar(self, ruta: str, **datos: str) -> dict[str, Any]:
        try:
            return self._http.post(f"{self._url}/{ruta}", data=datos).json()
        except (httpx.HTTPError, ValueError) as error:
            if ruta == "token" and "device_code" in datos:
                return {"error": "authorization_pending"}
            raise BuzonNoDisponible("No se pudo hablar con Microsoft. Revise la conexión a internet.") from error

    def _recibir(self, datos: dict[str, Any], aplicacion: str) -> None:
        self._acceso = datos["access_token"]
        self._vence = self._reloj() + max(60.0, float(datos.get("expires_in", 3600)) - 120)
        self._guardado = {"aplicacion": aplicacion,
                          "renovacion": datos.get("refresh_token") or (self._guardado or {}).get("renovacion", "")}
        self._archivo.parent.mkdir(parents=True, exist_ok=True)
        temporal = self._archivo.with_suffix(".tmp")
        with os.fdopen(os.open(temporal, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(self._guardado, f)
        temporal.replace(self._archivo)

    def _leer(self) -> dict[str, str] | None:
        try:
            datos = json.loads(self._archivo.read_text(encoding="utf-8"))
            return datos if datos.get("renovacion") and datos.get("aplicacion") else None
        except (OSError, ValueError, AttributeError):
            return None

    def _olvidar(self) -> None:
        self._guardado, self._acceso, self._vence = None, "", 0.0
        self._archivo.unlink(missing_ok=True)


class BuzonLectura:
    """Solo hace GET: no marca como leído, no mueve, no etiqueta, no borra y no envía."""

    def __init__(self, sesion: SesionMicrosoft, buzon: str | None = None, *, http: httpx.Client | None = None,
                 dormir: Callable[[float], None] = time.sleep) -> None:
        self._sesion = sesion
        self._raiz = f"{GRAPH}/users/{quote(buzon, safe='@.')}" if buzon else f"{GRAPH}/me"
        self._http = http or httpx.Client(timeout=60.0)
        self._dormir = dormir

    def carpetas(self) -> list[dict[str, Any]]:
        def bajar(url: str, ruta: str) -> Iterator[dict[str, Any]]:
            for pagina in self._paginas(url):
                for c in pagina["value"]:
                    nombre = f"{ruta}{c['displayName']}"
                    yield {"id": c["id"], "nombre": nombre, "total": c.get("totalItemCount", 0)}
                    if c.get("childFolderCount"):
                        yield from bajar(f"{self._raiz}/mailFolders/{quote(c['id'], safe='')}/childFolders?$top=100",
                                         f"{nombre} / ")
        return list(bajar(f"{self._raiz}/mailFolders?$top=100", ""))

    def entrada(self) -> str:
        return self._leer(f"{self._raiz}/mailFolders/inbox?$select=id").json()["id"]

    def cambios(self, carpeta: str, desde: str | None = None) -> Iterator[tuple[list[dict[str, Any]], str | None]]:
        """Lotes de mensajes nuevos, cambiados o retirados (`@removed`). El último trae el marcador para continuar."""
        url = desde or (f"{self._raiz}/mailFolders/{quote(carpeta, safe='')}/messages/delta?$select={_CAMPOS}"
                        "&$orderby=receivedDateTime desc")
        for pagina in self._paginas(url):
            yield pagina["value"], pagina.get("@odata.deltaLink")

    def adjuntos(self, mensaje_id: str) -> list[dict[str, Any]]:
        url = f"{self._raiz}/messages/{quote(mensaje_id, safe='')}/attachments?$select=name,contentType,size,isInline"
        return [a for pagina in self._paginas(url) for a in pagina["value"]]

    def mensaje(self, mensaje_id: str) -> bytes:
        """El correo original completo, con sus anexos."""
        return self._leer(f"{self._raiz}/messages/{quote(mensaje_id, safe='')}/$value").content

    def _paginas(self, url: str | None) -> Iterator[dict[str, Any]]:
        while url:
            pagina = self._leer(url).json()
            yield pagina
            url = pagina.get("@odata.nextLink")

    def _leer(self, url: str) -> httpx.Response:
        if urlsplit(url)[:2] != urlsplit(GRAPH)[:2]:
            raise BuzonNoDisponible("Microsoft respondió con una dirección que no es la suya.")
        renovar = False
        for intento in range(_INTENTOS):
            try:
                r = self._http.get(url, headers={
                    "Authorization": f"Bearer {self._sesion.acceso(renovar=renovar)}",
                    "Prefer": f'IdType="ImmutableId", odata.maxpagesize={_POR_PAGINA}'})
            except httpx.HTTPError as error:
                if intento == _INTENTOS - 1:
                    raise BuzonNoDisponible("Se perdió la conexión con el buzón.") from error
                self._dormir(2.0 ** intento)
                continue
            if r.status_code == 401 and not renovar:
                renovar = True
            elif r.status_code in _REINTENTABLES and intento < _INTENTOS - 1:
                self._dormir(_espera(r, intento))
            elif r.status_code == 410:
                raise MarcadorVencido("Hay que volver a listar la carpeta.")
            elif r.is_success:
                return r
            else:
                break
        raise BuzonNoDisponible({401: "Microsoft no aceptó el permiso. Conecte el buzón de nuevo.",
                                 403: "La cuenta no tiene permiso para leer ese buzón.",
                                 404: "El buzón, la carpeta o el correo ya no existe."}.get(
                                     r.status_code, f"El buzón no respondió bien (código {r.status_code})."))


def _espera(r: httpx.Response, intento: int) -> float:
    try:
        return min(_ESPERA_MAXIMA_S, max(0.0, float(r.headers.get("Retry-After", ""))))
    except ValueError:
        return 2.0 ** intento


_MOTIVOS = {"AADSTS65001": "La cuenta necesita que un administrador apruebe el permiso de lectura.",
            "AADSTS90094": "La cuenta necesita que un administrador apruebe el permiso de lectura.",
            "AADSTS7000218": "Esta forma de ingreso no está habilitada para la aplicación.",
            "AADSTS50020": "Esa cuenta no pertenece a la organización del buzón.",
            "AADSTS53003": "Las reglas de acceso de la organización bloquearon el ingreso desde este equipo.",
            "AADSTS700016": "La aplicación no está registrada en la organización."}


def _motivo(datos: dict[str, Any]) -> str:
    detalle = str(datos.get("error_description") or "")
    codigo = detalle.partition(":")[0]
    if datos.get("error") == "expired_token":
        return "El código venció. Pida uno nuevo."
    if datos.get("error") in ("authorization_declined", "access_denied"):
        return _MOTIVOS.get(codigo, "El ingreso se canceló.")
    return _MOTIVOS.get(codigo) or f"Microsoft no permitió el ingreso ({codigo or datos.get('error') or 'sin detalle'})."
