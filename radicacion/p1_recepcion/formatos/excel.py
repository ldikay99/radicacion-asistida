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
from radicacion.p1_recepcion.formatos.ocultos import TAMANO_MINIMO_VISIBLE_PT, aviso_oculto, hex_blanco

MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MIME_XLSM = "application/vnd.ms-excel.sheet.macroEnabled.12"
MIME_XLS = "application/vnd.ms-excel"
MIME_XLSB = "application/vnd.ms-excel.sheet.binary.macroEnabled.12"

_COMBINADA = re.compile(rb'<(?:[\w.-]+:)?mergeCell\b[^>]*?\bref="([A-Z]{1,3})(\d{1,7})(?::([A-Z]{1,3})(\d{1,7}))?"')
_NO_SE_VE = rb'(?=[^>]*\b(?:hidden="(?:1|true)"|(?:ht|width)="0(?:\.0*)?"))'
_FILA_OCULTA = re.compile(rb'<(?:[\w.-]+:)?row\b' + _NO_SE_VE + rb'[^>]*?\br="(\d{1,7})"')
_COLUMNAS_OCULTAS = re.compile(rb'<(?:[\w.-]+:)?col\b' + _NO_SE_VE + rb'(?=[^>]*\bmin="(\d{1,5})")[^>]*?\bmax="(\d{1,5})"')
_FORMATO_QUE_OCULTA = ";;;"
_BLOQUE = 1024 * 1024


def _pagina(numero: int, hoja: Hoja, ctx: Contexto, avisos: list, ocultas: list[str] | None = None) -> PaginaExtraida:
    texto = texto_hoja(hoja, ctx.cfg.max_caracteres_fragmento)
    no_visto = texto if hoja.oculta else " ".join(ocultas or [])
    if no_visto.strip():
        avisos.append(aviso_oculto(no_visto, f"hoja {numero}"))
    return PaginaExtraida(numero, texto)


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
                combinadas, filas_ocultas, columnas_ocultas = _estructura_xlsx(
                    paquete, getattr(hoja, "_worksheet_path", ""))
                ocultas: list[str] = []
                filas = _filas_xlsx(hoja, filas_ocultas, columnas_ocultas, ocultas)
                resultado.paginas.append(_pagina(i + 1, Hoja(hoja.title, filas, combinadas,
                                                             hoja.sheet_state != "visible"), ctx, resultado.avisos,
                                                 ocultas))
        return resultado
    except (zipfile.BadZipFile, KeyError, ValueError, TypeError, OSError) as e:
        raise Danado("xlsx_danado") from e
    finally:
        libro.close()


def _filas_xlsx(hoja, filas_ocultas: set[int], columnas_ocultas: list[tuple[int, int]],
                ocultas: list[str]) -> Iterator[tuple[int, list[str]]]:
    for fila in hoja.iter_rows():
        numero = next((c.row for c in fila if getattr(c, "row", None)), None)
        if numero is None:
            continue
        valores = [celdas.mostrar(c.value, c.number_format) for c in fila]
        ocultas += [v for c, v in zip(fila, valores) if v and (
            numero in filas_ocultas or any(a <= c.column <= b for a, b in columnas_ocultas) or _celda_sin_ver(c))]
        yield numero, valores


def _celda_sin_ver(celda) -> bool:
    try:
        fuente, relleno, formato = celda.font, celda.fill, celda.number_format
    except (AttributeError, IndexError, KeyError):
        return False
    if (formato or "").strip() == _FORMATO_QUE_OCULTA or (fuente.sz is not None and fuente.sz < TAMANO_MINIMO_VISIBLE_PT):
        return True
    color = fuente.color
    blanca = color is not None and ((color.type == "rgb" and hex_blanco(str(color.rgb)[-6:]))
                                    or (color.type == "theme" and color.theme == 0))
    return blanca and (relleno is None or relleno.fill_type in (None, "none"))


def _estructura_xlsx(paquete: zipfile.ZipFile,
                     ruta: str) -> tuple[list[tuple[int, int, int, int]], set[int], list[tuple[int, int]]]:
    ruta = ruta.lstrip("/")
    rangos: list[tuple[int, int, int, int]] = []
    filas: set[int] = set()
    columnas: list[tuple[int, int]] = []
    if not ruta or ruta not in paquete.namelist():
        return rangos, filas, columnas
    resto = b""

    def procesar(datos: bytes) -> None:
        rangos.extend(_rango(m) for m in _COMBINADA.finditer(datos))
        if b"hidden=" in datos or b'="0' in datos:
            filas.update(int(m.group(1)) for m in _FILA_OCULTA.finditer(datos))
            columnas.extend((int(m.group(1)), int(m.group(2))) for m in _COLUMNAS_OCULTAS.finditer(datos))

    with paquete.open(ruta) as f:
        while bloque := f.read(_BLOQUE):
            datos = resto + bloque
            corte = datos.rfind(b"<")
            parte, resto = (datos[:corte], datos[corte:]) if corte > 0 else (datos, b"")
            procesar(parte)
        procesar(resto)
    return rangos, filas, columnas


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
            ocultas = [v for r, valores in filas for c, v in enumerate(valores) if v and (
                getattr(hoja.rowinfo_map.get(r - 1), "hidden", 0) or getattr(hoja.colinfo_map.get(c), "hidden", 0))]
            resultado.paginas.append(_pagina(i + 1, Hoja(hoja.name, filas, combinadas, hoja.visibility != 0), ctx,
                                             resultado.avisos, ocultas))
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
                                                         meta.visible != SheetVisibleEnum.Visible), ctx,
                                             resultado.avisos))
        return resultado
    finally:
        paquete.close()
        libro.close()


FORMATOS = (
    Formato("xlsx", frozenset({MIME_XLSX, MIME_XLSM}), extraer_xlsx, paginado=True, por_bloques=True),
    Formato("xls", frozenset({MIME_XLS}), extraer_xls, paginado=True, por_bloques=True),
    Formato("xlsb", frozenset({MIME_XLSB}), extraer_xlsb, paginado=True, por_bloques=True),
)
