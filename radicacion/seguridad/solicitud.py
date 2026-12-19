from __future__ import annotations

import hashlib
import re

from radicacion.config import Config
from radicacion.dominio.modelos import HallazgoSeguridad, ResultadoSeguridad, Solicitud
from radicacion.seguridad.archivos import MIME_TEXTO, detectar_mime, validar_anexo
from radicacion.seguridad.instrucciones import (
    analizar_instrucciones,
    datos_solo_en_texto_plano,
    enlaces_de_html,
    texto_de_html,
)
from radicacion.seguridad.pii import enmascarar
from radicacion.seguridad.urls import DOMINIOS_PERMITIDOS, extraer_urls, url_permitida

_UNION = 400
_RE_PARECE_HTML = re.compile(r"<\s*(html|body|div|span|p|table|font|style|a\s)[^<>]*>", re.IGNORECASE)


def validar_solicitud(solicitud: Solicitud, contenidos: dict[str, bytes], cfg: Config,
                      html_cuerpo: str | None = None,
                      validaciones: dict[tuple[str, str], list[HallazgoSeguridad]] | None = None) -> ResultadoSeguridad:
    """contenidos: id de anexo -> bytes. html_cuerpo: versión HTML del cuerpo, si el canal la entrega."""
    hallazgos: list[HallazgoSeguridad] = []
    bloqueados, cuarentena = _validar_anexos(solicitud, contenidos, cfg, hallazgos, validaciones)
    textos = _textos_a_revisar(solicitud, html_cuerpo)
    for origen, texto in textos:
        hallazgos.extend(_hallazgos_instrucciones(origen, texto))
    hallazgos.extend(_hallazgos_en_uniones(solicitud, contenidos, bloqueados))
    hallazgos.extend(_hallazgos_texto_plano(solicitud.cuerpo, html_cuerpo))
    hallazgos.extend(_hallazgos_urls(textos, html_cuerpo, solicitud.cuerpo, cfg))
    return ResultadoSeguridad(hallazgos=hallazgos, anexos_bloqueados=bloqueados, anexos_en_cuarentena=cuarentena)


def _validar_anexos(solicitud: Solicitud, contenidos: dict[str, bytes], cfg: Config, hallazgos: list[HallazgoSeguridad],
                    validaciones: dict[tuple[str, str], list[HallazgoSeguridad]] | None
                    ) -> tuple[list[str], list[str]]:
    """Valida cada anexo; los que exceden la cantidad o el tamaño total se bloquean sin abrirlos."""
    bloqueados: list[str] = []
    cuarentena: list[str] = []
    acumulado = 0
    limite_total = cfg.tamano_maximo_total_mb * 1024 * 1024
    for posicion, anexo in enumerate(solicitud.anexos):
        contenido = contenidos.get(anexo.id, b"")
        acumulado += len(contenido)
        h = _limites_solicitud(posicion, acumulado, limite_total, anexo.id, cfg)
        if not h:
            h = validar_anexo(anexo.nombre, contenido, cfg, anexo.id, renombrable=True)
            if validaciones is not None:
                validaciones[(hashlib.sha256(contenido).hexdigest(), anexo.nombre)] = list(h)
        if anexo.id not in contenidos:
            h.append(HallazgoSeguridad(codigo="anexo_sin_contenido", severidad="advertencia",
                                       detalle="el canal no entregó los bytes", anexo_id=anexo.id))
        hallazgos.extend(h)
        if any(x.severidad == "bloqueante" for x in h):
            bloqueados.append(anexo.id)
        elif any(x.severidad == "cuarentena" for x in h):
            cuarentena.append(anexo.id)
    return bloqueados, cuarentena


def _limites_solicitud(posicion: int, acumulado: int, limite_total: int, anexo_id: str,
                       cfg: Config) -> list[HallazgoSeguridad]:
    if posicion >= cfg.max_anexos:
        return [HallazgoSeguridad(codigo="demasiados_anexos", severidad="bloqueante",
                                  detalle=f"anexo {posicion + 1} supera el máximo de {cfg.max_anexos}", anexo_id=anexo_id)]
    if acumulado > limite_total:
        return [HallazgoSeguridad(codigo="tamano_total_excedido", severidad="bloqueante",
                                  detalle=f"acumulado {acumulado} bytes", anexo_id=anexo_id)]
    return []


