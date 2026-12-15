"""Estructura de PNG."""
from __future__ import annotations

_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
_SIN_LARGO = frozenset({0x01, *range(0xD0, 0xD8)})


def _segmentos_jpeg(contenido: bytes):
    """(marcador, posición) de cada segmento antes del primer SOS, saltando el relleno 0xFF entre marcadores."""
    posicion, largo = 2, len(contenido)
    while posicion + 1 < largo and contenido[posicion] == 0xFF:
        while posicion + 1 < largo and contenido[posicion + 1] == 0xFF:
            posicion += 1
        marcador = contenido[posicion + 1]
        yield marcador, posicion
        if marcador in _SIN_LARGO:
            posicion += 2
            continue
        if marcador in (0xD9, 0xDA) or posicion + 4 > largo:
            return
        posicion += 2 + int.from_bytes(contenido[posicion + 2:posicion + 4], "big")


def dimensiones_jpeg(contenido: bytes) -> tuple[int, int] | None:
    for marcador, posicion in _segmentos_jpeg(contenido):
        if marcador in _SOF and posicion + 9 <= len(contenido):
            return (int.from_bytes(contenido[posicion + 7:posicion + 9], "big"),
                    int.from_bytes(contenido[posicion + 5:posicion + 7], "big"))
    return None


def fin_jpeg(contenido: bytes) -> int | None:
    """Posición siguiente al marcador EOI, recorriendo segmentos y datos comprimidos de todos los barridos."""
    posicion, largo = 2, len(contenido)
    while posicion + 1 < largo:
        if contenido[posicion] != 0xFF:
            return None
        while posicion + 1 < largo and contenido[posicion + 1] == 0xFF:
            posicion += 1
        marcador = contenido[posicion + 1] if posicion + 1 < largo else None
        if marcador is None:
            return None
        if marcador == 0xD9:
            return posicion + 2
        if marcador in _SIN_LARGO:
            posicion += 2
            continue
        if posicion + 4 > largo:
            return None
        posicion += 2 + int.from_bytes(contenido[posicion + 2:posicion + 4], "big")
        if marcador == 0xDA:
            posicion = _fin_de_barrido(contenido, posicion)
            if posicion is None:
                return None
    return None


def _fin_de_barrido(contenido: bytes, posicion: int) -> int | None:
    """Siguiente marcador real tras los datos comprimidos (0xFF00 y los RSTn son parte de los datos)."""
    largo = len(contenido)
    while True:
        posicion = contenido.find(b"\xff", posicion)
        if posicion == -1 or posicion + 1 >= largo:
            return None
        siguiente = contenido[posicion + 1]
        if siguiente == 0x00 or 0xD0 <= siguiente <= 0xD7 or siguiente == 0xFF:
            posicion += 1 if siguiente == 0xFF else 2
            continue
        return posicion


def fin_png(contenido: bytes) -> int | None:
    """Posición siguiente al bloque IEND."""
    posicion, largo = 8, len(contenido)
    while posicion + 8 <= largo:
        tamano = int.from_bytes(contenido[posicion:posicion + 4], "big")
        tipo = contenido[posicion + 4:posicion + 8]
        posicion += 12 + tamano
        if tipo == b"IEND":
            return posicion if posicion <= largo else None
    return None


def estructura_gif(contenido: bytes) -> tuple[list[tuple[int, int]], int | None]:
    """Dimensiones de la pantalla lógica y de cada cuadro."""
    if len(contenido) < 13:
        return [], None
    marcos = [(int.from_bytes(contenido[6:8], "little"), int.from_bytes(contenido[8:10], "little"))]
    posicion = 13 + _tabla_de_color(contenido[10])
    largo = len(contenido)
    while posicion < largo:
        bloque = contenido[posicion]
        if bloque == 0x3B:
            return marcos, posicion + 1
        if bloque == 0x21:
            posicion = _saltar_subbloques(contenido, posicion + 2)
        elif bloque == 0x2C and posicion + 10 <= largo:
            marcos.append((int.from_bytes(contenido[posicion + 5:posicion + 7], "little"),
                           int.from_bytes(contenido[posicion + 7:posicion + 9], "little")))
            posicion = _saltar_subbloques(contenido, posicion + 11 + _tabla_de_color(contenido[posicion + 9]))
        else:
            return marcos, None
    return marcos, None


def _tabla_de_color(banderas: int) -> int:
    return 3 * 2 ** ((banderas & 0x07) + 1) if banderas & 0x80 else 0


def _saltar_subbloques(contenido: bytes, posicion: int) -> int:
    largo = len(contenido)
    while posicion < largo:
        tamano = contenido[posicion]
        posicion += 1 + tamano
        if tamano == 0:
            break
    return posicion


def fin_riff_o_bmp(contenido: bytes, mime: str) -> int | None:
    """Final declarado de un WEBP (tamaño del bloque RIFF, par) o de un BMP (`bfSize`)."""
    if mime == "image/webp" and len(contenido) >= 12:
        fin = 8 + int.from_bytes(contenido[4:8], "little")
        fin += fin % 2
    elif mime == "image/bmp" and len(contenido) >= 18:
        fin = int.from_bytes(contenido[2:6], "little")
    else:
        return None
    return fin if 12 <= fin <= len(contenido) else None
