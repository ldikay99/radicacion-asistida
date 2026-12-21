from __future__ import annotations

import hashlib
import re

from radicacion.config import Config
from radicacion.dominio.modelos import HallazgoSeguridad, ResultadoSeguridad, Solicitud
from radicacion.seguridad.archivos import MAX_MARCADO_EN_LINEA, MIME_TEXTO, detectar_mime, validar_anexo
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
                      validaciones: dict[tuple[str, str], list[HallazgoSeguridad]] | None = None,
                      texto_plano: str | None = None) -> ResultadoSeguridad:
    hallazgos: list[HallazgoSeguridad] = []
    bloqueados, cuarentena = _validar_anexos(solicitud, contenidos, cfg, hallazgos, validaciones)
    htmls = [(o, h) for o, h in (("html_cuerpo", html_cuerpo), ("cuerpo_html", _html_en_cuerpo(solicitud.cuerpo))) if h]
    lecturas = {origen: _leer_html(origen, html, cfg, hallazgos) for origen, html in htmls}
    textos = _textos_a_revisar(solicitud) + ([("cuerpo_texto_plano", texto_plano)] if texto_plano else [])
    for origen, texto in textos:
        hallazgos.extend(_hallazgos_instrucciones(origen, [d.codigo for d in analizar_instrucciones(texto)]))
    for origen, lectura in lecturas.items():
        if lectura is not None:
            hallazgos.extend(_hallazgos_instrucciones(origen, lectura[0]))
    hallazgos.extend(_hallazgos_en_uniones(solicitud, contenidos, bloqueados))
    visible = lecturas.get("html_cuerpo")
    hallazgos.extend(_hallazgos_texto_plano(texto_plano or solicitud.cuerpo, visible[1] if visible else None))
    urls = [u for _, texto in textos for u in extraer_urls(texto)]
    urls += [u for lectura in lecturas.values() if lectura for u in lectura[2]]
    urls += [u for lectura in lecturas.values() if lectura for u in lectura[3]]
    hallazgos.extend(_hallazgos_urls(urls))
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


def _textos_a_revisar(solicitud: Solicitud) -> list[tuple[str, str]]:
    textos: list[tuple[str, str]] = [("asunto", solicitud.asunto or ""), ("cuerpo", solicitud.cuerpo)]
    textos += [(f"campo:{_corto(k)}", f"{k}: {v}") for k, v in solicitud.campos.items()]
    textos += [(f"nombre_anexo:{a.id}", a.nombre) for a in solicitud.anexos]
    return [(o, t) for o, t in textos if t]


LecturaHtml = tuple[list[str], str, list[str], list[str]]


def analizar_html_cuerpo(html: str) -> LecturaHtml:
    from radicacion.p1_recepcion.formatos.html import html_a_texto

    texto, _ = texto_de_html(html)
    junto = texto + "\n" + html
    return [d.codigo for d in analizar_instrucciones(junto)], html_a_texto(html), extraer_urls(junto), \
        enlaces_de_html(html)


def _leer_html(origen: str, html: str, cfg: Config, hallazgos: list[HallazgoSeguridad]) -> LecturaHtml | None:
    if len(html) <= MAX_MARCADO_EN_LINEA:
        return analizar_html_cuerpo(html)
    from radicacion.p1_recepcion.formatos import aislamiento

    try:
        return aislamiento.ejecutar_aislado(cfg, analizar_html_cuerpo, html, tiempo_maximo=cfg.tiempo_maximo_documento_s)
    except (aislamiento.LimiteExcedido, MemoryError):
        hallazgos.append(HallazgoSeguridad(codigo="instruccion_oculta", severidad="advertencia",
                                           detalle=f"{origen} no inspeccionable dentro de los límites"))
        return None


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


def _hallazgos_texto_plano(cuerpo: str, visible_html: str | None) -> list[HallazgoSeguridad]:
    if visible_html is None or not (cuerpo or "").strip() or not datos_solo_en_texto_plano(cuerpo, visible_html):
        return []
    return [HallazgoSeguridad(codigo="instruccion_oculta", severidad="advertencia",
                              detalle="texto_plano_con_datos_que_el_html_no_muestra en cuerpo")]


def _html_en_cuerpo(cuerpo: str) -> str | None:
    return cuerpo if _RE_PARECE_HTML.search(cuerpo or "") else None


def _corto(texto: str) -> str:
    return enmascarar(texto)[:40]


def _hallazgos_instrucciones(origen: str, codigos: list[str]) -> list[HallazgoSeguridad]:
    return [HallazgoSeguridad(codigo="texto_oculto_correo", severidad="informativo", detalle=f"{c} en {origen}")
            if c == "html_texto_oculto" else
            HallazgoSeguridad(codigo="instruccion_oculta", severidad="advertencia", detalle=f"{c} en {origen}")
            for c in codigos]


def _hallazgos_urls(urls: list[str]) -> list[HallazgoSeguridad]:
    return [HallazgoSeguridad(codigo="enlace_externo", severidad="informativo", detalle=enmascarar(url)[:200])
            for url in dict.fromkeys(urls)
            if not url.startswith(("#", "cid:", "mailto:")) and not url_permitida(url, DOMINIOS_PERMITIDOS)]
