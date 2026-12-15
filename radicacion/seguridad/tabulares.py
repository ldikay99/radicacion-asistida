"""CSV y TSV: celdas que una hoja de cálculo interpretaría como fórmula y SYLK disfrazado."""
from __future__ import annotations

import re

_SEPARADORES = (b",", b";", b"\t")
_BOM = b"\xef\xbb\xbf"
_RE_CANDIDATA = re.compile(rb'(?:\A|[,;\t\r\n])(?:\xef\xbb\xbf)?"?[\t\r]*[=+\-@]')
_RE_NUMERO = re.compile(rb"[+-][\d\s.,]*\d[\d\s.,]*%?")
_RE_SYLK_ID = re.compile(rb"\AID;P[^\r\n]*(?:\r\n|\r|\n)")
_RE_SYLK_CELDA = re.compile(rb"^C(?:;[XY]\d+)+(?:;[^;\r\n]*)*?;[KE]", re.MULTILINE)


def es_sylk(contenido: bytes) -> bool:
    return bool(_RE_SYLK_ID.match(contenido) and _RE_SYLK_CELDA.search(contenido))


def celdas_peligrosas(contenido: bytes) -> list[int]:
    """Posición (en bytes) del inicio del contenido de cada celda peligrosa, con cualquiera de los separadores."""
    return sorted({inicio for inicio, _ in _celdas(contenido)})


def celdas_ejecutables(contenido: bytes) -> list[int]:
    """Posición del inicio de cada celda cuya fórmula ejecuta comandos o llama funciones de red o de sistema."""
    from radicacion.seguridad.ofimatica import formula_peligrosa

    return sorted({inicio for inicio, celda in _celdas(contenido)
                   if formula_peligrosa(celda.replace(b'""', b'"').decode("utf-8", errors="replace"))})


def _celdas(contenido: bytes) -> list[tuple[int, bytes]]:
    """(inicio, contenido) de cada celda peligrosa, con cualquiera de los separadores."""
    if not _RE_CANDIDATA.search(contenido):
        return []
    celdas: list[tuple[int, bytes]] = []
    for separador in _SEPARADORES:
        celdas.extend(_inicios_peligrosos(contenido, separador))
    return celdas


def _inicios_peligrosos(datos: bytes, separador: bytes) -> list[tuple[int, bytes]]:
    fin_de_celda = re.compile(b"[" + re.escape(separador) + rb"\r\n]")
    peligrosas: list[tuple[int, bytes]] = []
    posicion = len(_BOM) if datos.startswith(_BOM) else 0
    largo = len(datos)
    while posicion < largo:
        if datos[posicion:posicion + 1] == b'"':
            inicio, fin = posicion + 1, _cierre_de_comillas(datos, posicion + 1)
            siguiente = fin_de_celda.search(datos, min(fin + 1, largo))
        else:
            siguiente = fin_de_celda.search(datos, posicion)
            inicio, fin = posicion, siguiente.start() if siguiente else largo
        if _peligrosa(datos[inicio:fin]):
            peligrosas.append((inicio, datos[inicio:fin]))
        if siguiente is None:
            break
        posicion = siguiente.end()
        if datos[siguiente.start():posicion] == b"\r" and datos[posicion:posicion + 1] == b"\n":
            posicion += 1
    return peligrosas


def _cierre_de_comillas(datos: bytes, desde: int) -> int:
    while True:
        cierre = datos.find(b'"', desde)
        if cierre == -1:
            return len(datos)
        if datos[cierre + 1:cierre + 2] != b'"':
            return cierre
        desde = cierre + 2


def _peligrosa(celda: bytes) -> bool:
    valor = celda.lstrip(b"\t\r")
    if valor[:1] not in (b"=", b"+", b"-", b"@"):
        return False
    return not (valor[:1] in (b"+", b"-") and _RE_NUMERO.fullmatch(valor.rstrip()))
