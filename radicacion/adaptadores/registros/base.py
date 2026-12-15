"""Base de los registros públicos consultados por HTTP, sin navegador."""
from __future__ import annotations

import json
import logging
import re
import threading
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Self

import httpx
from lxml import etree
from lxml import html as lxml_html

from radicacion.puertos import (
    EmpresaVerificada,
    PersonaVerificada,
    ResolutorCaptcha,
    ResultadoVerificacion,
)
from radicacion.texto import colapsar_espacios
from radicacion.transversal.resiliencia import CircuitoAbierto, CortaCircuitos

log = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

AGENTE = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
_PARSER = lxml_html.HTMLParser(encoding="utf-8", no_network=True, remove_comments=True, remove_pis=True)
_SIN_TEXTO = ("script", "style", "noscript", "template", "iframe", "object", "embed")
_MANTENIMIENTO = re.compile(r"mantenimiento|proceso\s+de\s+actualizaci[oó]n|fuera\s+de\s+servicio|"
                            r"temporalmente\s+(?:no\s+disponible|fuera)|"
                            r"servicio\s+no\s+(?:est[aá]\s+)?disponible|intente\s+(?:de\s+nuevo\s+)?m[aá]s\s+tarde",
                            re.IGNORECASE)
_NOMBRE = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ][A-Za-zÁÉÍÓÚÜÑáéíóúüñ' .\-]{0,119}")
_RAZON_SOCIAL = re.compile(r"[0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ][0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ' .,&()/\-]{0,249}")


class RegistroNoDisponible(RuntimeError):
    """La fuente no dio una respuesta utilizable. El mensaje es un código estable, sin datos de la consulta."""


class CaptchaNoResuelto(RuntimeError):
    """El reto de la fuente no se pudo resolver."""


@dataclass(frozen=True)
class ConfigRegistro:
    timeout_s: float = 15.0
    max_bytes: int = 2_000_000
    max_redirecciones: int = 5
    ip_salida: str | None = None
    token_aplicacion: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Pagina:
    estado: int
    contenido: bytes
    tipo: str
    codificacion: str | None = None
    url: str = ""

    def texto(self) -> str:
        return self.contenido.decode(self.codificacion or "utf-8", errors="replace")

    def html(self) -> etree._Element:
        return html_seguro(self.texto())

    def json(self) -> Any:
        try:
            return json.loads(self.texto())
        except ValueError:
            raise RegistroNoDisponible("json_invalido") from None


def html_seguro(texto: str) -> etree._Element:
    """Árbol de la página sin red ni comentarios, y sin los elementos que pueden llevar código."""
    try:
        raiz = lxml_html.document_fromstring(texto.encode("utf-8", errors="replace"), parser=_PARSER)
    except (etree.ParserError, ValueError):
        raise RegistroNoDisponible("html_invalido") from None
    etree.strip_elements(raiz, *_SIN_TEXTO, with_tail=False)
    return raiz


def texto_de(nodo: Any) -> str:
    """Texto visible de un nodo (o de una lista de nodos), con los espacios colapsados."""
    if isinstance(nodo, list):
        return colapsar_espacios(" ".join(texto_de(n) for n in nodo))
    if isinstance(nodo, str):
        return colapsar_espacios(nodo)
    return colapsar_espacios(nodo.text_content()) if nodo is not None else ""


def en_mantenimiento(texto: str) -> bool:
    return bool(_MANTENIMIENTO.search(texto or ""))


def nombre_valido(texto: str | None) -> str | None:
    """Nombres o apellidos: letras, espacios, apóstrofos, puntos y guiones; hasta 120 caracteres."""
    limpio = colapsar_espacios(texto or "")
    return limpio if limpio and _NOMBRE.fullmatch(limpio) else None


def razon_social_valida(texto: str | None) -> str | None:
    limpio = colapsar_espacios(texto or "")
    return limpio if limpio and _RAZON_SOCIAL.fullmatch(limpio) else None


class SesionRegistro:
    """Una consulta a una fuente: cookies propias y solo los hosts de la fuente."""

    def __init__(self, hosts: frozenset[str], cfg: ConfigRegistro,
                 transporte: httpx.BaseTransport | None = None) -> None:
        self._hosts = hosts
        self._max_bytes = cfg.max_bytes
        self._max_redirecciones = cfg.max_redirecciones
        self._http = httpx.Client(timeout=cfg.timeout_s, verify=True, follow_redirects=False, transport=transporte,
                                  headers={"User-Agent": AGENTE, "Accept-Language": "es-CO,es;q=0.9"})

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self._http.close()

    def obtener(self, url: str, params: Mapping[str, str] | None = None,
                cabeceras: Mapping[str, str] | None = None) -> Pagina:
        return self._pedir("GET", url, params=params, headers=cabeceras)

    def enviar(self, url: str, datos: Mapping[str, str] | None = None, json_: Any = None,
               cabeceras: Mapping[str, str] | None = None) -> Pagina:
        return self._pedir("POST", url, data=datos, json=json_, headers=cabeceras)

    def _pedir(self, metodo: str, url: str, **opciones: Any) -> Pagina:
        destino = httpx.URL(url)
        try:
            for _ in range(self._max_redirecciones + 1):
                self._permitido(destino)
                with self._http.stream(metodo, destino, **opciones) as respuesta:
                    if respuesta.is_redirect:
                        destino = destino.join(respuesta.headers.get("location", ""))
                        if respuesta.status_code in (301, 302, 303):
                            metodo = "GET"
                            opciones = {"headers": opciones.get("headers")}
                        else:
                            opciones.pop("params", None)
                        continue
                    pagina = self._leer(respuesta, destino)
                break
            else:
                raise RegistroNoDisponible("redirecciones")
        except httpx.TimeoutException:
            raise RegistroNoDisponible("tiempo_agotado") from None
        except httpx.HTTPError as error:
            raise RegistroNoDisponible(f"red_{type(error).__name__}") from None
        if pagina.estado != 200 and "html" in pagina.tipo and en_mantenimiento(texto_de(pagina.html())):
            raise RegistroNoDisponible("mantenimiento")
        return pagina

    def _permitido(self, destino: httpx.URL) -> None:
        if destino.scheme != "https" or destino.host not in self._hosts:
            raise RegistroNoDisponible("destino_no_permitido")

    def _leer(self, respuesta: httpx.Response, destino: httpx.URL) -> Pagina:
        if respuesta.status_code == 429 or respuesta.status_code >= 500:
            raise RegistroNoDisponible(f"http_{respuesta.status_code}")
        contenido = bytearray()
        for parte in respuesta.iter_bytes():
            contenido += parte
            if len(contenido) > self._max_bytes:
                raise RegistroNoDisponible("respuesta_demasiado_grande")
        return Pagina(respuesta.status_code, bytes(contenido), respuesta.headers.get("content-type", ""),
                      respuesta.encoding, str(destino.copy_with(query=None)))


class _FuenteHTTP(ABC):
    """Lo común a las fuentes: sesión por consulta, corta-circuitos y captcha."""
    nombre: str
    hosts: frozenset[str]
    usa_captcha: bool = False
    concurrencia: int | None = None

    def __init__(self, cfg: ConfigRegistro | None = None, circuito: CortaCircuitos | None = None,
                 captcha: ResolutorCaptcha | None = None, transporte: httpx.BaseTransport | None = None) -> None:
        self._cfg = cfg or ConfigRegistro()
        self._circuito = circuito or CortaCircuitos(nombre=f"registro_{self.nombre}",
                                                    excepciones=(RegistroNoDisponible,))
        self._captcha = captcha
        self._transporte = transporte
        self._turnos = threading.BoundedSemaphore(self.concurrencia) if self.concurrencia else None

    def _sesion(self) -> SesionRegistro:
        return SesionRegistro(self.hosts, self._cfg, self._transporte)

    @staticmethod
    def _no_reconocida(pagina: Pagina) -> RegistroNoDisponible:
        """Error para una página sin la estructura esperada: mantenimiento si lo anuncia."""
        texto = texto_de(pagina.html()) if "html" in pagina.tipo else pagina.texto()
        return RegistroNoDisponible("mantenimiento" if en_mantenimiento(texto) else "respuesta_no_reconocida")

    def _token(self, tipo_reto: str, sitekey: str, url: str, accion: str | None = None) -> str:
        token = self._captcha.resolver(tipo_reto, sitekey, url, accion) if self._captcha else None
        if not token:
            raise CaptchaNoResuelto(tipo_reto)
        return token

    def _protegido(self, funcion, *argumentos: str) -> Any:
        """Resultado de la consulta, o None si la fuente no está disponible (con el código en el registro)."""
        try:
            if self._turnos is None:
                return self._circuito.llamar(funcion, *argumentos)
            with self._turnos:
                return self._circuito.llamar(funcion, *argumentos)
        except CircuitoAbierto:
            codigo = "circuito_abierto"
        except RegistroNoDisponible as error:
            codigo = str(error)
        except CaptchaNoResuelto:
            codigo = "captcha_no_resuelto"
        log.warning("verificacion fuente=%s no_disponible codigo=%s", self.nombre, codigo)
        return None


class FuentePersonasHTTP(_FuenteHTTP):
    """Fuente de personas."""
    tipos: frozenset[str]

    def admite(self, tipo: str) -> bool:
        return tipo in self.tipos

    def consultar(self, tipo: str, numero: str) -> PersonaVerificada:
        if not self.admite(tipo):
            return PersonaVerificada(ResultadoVerificacion.NO_DISPONIBLE)
        respuesta = self._protegido(self._en_sesion, tipo, numero)
        return respuesta or PersonaVerificada(ResultadoVerificacion.NO_DISPONIBLE)

    def _en_sesion(self, tipo: str, numero: str) -> PersonaVerificada:
        with self._sesion() as sesion:
            return self._consultar(sesion, tipo, numero)

    @abstractmethod
    def _consultar(self, sesion: SesionRegistro, tipo: str, numero: str) -> PersonaVerificada: ...

    def _registrada(self, tipo: str, nombres: str | None, apellidos: str | None) -> PersonaVerificada:
        """Persona encontrada; sin nombres o apellidos con forma de nombre, la respuesta no se reconoce."""
        nombres, apellidos = nombre_valido(nombres), nombre_valido(apellidos)
        if not nombres and not apellidos:
            raise RegistroNoDisponible("respuesta_no_reconocida")
        return PersonaVerificada(ResultadoVerificacion.REGISTRADA, tipo=tipo, nombres=nombres, apellidos=apellidos,
                                 fuente=self.nombre)

    def _no_registrada(self) -> PersonaVerificada:
        return PersonaVerificada(ResultadoVerificacion.NO_REGISTRADA, fuente=self.nombre)

    def _documento_existe(self, tipo: str, vigencia: str) -> PersonaVerificada:
        """El documento existe, sin nombres: confirma el número, no la identidad."""
        return PersonaVerificada(ResultadoVerificacion.REGISTRADA, tipo=tipo, fuente=self.nombre, vigencia=vigencia)


class FuenteEmpresasHTTP(_FuenteHTTP):
    """Fuente de empresas. Una subclase define `nombre`, `hosts` y `_consultar` (mismas reglas que las personas)."""

    def consultar(self, nit: str) -> EmpresaVerificada:
        respuesta = self._protegido(self._en_sesion, nit)
        return respuesta or EmpresaVerificada(ResultadoVerificacion.NO_DISPONIBLE)

    def _en_sesion(self, nit: str) -> EmpresaVerificada:
        with self._sesion() as sesion:
            return self._consultar(sesion, nit)

    @abstractmethod
    def _consultar(self, sesion: SesionRegistro, nit: str) -> EmpresaVerificada: ...

    def _registrada(self, razon_social: str | None, estado: str | None) -> EmpresaVerificada:
        razon = razon_social_valida(razon_social)
        if not razon:
            raise RegistroNoDisponible("respuesta_no_reconocida")
        codigo = colapsar_espacios(estado or "").casefold() or None
        return EmpresaVerificada(ResultadoVerificacion.REGISTRADA, razon_social=razon,
                                 estado=codigo if codigo and len(codigo) <= 40 else None, fuente=self.nombre)

    def _no_registrada(self) -> EmpresaVerificada:
        return EmpresaVerificada(ResultadoVerificacion.NO_REGISTRADA, fuente=self.nombre)
