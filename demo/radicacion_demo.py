"""Radicación de la demostración: arma la solicitud exacta que se enviaría a SGDEA y la detiene antes de salir."""
from __future__ import annotations

import hashlib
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
from radicacion.puertos import AlmacenDocumentos, RegistroAuditoria
from radicacion.reglas.catalogo import Catalogo

MOTIVO_DEMO = "demostracion_envio_desactivado"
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
    almacen: AlmacenDocumentos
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
        self._real = RadicacionSGDEA(cliente, self.almacen, self.catalogo, parametros, motivos_bloqueo=motivos)
        self._solicitud_actual: str | None = None

    def radicar(self, caso: Caso, solicitud: Solicitud) -> ResultadoRadicacion:
        with self._candado:
            self._solicitud_actual = solicitud.id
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
        if solicitud.method != "POST":
            self.intentos_de_salida += 1
            raise EnvioDetenido()
        self.cargas.append(_carga(solicitud, self._solicitud_actual))
        raise EnvioDetenido()


def _carga(solicitud: httpx.Request, solicitud_id: str | None) -> Carga:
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
            if archivo is None:
                campos[str(nombre)] = contenido.decode("utf-8", errors="replace")
            else:
                archivos.append({"campo": nombre, "nombre": archivo, "tipo": parte.get_content_type(),
                                 "tamano_bytes": len(contenido), "sha256": hashlib.sha256(contenido).hexdigest()})
    cabeceras = {k: v for k, v in solicitud.headers.items() if k.lower() not in _SIN_MOSTRAR}
    return Carga(solicitud.method, str(solicitud.url), solicitud.url.path.removeprefix("/api"), cabeceras, campos,
                 archivos, solicitud_id)
