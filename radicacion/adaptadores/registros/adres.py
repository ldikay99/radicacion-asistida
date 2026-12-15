"""ADRES · Base de Datos Única de Afiliados (BDUA): nombres y apellidos por tipo y número de documento."""
from __future__ import annotations

import re
from dataclasses import dataclass

from lxml import etree

from radicacion.adaptadores.registros.base import (
    FuentePersonasHTTP,
    Pagina,
    RegistroNoDisponible,
    SesionRegistro,
    html_seguro,
    texto_de,
)
from radicacion.campos import clave_documento
from radicacion.puertos import PersonaVerificada
from radicacion.texto import plegar

URL_FORMULARIO = "https://aplicaciones2.adres.gov.co/BDUA_Internet/Pages/ConsultarAfiliadoWeb_2.aspx"
ORIGEN = "https://aplicaciones2.adres.gov.co"
REFERENCIA = "https://servicios2.adres.gov.co/"
TIPOS = frozenset({"CC", "TI", "CE", "PA", "RC", "CN", "AS", "MS", "CD", "SC", "PE", "PT", "PC"})

_DETALLE = re.compile(r"window\.open\(\s*'(RespuestaConsulta\.aspx\?tokenId=[0-9A-Za-z%/+=_.\-]{1,200})'")
_NO_ENCONTRADA = re.compile(r"no\s+se\s+encuentra|no\s+se\s+encontr|no\s+(?:existe|registra)")
_ETIQUETAS = {"tipo de identificacion": "tipo", "numero de identificacion": "numero", "nombres": "nombres",
              "apellidos": "apellidos"}

ENCONTRADA = "encontrada"
NO_ENCONTRADA = "no_encontrada"
DETALLE = "detalle"
VALIDACION = "validacion_rechazada"
NO_RECONOCIDA = "respuesta_no_reconocida"
NUMERO_DISTINTO = "numero_distinto"


@dataclass(frozen=True)
class Lectura:
    """Lo que dice una página de respuesta de la ADRES."""
    estado: str
    nombres: str | None = None
    apellidos: str | None = None
    tipo: str | None = None
    detalle: str | None = None


def interpretar(pagina: str, url: str = URL_FORMULARIO, numero: str | None = None) -> Lectura:
    """En orden: tabla `GridViewBasica` con NOMBRES/APELLIDOS (encontrada, si el número es el consultado)."""
    raiz = html_seguro(pagina)
    datos = _datos_basicos(raiz)
    if datos.get("nombres") or datos.get("apellidos"):
        if numero is not None and clave_documento(datos.get("numero") or "") != clave_documento(numero):
            return Lectura(NUMERO_DISTINTO)
        return Lectura(ENCONTRADA, datos.get("nombres"), datos.get("apellidos"), (datos.get("tipo") or "").upper()
                       or None)
    panel = plegar(texto_de(raiz.xpath("//*[@id='PanelNoAfiliado' or @id='lblError']")))
    if _NO_ENCONTRADA.search(panel):
        return Lectura(NO_ENCONTRADA)
    enlace = _DETALLE.search(pagina)
    if enlace:
        return Lectura(DETALLE, detalle=_unir(url, enlace.group(1)))
    if texto_de(raiz.xpath("//span[@id='Error']")):
        return Lectura(VALIDACION)
    return Lectura(NO_RECONOCIDA)


def _datos_basicos(raiz: etree._Element) -> dict[str, str]:
    """Filas `etiqueta | dato` de la tabla de datos básicos: solo tipo, número, nombres y apellidos."""
    datos: dict[str, str] = {}
    for fila in raiz.xpath("//table[@id='GridViewBasica']//tr"):
        celdas = fila.xpath("./td")
        if len(celdas) < 2:
            continue
        clave = _ETIQUETAS.get(plegar(texto_de(celdas[0])).strip(" :"))
        if clave and clave not in datos:
            datos[clave] = texto_de(celdas[1])
    return datos


def _unir(base: str, relativa: str) -> str:
    return base.rsplit("/", 1)[0] + "/" + relativa


class RegistroADRES(FuentePersonasHTTP):
    nombre = "adres"
    hosts = frozenset({"aplicaciones2.adres.gov.co"})
    tipos = TIPOS
    concurrencia = 2

    def _consultar(self, sesion: SesionRegistro, tipo: str, numero: str) -> PersonaVerificada:
        formulario = sesion.obtener(URL_FORMULARIO, cabeceras={"Referer": REFERENCIA})
        if formulario.estado != 200 or "cortinaweb" in formulario.url.lower():
            raise RegistroNoDisponible("mantenimiento")
        respuesta = sesion.enviar(URL_FORMULARIO, {
            **_ocultos(formulario), "__EVENTTARGET": "btnConsultar", "__EVENTARGUMENT": "", "__LASTFOCUS": "",
            "tipoDoc": tipo, "txtNumDoc": numero, "recaptchaToken": ""},
            cabeceras={"Origin": ORIGEN, "Referer": URL_FORMULARIO})
        lectura = self._lectura(respuesta, numero)
        if lectura.estado == DETALLE:
            lectura = self._lectura(sesion.obtener(lectura.detalle, cabeceras={"Referer": URL_FORMULARIO}), numero)
        if lectura.estado == ENCONTRADA:
            return self._registrada(lectura.tipo if lectura.tipo in TIPOS else tipo, lectura.nombres,
                                    lectura.apellidos)
        if lectura.estado == NO_ENCONTRADA:
            return self._no_registrada()
        raise RegistroNoDisponible(lectura.estado if lectura.estado in (VALIDACION, NUMERO_DISTINTO)
                                   else NO_RECONOCIDA)

    def _lectura(self, pagina: Pagina, numero: str) -> Lectura:
        if pagina.estado != 200:
            raise self._no_reconocida(pagina)
        return interpretar(pagina.texto(), pagina.url or URL_FORMULARIO, numero)


def _ocultos(formulario: Pagina) -> dict[str, str]:
    raiz = formulario.html()
    campos = {e.get("name"): e.get("value") or "" for e in raiz.xpath("//form//input[@type='hidden'][@name]")
              if e.get("name") != "recaptchaToken"}
    if "__VIEWSTATE" not in campos or "__EVENTVALIDATION" not in campos:
        raise RegistroNoDisponible("mantenimiento" if "actualizaci" in plegar(texto_de(raiz)) else NO_RECONOCIDA)
    return campos
