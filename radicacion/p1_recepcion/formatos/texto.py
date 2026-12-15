"""Texto plano, CSV y TSV."""
from __future__ import annotations

import codecs
import csv
import io

from radicacion.p1_recepcion.formatos import celdas
from radicacion.p1_recepcion.formatos.base import Contexto, DocumentoExtraido, Formato, PaginaExtraida
from radicacion.p1_recepcion.formatos.hojas import Hoja, texto_hoja

MIME_TXT = "text/plain"
_EXTENSIONES_TABULARES = (".csv", ".tsv")
_MARCAS = ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"), (codecs.BOM_UTF8, "utf-8-sig"),
           (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"))


def codificacion(contenido: bytes) -> str | None:
    """Codificación declarada por la marca de orden de bytes, o UTF-16 sin marca (texto con NUL alternos)."""
    for marca, nombre in _MARCAS:
        if contenido.startswith(marca):
            return nombre
    muestra = contenido[:4096]
    if len(muestra) >= 8 and muestra[1::2].count(0) > len(muestra) // 4 and muestra[0::2].count(0) == 0:
        return "utf-16-le"
    if len(muestra) >= 8 and muestra[0::2].count(0) > len(muestra) // 4 and muestra[1::2].count(0) == 0:
        return "utf-16-be"
    return None


def decodificar(contenido: bytes) -> str:
    nombre = codificacion(contenido)
    if nombre:
        return contenido.decode(nombre, errors="replace")
    try:
        return contenido.decode("utf-8")
    except UnicodeDecodeError:
        return contenido.decode("cp1252", errors="replace")


def hoja_csv(texto: str, nombre: str) -> Hoja:
    """Filas del CSV/TSV con sus celdas en su lugar."""
    if nombre.lower().endswith(".tsv"):
        dialecto: type[csv.Dialect] | csv.Dialect = csv.excel_tab
    else:
        try:
            dialecto = csv.Sniffer().sniff(texto[:65536], delimiters=";,\t|")
        except csv.Error:
            dialecto = csv.excel
    lector = csv.reader(io.StringIO(texto, newline=""), dialecto)
    filas = ((i, [celdas.texto(c) for c in fila]) for i, fila in enumerate(lector, start=1))
    return Hoja(nombre.rsplit("/", 1)[-1], filas)


def extraer_txt(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    if not ctx.inicio:
        return DocumentoExtraido()
    texto = decodificar(contenido)
    if ctx.nombre.lower().endswith(_EXTENSIONES_TABULARES):
        csv.field_size_limit(len(texto) + 1)
        try:
            texto = texto_hoja(hoja_csv(texto, ctx.nombre), ctx.cfg.max_caracteres_fragmento) or texto
        except csv.Error:
            pass
    return DocumentoExtraido(paginas=[PaginaExtraida(None, texto)])


FORMATOS = (Formato("texto", frozenset({MIME_TXT}), extraer_txt),)
