"""Radicación de la demostración: arma la solicitud exacta que se enviaría a SGDEA y la detiene antes de salir."""
from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from email import policy
from email.parser import BytesParser

import httpx

from radicacion.adaptadores.sgdea_cliente import ClienteSGDEA, ConfigSGDEA
from radicacion.adaptadores.sgdea_radicacion import (
    ParametrosRadicacion,
    RadicacionSGDEA,
    motivos_bloqueo_desde_auditoria,
)
from radicacion.dominio.modelos import Caso, Desenlace, ResultadoRadicacion, Solicitud
from radicacion.puertos import OriginalesAnexos, RegistroAuditoria
from radicacion.pantalla.vista import MOTIVO_DEMO
from radicacion.reglas.catalogo import Catalogo

URL_FICTICIA = "https://sgdea.demostracion.invalid/api"
URL_TOKEN_FICTICIA = "https://sgdea.demostracion.invalid/token"
USUARIO_CREADOR_DEMO = 1
_SIN_MOSTRAR = {"authorization", "content-length", "content-type", "host", "accept-encoding", "connection",
                "user-agent"}


class EnvioDetenido(Exception):
    """La solicitud de radicación llegó al transporte: se registra y no sale."""


class SalidaNoPermitida(RuntimeError):
    """Una solicitud a un destino distinto del ficticio: la demostración nunca la deja pasar."""


@dataclass
class Carga:
    """Lo que se habría enviado a SGDEA."""
    metodo: str
    url: str
    ruta: str
    cabeceras: dict[str, str]
    campos: dict[str, str]
    archivos: list[dict]
    solicitud_id: str | None = None


@dataclass
class RadicacionDemostracion:
    """Implementa `SistemaRadicacion` sin red."""
    originales: OriginalesAnexos
    catalogo: Catalogo
    auditoria: RegistroAuditoria | None = None
    cargas: list[Carga] = field(default_factory=list)
    intentos_de_salida: int = 0
    _candado: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.transporte = httpx.MockTransport(self._interceptar)
        cliente = ClienteSGDEA(
            ConfigSGDEA(url=URL_FICTICIA, token_url=URL_TOKEN_FICTICIA, client_id="demostracion",
                        client_secret="no-aplica"),
            http=httpx.Client(transport=self.transporte, follow_redirects=False))
        parametros = ParametrosRadicacion(usuario_creador=USUARIO_CREADOR_DEMO)
        motivos = motivos_bloqueo_desde_auditoria(self.auditoria) if self.auditoria else None
        self._real = RadicacionSGDEA(cliente, self.originales, self.catalogo, parametros, motivos_bloqueo=motivos)
        self._solicitud_actual: str | None = None
        self._soportes: dict[str, dict] = {}
        rutas = cliente.catalogo.rutas
        self._presign, self._confirmar = rutas.presign, rutas.confirmar_documento

    def radicar(self, caso: Caso, solicitud: Solicitud) -> ResultadoRadicacion:
        with self._candado:
            self._solicitud_actual = solicitud.id
            self._soportes.clear()
            try:
                resultado = self._real.radicar(caso, solicitud)
            except EnvioDetenido:
                return ResultadoRadicacion(exitoso=False, error=Desenlace.APLAZADO.value, desenlace=Desenlace.APLAZADO,
                                           motivo=MOTIVO_DEMO)
            finally:
                self._solicitud_actual = None
        return resultado

    def carga(self, solicitud_id: str) -> Carga | None:
        return next((c for c in reversed(self.cargas) if c.solicitud_id == solicitud_id), None)

    def _interceptar(self, solicitud: httpx.Request) -> httpx.Response:
        url = str(solicitud.url)
        if solicitud.method == "POST" and url == URL_TOKEN_FICTICIA:
            return httpx.Response(200, json={"access_token": "token-de-demostracion", "expires_in": 3600})
        if not url.startswith(URL_FICTICIA + "/"):
            self.intentos_de_salida += 1
            raise SalidaNoPermitida("destino fuera de la demostración")
        simulada = self._carga_previa(solicitud)
        if simulada is not None:
            return simulada
        if solicitud.method != "POST":
            self.intentos_de_salida += 1
            raise EnvioDetenido()
        self.cargas.append(_carga(solicitud, self._solicitud_actual, self._soportes))
        raise EnvioDetenido()

    def _carga_previa(self, solicitud: httpx.Request) -> httpx.Response | None:
        """Reserva, carga y confirmación de soportes, simuladas: lo que se detiene es la creación del radicado."""
        ruta = solicitud.url.path
        if solicitud.method == "POST" and self._presign and ruta.endswith(self._presign):
            reservas = []
            for archivo in json.loads(solicitud.read())["archivos"]:
                sid = f"demo-{len(self._soportes) + 1}"
                self._soportes[sid] = {"campo": "storageIds", "nombre": archivo["nombre"],
                                       "tipo": archivo["contentType"], "tamano_bytes": archivo["tamanoBytes"]}
                reservas.append({"storageId": sid, "putUrl": f"{URL_FICTICIA}/firmada/{sid}", "rechazado": False})
            return httpx.Response(200, json=reservas)
        if solicitud.method == "PUT" and "/firmada/" in ruta:
            soporte = self._soportes.get(ruta.rsplit("/", 1)[-1])
            if soporte is not None:
                soporte["sha256"] = hashlib.sha256(solicitud.read()).hexdigest()
            return httpx.Response(200)
        if solicitud.method == "POST" and self._confirmar and ruta.endswith(self._confirmar):
            return httpx.Response(200, json={})
        return None


def _carga(solicitud: httpx.Request, solicitud_id: str | None, soportes: dict[str, dict]) -> Carga:
    cuerpo = solicitud.read()
    tipo = solicitud.headers.get("content-type", "")
    campos: dict[str, str] = {}
    archivos: list[dict] = []
    if tipo.startswith("multipart/"):
        mensaje = BytesParser(policy=policy.HTTP).parsebytes(
            b"Content-Type: " + tipo.encode("latin-1") + b"\r\n\r\n" + cuerpo)
        for parte in mensaje.iter_parts():
            nombre = parte.get_param("name", header="content-disposition")
            contenido = parte.get_payload(decode=True) or b""
            archivo = parte.get_filename()
            if archivo is None and nombre == "storageIds":
                archivos.append(soportes.get(contenido.decode(), {"campo": nombre, "nombre": contenido.decode()}))
            elif archivo is None:
                campos[str(nombre)] = contenido.decode("utf-8", errors="replace")
            else:
                archivos.append({"campo": nombre, "nombre": archivo, "tipo": parte.get_content_type(),
                                 "tamano_bytes": len(contenido), "sha256": hashlib.sha256(contenido).hexdigest()})
    cabeceras = {k: v for k, v in solicitud.headers.items() if k.lower() not in _SIN_MOSTRAR}
    return Carga(solicitud.method, str(solicitud.url), solicitud.url.path.removeprefix("/api"), cabeceras, campos,
                 archivos, solicitud_id)
