"""Imágenes."""
from __future__ import annotations

import hashlib

from PIL import Image, UnidentifiedImageError

from radicacion.p1_recepcion.formatos.base import (
    Aviso,
    Contexto,
    Danado,
    DocumentoExtraido,
    Excedido,
    Formato,
    NoSoportado,
    PaginaExtraida,
)
from radicacion.p1_recepcion.ocr.preprocesamiento import abrir, contar_fotogramas, para_ocr, registrar_heif

MIMES_IMAGEN = frozenset({"image/jpeg", "image/bmp", "image/avif", "image/jp2", "image/vnd.adobe.photoshop"})
MIMES_CUADROS = frozenset({"image/tiff", "image/gif", "image/webp", "image/png"})
_FORMATOS_ANIMADOS = frozenset({"GIF", "WEBP", "PNG"})
MIMES_HEIF = frozenset({"image/heic", "image/heif"})
_ERRORES_IMAGEN = (UnidentifiedImageError, OSError, SyntaxError, ValueError, EOFError)


def extraer_imagen(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    try:
        imagen = abrir(contenido)
    except Image.DecompressionBombError as e:
        raise Excedido("imagen_demasiado_grande") from e
    except _ERRORES_IMAGEN as e:
        raise Danado("imagen_danada") from e
    con_cuadros = imagen.format == "TIFF" or (
        imagen.format in _FORMATOS_ANIMADOS and getattr(imagen, "is_animated", False))
    fotogramas = contar_fotogramas(imagen, ctx.cfg.max_paginas_pdf + 1) if con_cuadros else 1
    limite = min(fotogramas, ctx.cfg.max_paginas_pdf)
    resultado = DocumentoExtraido(total_paginas=limite)
    rango = ctx.rango(limite)
    vistos: set[bytes] = set()
    for i in rango:
        try:
            if fotogramas > 1:
                imagen.seek(i)
            imagen.load()
        except Image.DecompressionBombError as e:
            raise Excedido("imagen_demasiado_grande") from e
        except _ERRORES_IMAGEN as e:
            if fotogramas == 1:
                raise Danado("imagen_danada") from e
            resultado.avisos.append(Aviso("danado", f"fotograma {i + 1}"))
            continue
        if fotogramas > 1:
            huella = hashlib.sha256(imagen.tobytes()).digest()
            if huella in vistos:
                continue
            vistos.add(huella)
        datos, mime = para_ocr(imagen, contenido if fotogramas == 1 else None)
        resultado.paginas.append(PaginaExtraida(i + 1, imagen=datos, mime_imagen=mime, clave=ctx.clave(i + 1)))
    if fotogramas > limite and len(rango) and rango.stop == limite:
        resultado.avisos.append(Aviso("paginas_truncadas", f"max_paginas_pdf={ctx.cfg.max_paginas_pdf}"))
    return resultado


def extraer_heif(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    if not registrar_heif():
        raise NoSoportado("heif_sin_decodificador")
    return extraer_imagen(contenido, ctx)


FORMATOS = (
    Formato("imagen", MIMES_IMAGEN, extraer_imagen),
    Formato("cuadros", MIMES_CUADROS, extraer_imagen, paginado=True, por_bloques=True),
    Formato("heif", MIMES_HEIF, extraer_heif),
)
