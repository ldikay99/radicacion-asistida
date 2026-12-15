"""Libros de Excel."""
from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterator

from radicacion.p1_recepcion.formatos import celdas, xlsb
from radicacion.p1_recepcion.formatos.base import (
    Contexto,
    Danado,
    DocumentoExtraido,
    Formato,
    PaginaExtraida,
    Protegido,
)
from radicacion.p1_recepcion.formatos.hojas import Hoja, texto_hoja

MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MIME_XLSM = "application/vnd.ms-excel.sheet.macroEnabled.12"
MIME_XLS = "application/vnd.ms-excel"
MIME_XLSB = "application/vnd.ms-excel.sheet.binary.macroEnabled.12"

_COMBINADA = re.compile(rb'<(?:[\w.-]+:)?mergeCell\b[^>]*?\bref="([A-Z]{1,3})(\d{1,7})(?::([A-Z]{1,3})(\d{1,7}))?"')
_BLOQUE = 1024 * 1024


def _pagina(numero: int, hoja: Hoja, ctx: Contexto) -> PaginaExtraida:
    return PaginaExtraida(numero, texto_hoja(hoja, ctx.cfg.max_caracteres_fragmento))


def extraer_xlsx(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    from openpyxl import load_workbook

    try:
        libro = load_workbook(io.BytesIO(contenido), read_only=True, data_only=True, keep_links=False,
                              keep_vba=False, rich_text=False)
    except Exception as e:  # noqa: BLE001 - openpyxl lanza tipos variados ante un libro dañado
        raise Danado("xlsx_danado") from e
    try:
        hojas = libro.worksheets
        resultado = DocumentoExtraido(total_paginas=len(hojas))
        with zipfile.ZipFile(io.BytesIO(contenido)) as paquete:
            for i in ctx.rango(len(hojas)):
                hoja = hojas[i]
                hoja.reset_dimensions()
                combinadas = _combinadas_xlsx(paquete, getattr(hoja, "_worksheet_path", ""))
                resultado.paginas.append(_pagina(i + 1, Hoja(hoja.title, _filas_xlsx(hoja), combinadas,
                                                             hoja.sheet_state != "visible"), ctx))
        return resultado
    except (zipfile.BadZipFile, KeyError, ValueError, TypeError, OSError) as e:
        raise Danado("xlsx_danado") from e
    finally:
        libro.close()


def _filas_xlsx(hoja) -> Iterator[tuple[int, list[str]]]:
    for fila in hoja.iter_rows():
        numero = next((c.row for c in fila if getattr(c, "row", None)), None)
        if numero is None:
            continue
        yield numero, [celdas.mostrar(c.value, c.number_format) for c in fila]


def _combinadas_xlsx(paquete: zipfile.ZipFile, ruta: str) -> list[tuple[int, int, int, int]]:
    """Rangos `<mergeCell ref="A1:H1"/>` de la hoja, leyendo el XML por bloques (van después de los datos)."""
    ruta = ruta.lstrip("/")
    if not ruta or ruta not in paquete.namelist():
        return []
    rangos: list[tuple[int, int, int, int]] = []
    resto = b""
    with paquete.open(ruta) as f:
        while bloque := f.read(_BLOQUE):
            datos = resto + bloque
            corte = datos.rfind(b"<")
            procesar, resto = (datos[:corte], datos[corte:]) if corte > 0 else (datos, b"")
            rangos += [_rango(m) for m in _COMBINADA.finditer(procesar)]
        rangos += [_rango(m) for m in _COMBINADA.finditer(resto)]
    return rangos


def _rango(m: re.Match) -> tuple[int, int, int, int]:
    col1, fila1, col2, fila2 = m.group(1), int(m.group(2)), m.group(3) or m.group(1), int(m.group(4) or m.group(2))
    return fila1, _columna(col1), fila2, _columna(col2)


def _columna(letras: bytes) -> int:
    numero = 0
    for letra in letras:
        numero = numero * 26 + letra - 64
    return numero


def extraer_xls(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    import xlrd

    try:
        libro = xlrd.open_workbook(file_contents=contenido, formatting_info=True, on_demand=True,
                                   logfile=io.StringIO(), ragged_rows=True)
    except xlrd.XLRDError as e:
        if "encrypt" in str(e).lower():
            raise Protegido("office_con_clave") from e
        raise Danado("xls_danado") from e
    except Exception as e:  # noqa: BLE001 - xlrd lanza tipos variados ante un libro dañado
        raise Danado("xls_danado") from e
    try:
        resultado = DocumentoExtraido(total_paginas=libro.nsheets)
        for i in ctx.rango(libro.nsheets):
            try:
                hoja = libro.sheet_by_index(i)
            except Exception as e:  # noqa: BLE001 - hoja dañada
                raise Danado("xls_danado") from e
            combinadas = [(rlo + 1, clo + 1, rhi, chi) for rlo, rhi, clo, chi in hoja.merged_cells]
            filas = [(r + 1, [_valor_xls(libro, hoja.cell(r, c)) for c in range(hoja.row_len(r))])
                     for r in range(hoja.nrows)]
            resultado.paginas.append(_pagina(i + 1, Hoja(hoja.name, filas, combinadas, hoja.visibility != 0), ctx))
            libro.unload_sheet(i)
        return resultado
    finally:
        libro.release_resources()


def _valor_xls(libro, celda) -> str:
    import xlrd

    tipo = celda.ctype
    if tipo in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return ""
    if tipo == xlrd.XL_CELL_TEXT:
        return celdas.texto(celda.value)
    if tipo == xlrd.XL_CELL_BOOLEAN:
        return celdas.mostrar(bool(celda.value))
    if tipo == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(celda.value, "#ERROR")
    formato = _formato_xls(libro, celda.xf_index)
    if tipo == xlrd.XL_CELL_DATE:
        try:
            return celdas.mostrar(xlrd.xldate.xldate_as_datetime(celda.value, libro.datemode), formato)
        except (ValueError, OverflowError, xlrd.xldate.XLDateError):
            return celdas.general(celda.value)
    return celdas.mostrar(celda.value, formato)


def _formato_xls(libro, indice: int | None) -> str | None:
    try:
        return libro.format_map[libro.xf_list[indice].format_key].format_str
    except (IndexError, KeyError, TypeError, AttributeError):
        return None


def extraer_xlsb(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    from python_calamine import CalamineError, CalamineWorkbook, SheetTypeEnum, SheetVisibleEnum

    try:
        libro = CalamineWorkbook.from_filelike(io.BytesIO(contenido))
        hojas = [m for m in libro.sheets_metadata if m.typ == SheetTypeEnum.WorkSheet]
        paquete = zipfile.ZipFile(io.BytesIO(contenido))
    except (CalamineError, ValueError, OSError, zipfile.BadZipFile) as e:
        raise Danado("xlsb_danado") from e
    try:
        formatos = xlsb.formatos_de_estilo(paquete)
        partes = xlsb.partes_de_hojas(paquete)
        resultado = DocumentoExtraido(total_paginas=len(hojas))
        for i in ctx.rango(len(hojas)):
            meta = hojas[i]
            estilos = xlsb.estilos_de_hoja(paquete, partes.get(meta.name, ""), formatos)
            try:
                hoja = libro.get_sheet_by_name(meta.name)
                filas = [(r + 1, [celdas.mostrar(v if v != "" else None, estilos.formatos.get((r, c)))
                                  for c, v in enumerate(fila)])
                         for r, fila in enumerate(hoja.to_python(skip_empty_area=False))]
            except (CalamineError, ValueError, OSError) as e:
                raise Danado("xlsb_danado") from e
            resultado.paginas.append(_pagina(i + 1, Hoja(meta.name, filas, estilos.combinadas,
                                                         meta.visible != SheetVisibleEnum.Visible), ctx))
        return resultado
    finally:
        paquete.close()
        libro.close()


FORMATOS = (
    Formato("xlsx", frozenset({MIME_XLSX, MIME_XLSM}), extraer_xlsx, paginado=True, por_bloques=True),
    Formato("xls", frozenset({MIME_XLS}), extraer_xls, paginado=True, por_bloques=True),
    Formato("xlsb", frozenset({MIME_XLSB}), extraer_xlsb, paginado=True, por_bloques=True),
)
