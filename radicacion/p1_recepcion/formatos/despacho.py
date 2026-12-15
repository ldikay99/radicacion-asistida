from __future__ import annotations

import hashlib
import logging
from datetime import datetime
from functools import cache

from PIL import Image

from radicacion.config import Config
from radicacion.p1_recepcion.formatos.base import (
    CONTENIDO_NEUTRALIZADO,
    DESBLOQUEADO,
    Aviso,
    Contexto,
    DocumentoExtraido,
    ErrorFormato,
    Estado,
    Formato,
)

log = logging.getLogger(__name__)


@cache
def formatos() -> dict[str, Formato]:
    from radicacion.p1_recepcion.formatos import (
        comprimidos,
        correo,
        excel,
        firmados,
        html,
        imagenes,
        iwork,
        odf,
        office_antiguo,
        ofimatica,
        pdf,
        rtf,
        texto,
    )

    registro: dict[str, Formato] = {}
    for modulo in (pdf, imagenes, ofimatica, excel, office_antiguo, odf, iwork, rtf, texto, html, correo, firmados,
                   comprimidos):
        for formato in modulo.FORMATOS:
            registro.update(dict.fromkeys(formato.mimes, formato))
    return registro


def es_paginado(mime: str | None) -> bool:
    formato = formatos().get(mime or "")
    return bool(formato and formato.paginado)


def por_bloques(mime: str | None) -> bool:
    formato = formatos().get(mime or "")
    return bool(formato and formato.por_bloques)


def extraer(contenido: bytes, mime: str, ctx: Contexto) -> DocumentoExtraido:
    """Extrae con el formato registrado. Nunca lanza por el contenido: lo convierte en un estado."""
    formato = formatos().get(mime)
    if formato is None:
        return DocumentoExtraido(Estado.NO_SOPORTADO, f"formato_no_soportado:{mime}")
    from radicacion.p1_recepcion.formatos import con_clave

    try:
        abierto = con_clave.abrir(contenido, mime, ctx.claves)
        if abierto is not None:
            documento = _extraer_abierto(abierto[0], ctx)
            documento.clave = abierto[1]
            return documento
        return formato.extraer(contenido, ctx)
    except ErrorFormato as e:
        return DocumentoExtraido(e.estado, str(e))
    except (Image.DecompressionBombError, MemoryError) as e:
        return DocumentoExtraido(Estado.EXCEDIDO, type(e).__name__)


def _extraer_abierto(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    """Copia sin contraseña de un comprimido o documento de Office: se valida como un anexo y se lee como tal."""
    from radicacion.seguridad import detectar_mime, validar_anexo

    mime = detectar_mime(contenido, ctx.nombre)
    hallazgos = validar_anexo(ctx.nombre, contenido, ctx.cfg, validaciones=ctx.validaciones, renombrable=True)
    bloqueantes = {h.codigo for h in hallazgos if h.severidad == "bloqueante"}
    if bloqueantes:
        return DocumentoExtraido(Estado.BLOQUEADO, ",".join(sorted(bloqueantes)))
    formato = formatos().get(mime)
    if formato is None:
        return DocumentoExtraido(Estado.NO_SOPORTADO, f"formato_no_soportado:{mime}")
    documento = formato.extraer(contenido, ctx)
    if ctx.inicio:
        documento.avisos.append(Aviso(DESBLOQUEADO, "abierto con una contraseña candidata de la solicitud"))
        activos = {h.codigo for h in hallazgos if h.severidad == "cuarentena"}
        if activos:
            documento.avisos.append(Aviso(CONTENIDO_NEUTRALIZADO, ",".join(sorted(activos))))
    return documento


def extraer_en_trabajador(contenido: bytes, mime: str, nombre: str, cfg: Config, desde: int,
                          hasta: int | None, claves: tuple[str, ...] = (),
                          recepcion: datetime | None = None) -> DocumentoExtraido:
    """Punto de entrada del proceso aislado (función de módulo: se serializa por nombre)."""
    ctx = Contexto(cfg, nombre, desde, hasta, 0, hashlib.sha256(contenido).hexdigest(), claves, recepcion)
    return extraer(contenido, mime, ctx)


def extraer_hijo(nombre: str, contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    """Valida el hijo como si fuera un anexo y lo extrae un nivel más abajo."""
    from radicacion.seguridad import detectar_mime, validar_anexo

    if ctx.profundidad + 1 > ctx.cfg.max_profundidad_contenedores:
        return DocumentoExtraido(Estado.EXCEDIDO, "profundidad_de_contenedores")
    bloqueantes = [h.codigo for h in validar_anexo(nombre, contenido, ctx.cfg, validaciones=ctx.validaciones)
                   if h.severidad == "bloqueante"]
    if bloqueantes:
        return DocumentoExtraido(Estado.BLOQUEADO, ",".join(sorted(set(bloqueantes))))
    sub = ctx.derivado(nombre=nombre, profundidad=ctx.profundidad + 1,
                       sha256=hashlib.sha256(contenido).hexdigest())
    return extraer(contenido, detectar_mime(contenido, nombre), sub)


def incorporar_hijo(padre: DocumentoExtraido, hijo: DocumentoExtraido, sufijo: str, nombre: str,
                    ctx: Contexto) -> None:
    """Agrega las páginas del hijo con su ruta (`sufijo`) y nombre; su estado se reporta una sola vez."""
    if not padre.internos:
        padre.total_propio = padre.total_paginas
    padre.internos[sufijo] = (nombre, hijo.paginas_propias)
    for interno, (nombre_interno, total) in hijo.internos.items():
        padre.internos[f"{sufijo}:{interno}"] = (f"{nombre} > {nombre_interno}", total)
    if hijo.total_paginas:
        padre.total_paginas = max(padre.total_paginas or 0, hijo.total_paginas)
    for pagina in hijo.paginas:
        pagina.sufijo = f"{sufijo}:{pagina.sufijo}" if pagina.sufijo else sufijo
        pagina.nombre_interno = f"{nombre} > {pagina.nombre_interno}" if pagina.nombre_interno else nombre
        padre.paginas.append(pagina)
    for aviso in hijo.avisos:
        padre.avisos.append(Aviso(aviso.codigo, aviso.detalle, f"{sufijo}:{aviso.sufijo}" if aviso.sufijo else sufijo))
    if hijo.estado != Estado.LEIDO and ctx.inicio:
        padre.avisos.append(Aviso(hijo.estado.value, hijo.motivo, sufijo))
