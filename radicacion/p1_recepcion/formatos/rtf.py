"""RTF: solo el texto visible, con un lector propio de tokens (lineal en el tamaño del archivo)."""
from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, replace

from radicacion.p1_recepcion.formatos.base import Contexto, Danado, DocumentoExtraido, Formato, PaginaExtraida
from radicacion.p1_recepcion.formatos.ocultos import TAMANO_MINIMO_VISIBLE_PT, avisar_ocultos, es_blanco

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
_SEPARADOR_CELDA = re.compile(r"(?<![\s|])[\s|]*+$")
_COLORES = re.compile(r"\\colortbl([^}]*)")
_CANAL_NOMBRADO = {n: re.compile(rf"\\{n}(\d{{1,3}})") for n in ("red", "green", "blue")}
_FONDO_CARACTER = frozenset({"cb", "highlight", "chcbpat", "chshdng"})
_FONDO_PARRAFO = frozenset({"cbpat", "shading"})
_FONDO_CELDA = frozenset({"clcbpat", "clshdng"})


@dataclass(frozen=True)
class _Formato:
    vanish: bool = False
    chico: bool = False
    blanco: bool = False
    fondo: bool = False
    sombreado: bool = False


def _colores_blancos(texto: str) -> frozenset[int]:
    tabla = _COLORES.search(texto)
    if tabla is None:
        return frozenset()
    blancos = set()
    for indice, entrada in enumerate(tabla.group(1).split(";")):
        rgb = [_CANAL_NOMBRADO[n].search(entrada) for n in ("red", "green", "blue")]
        if all(rgb) and es_blanco(*(int(m.group(1)) for m in rgb)):
            blancos.add(indice)
    return frozenset(blancos)


def rtf_a_texto(contenido: bytes) -> str:
    return leer_rtf(contenido)[0]


def leer_rtf(contenido: bytes) -> tuple[str, str]:
    texto = contenido.decode("latin-1")
    blancos = _colores_blancos(texto)
    salida: list[str] = []
    quitado: list[str] = []
    hexadecimal = bytearray()
    pila: list[tuple[bool, _Formato, int]] = []
    omitir, formato, uc, pendientes = False, _Formato(), 1, 0
    fila_sombreada = False
    codificacion = "cp1252"
    inicio_grupo = False
    posicion = 0

    def oculto() -> bool:
        return formato.vanish or formato.chico or (formato.blanco and not (
            formato.fondo or formato.sombreado or fila_sombreada))

    def emitir(valor: str) -> None:
        if not omitir:
            (quitado if oculto() else salida).append(valor)

    def volcar() -> None:
        if hexadecimal:
            emitir(hexadecimal.decode(codificacion, errors="replace"))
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
            pila.append((omitir, formato, uc))
            inicio_grupo = True
            continue
        if llave == "}":
            omitir, formato, uc = pila.pop() if pila else (omitir, formato, uc)
            pendientes = 0
            continue
        primero, inicio_grupo = inicio_grupo, False
        if palabra is not None:
            valor = int(argumento) if argumento is not None else None
            if palabra in ("trowd", "row"):
                fila_sombreada = False
            if palabra == "bin" and valor:
                posicion += max(valor, 0)
            elif palabra in _DESTINOS:
                omitir = True
            elif palabra == "ansicpg" and valor:
                codificacion = _codificacion(f"cp{valor}", codificacion)
            elif palabra == "uc" and valor is not None:
                uc = max(valor, 0)
            elif palabra == "u" and valor is not None:
                emitir(chr(valor % 65536))
                pendientes = uc
            elif palabra == "v":
                formato = replace(formato, vanish=valor != 0)
            elif palabra == "plain":
                formato = replace(formato, vanish=False, chico=False, blanco=False, fondo=False)
            elif palabra == "pard":
                formato = replace(formato, sombreado=False)
            elif palabra == "fs":
                formato = replace(formato, chico=bool(valor) and valor < 2 * TAMANO_MINIMO_VISIBLE_PT)
            elif palabra == "cf":
                formato = replace(formato, blanco=valor in blancos)
            elif palabra in _FONDO_CARACTER:
                formato = replace(formato, fondo=bool(valor))
            elif palabra in _FONDO_PARRAFO:
                formato = replace(formato, sombreado=bool(valor))
            elif palabra in _FONDO_CELDA:
                fila_sombreada = fila_sombreada or bool(valor)
            elif palabra in _PALABRAS and not (omitir or oculto()):
                salida.append(_PALABRAS[palabra])
        elif simbolo is not None:
            if simbolo == "*":
                omitir = omitir or primero
            elif simbolo in _SIMBOLOS:
                emitir(_SIMBOLOS[simbolo])
        elif corrido is not None:
            if pendientes:
                saltados = min(pendientes, len(corrido))
                corrido, pendientes = corrido[saltados:], pendientes - saltados
            if corrido:
                emitir(corrido.encode("latin-1").decode(codificacion, errors="replace")
                       if not corrido.isascii() else corrido)
    volcar()
    return _normalizar("".join(salida)), _normalizar(" ".join(quitado))


def _normalizar(texto: str) -> str:
    texto = texto.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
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
    texto, quitado = leer_rtf(contenido)
    resultado = DocumentoExtraido(paginas=[PaginaExtraida(None, texto)])
    avisar_ocultos(resultado.avisos, [quitado])
    return resultado


FORMATOS = (Formato("rtf", frozenset({MIME_RTF}), extraer_rtf),)
