"""Lo que el lector de valores de XLSB no expone."""
from __future__ import annotations

import struct
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import IO

from lxml import etree

_ROW_HDR = 0
_CELDAS = frozenset({1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 62})
_FMT = 44
_XF = 47
_BUNDLE_SH = 156
_MERGE_CELL = 176
_BEGIN_CELL_XFS = 617
_END_CELL_XFS = 618
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False,
                          remove_comments=True, remove_pis=True)
_REL_HOJA = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"


@dataclass
class EstilosHoja:
    """Formato de número por celda (fila y columna desde 0) y rangos combinados (fila1, col1, fila2, col2, desde 1)."""
    formatos: dict[tuple[int, int], str] = field(default_factory=dict)
    combinadas: list[tuple[int, int, int, int]] = field(default_factory=list)


def _registros(f: IO[bytes]) -> Iterator[tuple[int, bytes]]:
    """(tipo, datos) de cada registro: tipo de 1 o 2 bytes y tamaño de 1 a 4, de 7 bits cada uno."""
    while True:
        b = f.read(1)
        if not b:
            return
        tipo = b[0] & 0x7F
        if b[0] & 0x80:
            b2 = f.read(1)
            if not b2:
                return
            tipo |= (b2[0] & 0x7F) << 7
        tamano, desplazamiento = 0, 0
        for _ in range(4):
            b = f.read(1)
            if not b:
                return
            tamano |= (b[0] & 0x7F) << desplazamiento
            desplazamiento += 7
            if not b[0] & 0x80:
                break
        datos = f.read(tamano)
        if len(datos) < tamano:
            return
        yield tipo, datos


def _cadena(datos: bytes, inicio: int) -> tuple[str | None, int]:
    """XLWideString / XLNullableWideString: cantidad de caracteres (4 bytes) y UTF-16LE."""
    (cantidad,) = struct.unpack_from("<I", datos, inicio)
    inicio += 4
    if cantidad == 0xFFFFFFFF:
        return None, inicio
    fin = inicio + 2 * cantidad
    return datos[inicio:fin].decode("utf-16-le", errors="replace"), fin


def formatos_de_estilo(paquete: zipfile.ZipFile) -> list[str | None]:
    """Código de formato de número de cada estilo de celda (el índice que guarda cada celda)."""
    from openpyxl.styles.numbers import BUILTIN_FORMATS

    if "xl/styles.bin" not in paquete.namelist():
        return []
    propios: dict[int, str] = {}
    estilos: list[int] = []
    en_celdas = False
    try:
        with paquete.open("xl/styles.bin") as f:
            for tipo, datos in _registros(f):
                if tipo == _FMT:
                    (indice,) = struct.unpack_from("<H", datos, 0)
                    codigo, _ = _cadena(datos, 2)
                    if codigo is not None:
                        propios[indice] = codigo
                elif tipo == _BEGIN_CELL_XFS:
                    en_celdas = True
                elif tipo == _END_CELL_XFS:
                    en_celdas = False
                elif tipo == _XF and en_celdas:
                    estilos.append(struct.unpack_from("<H", datos, 2)[0])
    except (struct.error, zipfile.BadZipFile, OSError, EOFError):
        return []
    return [propios.get(i, BUILTIN_FORMATS.get(i)) for i in estilos]


def partes_de_hojas(paquete: zipfile.ZipFile) -> dict[str, str]:
    """Nombre de cada hoja → su parte en el paquete, según `xl/workbook.bin` y sus relaciones."""
    nombres = paquete.namelist()
    if "xl/workbook.bin" not in nombres or "xl/_rels/workbook.bin.rels" not in nombres:
        return {}
    try:
        raiz = etree.fromstring(paquete.read("xl/_rels/workbook.bin.rels"), _PARSER)
        destinos = {r.get("Id"): r.get("Target") for r in raiz if r.get("Type") == _REL_HOJA}
        partes = {}
        with paquete.open("xl/workbook.bin") as f:
            for tipo, datos in _registros(f):
                if tipo != _BUNDLE_SH:
                    continue
                relacion, siguiente = _cadena(datos, 8)
                nombre, _ = _cadena(datos, siguiente)
                destino = destinos.get(relacion)
                if nombre is not None and destino:
                    ruta = destino.lstrip("/") if destino.startswith("/") else str(PurePosixPath("xl") / destino)
                    partes[nombre] = ruta
        return partes
    except (struct.error, etree.XMLSyntaxError, zipfile.BadZipFile, KeyError, OSError, EOFError):
        return {}


def estilos_de_hoja(paquete: zipfile.ZipFile, parte: str, formatos: list[str | None]) -> EstilosHoja:
    """Formato de las celdas cuyo estilo no es General, y las combinadas, en una pasada por la hoja."""
    salida = EstilosHoja()
    if parte not in paquete.namelist():
        return salida
    con_formato = {i: c for i, c in enumerate(formatos) if c and c.strip().lower() != "general"}
    fila = 0
    try:
        with paquete.open(parte) as f:
            for tipo, datos in _registros(f):
                if tipo == _ROW_HDR:
                    (fila,) = struct.unpack_from("<I", datos, 0)
                elif tipo in _CELDAS and con_formato:
                    columna, estilo = struct.unpack_from("<II", datos, 0)
                    codigo = con_formato.get(estilo & 0xFFFFFF)
                    if codigo:
                        salida.formatos[(fila, columna)] = codigo
                elif tipo == _MERGE_CELL:
                    f1, f2, c1, c2 = struct.unpack_from("<IIII", datos, 0)
                    salida.combinadas.append((f1 + 1, c1 + 1, f2 + 1, c2 + 1))
    except (struct.error, zipfile.BadZipFile, OSError, EOFError):
        return EstilosHoja()
    return salida
