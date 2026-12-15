"""RTF: solo el texto visible, con un lector propio de tokens (lineal en el tamaño del archivo)."""
from __future__ import annotations

import codecs
import re

from radicacion.p1_recepcion.formatos.base import Contexto, Danado, DocumentoExtraido, Formato, PaginaExtraida

MIME_RTF = "application/rtf"
MAX_PROFUNDIDAD_GRUPOS = 512
_TOKEN = re.compile(r"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|([^\\{}\r\n]+)|[\r\n]+",
                    re.DOTALL)
_DESTINOS = frozenset({
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "objdata", "themedata", "colorschememapping",
    "datastore", "latentstyles", "listtable", "listoverridetable", "rsidtbl", "generator", "xmlnstbl", "fldinst",
    "filetbl", "revtbl", "pgdsctbl", "userprops", "nonshppict", "shpinst", "annotation", "atnid", "atnauthor",
    "template", "xe", "tc", "pn", "falt", "bkmkstart", "bkmkend", "docvar", "private", "ftnsep", "ftnsepc",
    "aftnsep", "aftnsepc", "listpicture",
})
_PALABRAS = {"par": "\n", "line": "\n", "sect": "\n\n", "page": "\n\n", "row": "\n", "cell": " | ",
             "nestcell": " | ", "tab": "\t", "emdash": "—", "endash": "–", "bullet": "•", "lquote": "‘",
             "rquote": "’", "ldblquote": "“", "rdblquote": "”", "emspace": " ", "enspace": " ", "qmspace": " "}
_SIMBOLOS = {"~": "\u00a0", "_": "-", "\\": "\\", "{": "{", "}": "}", "\n": "\n", "\r": "\n"}
_SEPARADOR_CELDA = re.compile(r"(?:\s*\|\s*)+$")


def rtf_a_texto(contenido: bytes) -> str:
    texto = contenido.decode("latin-1")
    salida: list[str] = []
    hexadecimal = bytearray()
    pila: list[tuple[bool, bool, int]] = []
    omitir, oculto, uc, pendientes = False, False, 1, 0
    codificacion = "cp1252"
    inicio_grupo = False
    posicion = 0

    def volcar() -> None:
        if hexadecimal:
            if not (omitir or oculto):
                salida.append(hexadecimal.decode(codificacion, errors="replace"))
            hexadecimal.clear()

    while posicion < len(texto):
        token = _TOKEN.match(texto, posicion)
        if token is None:
            break
        posicion = token.end()
        palabra, argumento, hexa, simbolo, llave, corrido = token.groups()
        if hexa is not None:
            if pendientes:
                pendientes -= 1
            else:
                hexadecimal.append(int(hexa, 16))
            inicio_grupo = False
            continue
        volcar()
        if llave == "{":
            if len(pila) >= MAX_PROFUNDIDAD_GRUPOS:
                raise Danado("rtf_anidamiento_excesivo")
            pila.append((omitir, oculto, uc))
            inicio_grupo = True
            continue
        if llave == "}":
            omitir, oculto, uc = pila.pop() if pila else (omitir, oculto, uc)
            pendientes = 0
            continue
        primero, inicio_grupo = inicio_grupo, False
        if palabra is not None:
            valor = int(argumento) if argumento is not None else None
            if palabra == "bin" and valor:
                posicion += max(valor, 0)
            elif palabra in _DESTINOS:
                omitir = True
            elif palabra == "ansicpg" and valor:
                codificacion = _codificacion(f"cp{valor}", codificacion)
            elif palabra == "uc" and valor is not None:
                uc = max(valor, 0)
            elif palabra == "u" and valor is not None:
                if not (omitir or oculto):
                    salida.append(chr(valor % 65536))
                pendientes = uc
            elif palabra in ("v", "plain"):
                oculto = palabra == "v" and valor != 0
            elif palabra in _PALABRAS and not (omitir or oculto):
                salida.append(_PALABRAS[palabra])
        elif simbolo is not None:
            if simbolo == "*":
                omitir = omitir or primero
            elif simbolo in _SIMBOLOS and not (omitir or oculto):
                salida.append(_SIMBOLOS[simbolo])
        elif corrido is not None:
            if pendientes:
                saltados = min(pendientes, len(corrido))
                corrido, pendientes = corrido[saltados:], pendientes - saltados
            if corrido and not (omitir or oculto):
                salida.append(corrido.encode("latin-1").decode(codificacion, errors="replace")
                              if not corrido.isascii() else corrido)
    volcar()
    texto = "".join(salida).encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    lineas = (_SEPARADOR_CELDA.sub("", linea).rstrip() for linea in texto.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lineas)).strip()


def _codificacion(nombre: str, actual: str) -> str:
    try:
        codecs.lookup(nombre)
    except LookupError:
        return actual
    return nombre


def extraer_rtf(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    if not ctx.inicio:
        return DocumentoExtraido()
    return DocumentoExtraido(paginas=[PaginaExtraida(None, rtf_a_texto(contenido))])


FORMATOS = (Formato("rtf", frozenset({MIME_RTF}), extraer_rtf),)
