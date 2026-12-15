"""Correo como anexo."""
from __future__ import annotations

from radicacion.p1_recepcion.correo import CorreoParseado, MensajeDanado, parsear_correo, parsear_msg
from radicacion.p1_recepcion.formatos.base import (
    Aviso,
    Contexto,
    Danado,
    DocumentoExtraido,
    Estado,
    Formato,
    PaginaExtraida,
)
from radicacion.p1_recepcion.formatos.despacho import extraer_hijo, incorporar_hijo
from radicacion.p1_recepcion.formatos.firmados import FirmasDeHijos

MIME_EML = "message/rfc822"
MIME_MSG = "application/vnd.ms-outlook"


def extraer_eml(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    return paginas_correo(parsear_correo(contenido), ctx)


def extraer_msg(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    try:
        correo = parsear_msg(contenido)
    except MensajeDanado as e:
        raise Danado(str(e)) from e
    return paginas_correo(correo, ctx)


def _encabezado(correo: CorreoParseado) -> str:
    """Quién lo envió, cuándo y con qué asunto, como lo mostraría un lector de correo (nunca las cabeceras técnicas)."""
    nombre = " ".join((correo.remitente_nombre or "").split())
    de = f"{nombre} <{correo.remitente}>" if nombre and correo.remitente else nombre or correo.remitente
    return "\n".join(f"{etiqueta}: {valor}" for etiqueta, valor in (
        ("De", de), ("Fecha", correo.fecha), ("Asunto", correo.asunto)) if valor)


def interno(contenido: bytes, mime: str, indice: int) -> tuple[str, bytes] | None:
    """Nombre y contenido del adjunto número `indice` (la numeración de `paginas_correo`)."""
    try:
        correo = parsear_msg(contenido) if mime == MIME_MSG else parsear_correo(contenido)
    except (MensajeDanado, ValueError):
        return None
    adjuntos = correo.adjuntos
    return (adjuntos[indice - 1].nombre, adjuntos[indice - 1].contenido) if 0 < indice <= len(adjuntos) else None


def paginas_correo(correo: CorreoParseado, ctx: Contexto) -> DocumentoExtraido:
    resultado = DocumentoExtraido(total_paginas=1)
    if ctx.inicio:
        resultado.paginas.append(PaginaExtraida(1, "\n\n".join(p for p in (_encabezado(correo), correo.cuerpo)
                                                               if p.strip())))
    indice = 0
    firmas_hijos = FirmasDeHijos(ctx)
    for adjunto in correo.adjuntos:
        indice += 1
        hijo = extraer_hijo(adjunto.nombre, adjunto.contenido, ctx)
        incorporar_hijo(resultado, hijo, str(indice), adjunto.nombre, ctx)
        firmas_hijos.agregar(str(indice), adjunto.nombre, adjunto.contenido, hijo)
    resultado.avisos += firmas_hijos.avisos()
    for nombre, interno in correo.incrustados:
        indice += 1
        if ctx.profundidad + 1 > ctx.cfg.max_profundidad_contenedores:
            hijo = DocumentoExtraido(Estado.EXCEDIDO, "profundidad_de_contenedores")
        else:
            hijo = paginas_correo(interno, ctx.derivado(profundidad=ctx.profundidad + 1, nombre=nombre))
        incorporar_hijo(resultado, hijo, str(indice), nombre, ctx)
    if ctx.inicio:
        for nombre, motivo in correo.omitidos:
            indice += 1
            resultado.avisos.append(Aviso(Estado.NO_SOPORTADO.value, f"{motivo}: {nombre[:80]}", str(indice)))
    return resultado


FORMATOS = (
    Formato("eml", frozenset({MIME_EML}), extraer_eml, paginado=True),
    Formato("msg", frozenset({MIME_MSG}), extraer_msg, paginado=True),
)