def _textos_a_revisar(solicitud: Solicitud, html_cuerpo: str | None) -> list[tuple[str, str]]:
    """Asunto, cuerpo, campos, nombres de anexos y HTML del cuerpo, completos (el detector es lineal)."""
    textos: list[tuple[str, str]] = [("asunto", solicitud.asunto or ""), ("cuerpo", solicitud.cuerpo)]
    textos += [(f"campo:{_corto(k)}", f"{k}: {v}") for k, v in solicitud.campos.items()]
    textos += [(f"nombre_anexo:{a.id}", a.nombre) for a in solicitud.anexos]
    for origen, html in (("html_cuerpo", html_cuerpo), ("cuerpo_html", _html_en_cuerpo(solicitud.cuerpo))):
        if html:
            texto, _ = texto_de_html(html)
            textos.append((origen, texto + "\n" + html))
    return [(o, t) for o, t in textos if t]


def _hallazgos_en_uniones(solicitud: Solicitud, contenidos: dict[str, bytes],
                          bloqueados: list[str]) -> list[HallazgoSeguridad]:
    from radicacion.p1_recepcion.formatos.texto import decodificar

    final = (solicitud.cuerpo or "")[-_UNION:]
    if not final.strip():
        return []
    previos = {d.codigo for d in analizar_instrucciones(final)}
    hallazgos: list[HallazgoSeguridad] = []
    for anexo in solicitud.anexos:
        contenido = contenidos.get(anexo.id)
        if anexo.id in bloqueados or not contenido or detectar_mime(contenido, anexo.nombre) != MIME_TEXTO:
            continue
        inicio = decodificar(contenido[:4 * _UNION])[:_UNION]
        nuevos = {d.codigo for d in analizar_instrucciones(f"{final} {inicio}")}
        nuevos -= previos | {d.codigo for d in analizar_instrucciones(inicio)}
        hallazgos += [HallazgoSeguridad(codigo="instruccion_oculta", severidad="advertencia",
                                        detalle=f"{codigo} en cuerpo+anexo:{anexo.id}", anexo_id=anexo.id)
                      for codigo in sorted(nuevos)]
    return hallazgos


def _hallazgos_texto_plano(cuerpo: str, html_cuerpo: str | None) -> list[HallazgoSeguridad]:
    from radicacion.p1_recepcion.formatos.html import html_a_texto

    if not html_cuerpo or not (cuerpo or "").strip() or not datos_solo_en_texto_plano(cuerpo, html_a_texto(html_cuerpo)):
        return []
    return [HallazgoSeguridad(codigo="instruccion_oculta", severidad="advertencia",
                              detalle="texto_plano_con_datos_que_el_html_no_muestra en cuerpo")]


def _html_en_cuerpo(cuerpo: str) -> str | None:
    return cuerpo if _RE_PARECE_HTML.search(cuerpo or "") else None


def _corto(texto: str) -> str:
    return enmascarar(texto)[:40]


def _hallazgos_instrucciones(origen: str, texto: str) -> list[HallazgoSeguridad]:
    return [HallazgoSeguridad(codigo="texto_oculto_correo", severidad="informativo", detalle=f"{d.codigo} en {origen}")
            if d.codigo == "html_texto_oculto" else
            HallazgoSeguridad(codigo="instruccion_oculta", severidad="advertencia", detalle=f"{d.codigo} en {origen}")
            for d in analizar_instrucciones(texto)]


def _hallazgos_urls(textos: list[tuple[str, str]], html_cuerpo: str | None, cuerpo: str,
                    cfg: Config) -> list[HallazgoSeguridad]:
    urls: list[str] = []
    for _, texto in textos:
        urls.extend(extraer_urls(texto))
    for html in (html_cuerpo, _html_en_cuerpo(cuerpo)):
        if html:
            urls.extend(enlaces_de_html(html))
    return [HallazgoSeguridad(codigo="enlace_externo", severidad="informativo", detalle=enmascarar(url)[:200])
            for url in dict.fromkeys(urls)
            if not url.startswith(("#", "cid:", "mailto:")) and not url_permitida(url, DOMINIOS_PERMITIDOS)]
