"""Cliente HTTP de SGDEA: token de Keycloak en caché, URLs por ambiente, TLS verificado y tiempos máximos."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from radicacion.campos.sgdea import CatalogoSGDEA, cargar_catalogo_sgdea

log = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

GRANTS = ("client_credentials", "password")
ALERTA_CONFIGURACION = "RAD-SGDEA-CONFIGURACION"
_ANTES_DE_ENVIAR = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
_SERVICIOS = ("api", "personas", "empresas")
_SOBRES = ("content", "data", "items", "resultados", "documentos")


class ErrorSGDEA(RuntimeError):
    """Falla de SGDEA. `clase` es un código estable para métricas."""
    clase = "error_sgdea"

    def __init__(self, operacion: str, estado: int | None = None) -> None:
        self.operacion = operacion
        self.estado = estado
        super().__init__(f"{self.clase} operacion={operacion} estado={estado}")


class SinConexion(ErrorSGDEA):
    """La solicitud no llegó a SGDEA (conexión, token no disponible): se puede repetir sin riesgo."""
    clase = "sin_conexion"


class RespuestaIncierta(ErrorSGDEA):
    """La solicitud pudo llegar y procesarse."""
    clase = "respuesta_incierta"


class ErrorConfiguracion(ErrorSGDEA):
    """Credenciales, permisos, ruta o URL inválidos: no se resuelve reintentando."""
    clase = "error_configuracion"


@dataclass(frozen=True)
class ConfigSGDEA:
    url: str
    token_url: str
    client_id: str
    grant: str = "client_credentials"
    client_secret: str | None = field(default=None, repr=False)
    usuario: str | None = None
    contrasena: str | None = field(default=None, repr=False)
    url_personas: str | None = None
    url_empresas: str | None = None
    scope: str | None = None
    timeout_s: float = 15.0
    timeout_radicacion_s: float = 60.0
    intentos_conexion: int = 2
    margen_token_s: float = 30.0

    def __post_init__(self) -> None:
        for nombre in ("url", "token_url", "url_personas", "url_empresas"):
            valor = getattr(self, nombre)
            if valor is not None and not _https(valor):
                raise ValueError(f"SGDEA: {nombre} debe ser una URL https sin credenciales")
        if not self.client_id:
            raise ValueError("SGDEA: falta el client id")
        if self.grant not in GRANTS:
            raise ValueError(f"SGDEA: tipo de grant no soportado ({', '.join(GRANTS)})")
        if self.grant == "client_credentials" and not self.client_secret:
            raise ValueError("SGDEA: client_credentials exige el secreto del cliente")
        if self.grant == "password" and not (self.usuario and self.contrasena):
            raise ValueError("SGDEA: el grant password exige usuario y contraseña")
        if self.intentos_conexion < 1 or self.timeout_s <= 0 or self.timeout_radicacion_s <= 0:
            raise ValueError("SGDEA: intentos y tiempos máximos deben ser positivos")


@dataclass(frozen=True)
class DocumentoSGDEA:
    id: str | None
    nombre: str


class ClienteSGDEA:
    def __init__(self, cfg: ConfigSGDEA, http: httpx.Client | None = None, catalogo: CatalogoSGDEA | None = None,
                 reloj: Callable[[], float] = time.monotonic) -> None:
        self.cfg = cfg
        self.catalogo = catalogo or cargar_catalogo_sgdea()
        self._http = http or httpx.Client(timeout=cfg.timeout_s, verify=True, follow_redirects=False)
        self._reloj = reloj
        self._candado = threading.Lock()
        self._token: str | None = None
        self._vence = 0.0

    def url(self, servicio: str, ruta: str, **parametros: object) -> str:
        """URL del servicio (api, personas, empresas) con los parámetros de la ruta codificados."""
        if servicio not in _SERVICIOS:
            raise ValueError(f"servicio SGDEA desconocido: {servicio}")
        base = {"api": self.cfg.url, "personas": self.cfg.url_personas or self.cfg.url,
                "empresas": self.cfg.url_empresas or self.cfg.url}[servicio]
        valores = {k: quote(str(v), safe="") for k, v in parametros.items()}
        if any(v in (".", "..") for v in valores.values()):
            # Un segmento de solo puntos cambiaría la ruta al normalizarla.
            raise ErrorSGDEA("ruta_invalida")
        return base.rstrip("/") + ruta.format(**valores)

    def solicitar(self, metodo: str, url: str, *, operacion: str, timeout: float | None = None,
                  cabeceras: Mapping[str, str] | None = None, **opciones: Any) -> httpx.Response:
        """Devuelve la respuesta (cualquier código salvo 401/403, que se reportan como `ErrorConfiguracion`)."""
        renovado = False
        fallas_conexion = 0
        while True:
            token = self._vigente()
            try:
                respuesta = self._http.request(metodo, url, headers={**(cabeceras or {}),
                                                                      "Authorization": f"Bearer {token}",
                                                                      "Accept": "application/json"},
                                               timeout=timeout or self.cfg.timeout_s, **opciones)
            except _ANTES_DE_ENVIAR:
                fallas_conexion += 1
                if fallas_conexion >= self.cfg.intentos_conexion:
                    raise SinConexion(operacion) from None
                continue
            except httpx.RequestError:
                raise RespuestaIncierta(operacion) from None
            if respuesta.status_code == 401 and not renovado:
                renovado = True
                self.invalidar_token()
                continue
            if respuesta.status_code in (401, 403):
                raise ErrorConfiguracion(operacion, respuesta.status_code)
            return respuesta

    def subir_firmado(self, url: str, contenido: bytes, tipo: str) -> int:
        """Carga a una URL firmada: sin credenciales y con el mismo tipo de contenido que se declaró al reservar."""
        if not _https(url):
            raise ErrorConfiguracion("subida_firmada")
        try:
            return self._http.put(url, content=contenido, headers={"Content-Type": tipo},
                                  timeout=self.cfg.timeout_radicacion_s).status_code
        except httpx.TransportError:
            raise SinConexion("subida_firmada") from None

    def invalidar_token(self) -> None:
        with self._candado:
            self._token, self._vence = None, 0.0

    def documentos_radicado(self, id_radicado: str) -> list[DocumentoSGDEA]:
        """Documentos que SGDEA tiene asociados a un radicado (incluye los que genera al radicar)."""
        ruta = self.catalogo.rutas.documentos_radicado
        respuesta = self.solicitar("GET", self.url("api", ruta, id=id_radicado), operacion="documentos_radicado")
        if respuesta.status_code != 200:
            raise ErrorSGDEA("documentos_radicado", respuesta.status_code)
        claves = self.catalogo.respuesta
        documentos: list[DocumentoSGDEA] = []
        for item in lista_registros(json_respuesta(respuesta, "documentos_radicado")):
            nombre = primero(item, claves.nombre_documento)
            if nombre:
                documentos.append(DocumentoSGDEA(primero(item, claves.id_documento), nombre))
        return documentos

    def _vigente(self) -> str:
        with self._candado:
            if self._token and self._reloj() < self._vence:
                return self._token
            self._token, self._vence = self._pedir_token()
            return self._token

    def _pedir_token(self) -> tuple[str, float]:
        cfg = self.cfg
        datos = {"grant_type": cfg.grant, "client_id": cfg.client_id}
        if cfg.client_secret:
            datos["client_secret"] = cfg.client_secret
        if cfg.grant == "password":
            datos.update(username=cfg.usuario or "", password=cfg.contrasena or "")
        if cfg.scope:
            datos["scope"] = cfg.scope
        try:
            respuesta = self._http.post(cfg.token_url, data=datos, timeout=cfg.timeout_s)
        except httpx.TransportError:
            raise SinConexion("token") from None
        if respuesta.status_code in (400, 401, 403, 404, 405):
            log.error("sgdea.error_configuracion operacion=token estado=%s", respuesta.status_code,
                      extra={"alerta": ALERTA_CONFIGURACION})
            raise ErrorConfiguracion("token", respuesta.status_code)
        if respuesta.status_code != 200:
            raise SinConexion("token", respuesta.status_code)
        try:
            cuerpo = respuesta.json()
        except ValueError:
            raise ErrorConfiguracion("token", respuesta.status_code) from None
        token = cuerpo.get("access_token") if isinstance(cuerpo, dict) else None
        if not isinstance(token, str) or not token:
            raise ErrorConfiguracion("token", respuesta.status_code)
        try:
            vigencia = float(cuerpo.get("expires_in", 60))
        except (TypeError, ValueError):
            vigencia = 60.0
        return token, self._reloj() + max(vigencia - cfg.margen_token_s, 1.0)


def primero(registro: object, claves: list[str] | tuple[str, ...]) -> str | None:
    """Primer valor de texto o número no vacío entre `claves` (ignora objetos, listas y booleanos)."""
    if not isinstance(registro, dict):
        return None
    for clave in claves:
        valor = registro.get(clave)
        if isinstance(valor, bool) or not isinstance(valor, (str, int, float)):
            continue
        texto = str(valor).strip()
        if texto and texto.lower() not in ("null", "none"):
            return texto
    return None


def json_respuesta(respuesta: httpx.Response, operacion: str) -> object:
    """Cuerpo JSON; uno inválido es una falla de SGDEA (sin exponer el contenido)."""
    try:
        return respuesta.json()
    except ValueError:
        raise ErrorSGDEA(operacion, respuesta.status_code) from None


def lista_registros(cuerpo: object) -> list[dict]:
    """Registros de una respuesta: una lista, un objeto con la lista en un sobre conocido o un objeto solo."""
    if isinstance(cuerpo, dict):
        sobre = next((cuerpo[k] for k in _SOBRES if isinstance(cuerpo.get(k), list)), None)
        cuerpo = sobre if sobre is not None else [cuerpo]
    return [r for r in cuerpo if isinstance(r, dict)] if isinstance(cuerpo, list) else []


def _https(url: str) -> bool:
    try:
        partes = urlsplit(url)
    except ValueError:
        return False
    return partes.scheme == "https" and bool(partes.hostname) and "@" not in partes.netloc
