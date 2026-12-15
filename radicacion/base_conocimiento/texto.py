"""Normalización de texto compartida por la búsqueda local (SQLite) y la de BigQuery."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from radicacion.texto import plegar

MAX_CARACTERES_CONSULTA = 1000
MAX_PALABRAS = 32
MAX_EXACTOS = 10

PALABRAS_VACIAS = frozenset(
    """
    a al algo ante cual cuales como con contra cuando cuanto de del desde donde dos e el ella ellos
    en entre era es esa ese eso esta este esto fue ha hay la las le les lo los mas me mi muy no nos
    o otra otro para pero por porque que quien se segun ser si sin sobre son su sus tambien te tiene
    tu un una uno unos unas y ya yo hola favor gracias cordial saludo dice indica
    """.split()
)

_ABREVIATURA = re.compile(r"(?<![a-z0-9])((?:[a-z]\.){2,})")
_SEPARADOR_MILES = re.compile(r"(?<=\d)[.\s,](?=\d{3}(?!\d))")
_TOKEN_EXACTO = re.compile(r"[a-z0-9](?:[a-z0-9\-_/]*[a-z0-9])?")
_PALABRA = re.compile(r"[a-z0-9]+")


def indexable(texto: str) -> str:
    """Texto normalizado con siglas con puntos unidas (C.C. -> cc, N.I.T. -> nit)."""
    return _ABREVIATURA.sub(lambda m: m.group(1).replace(".", ""), plegar(texto))


def compactar(texto: str) -> str:
    """Texto indexable sin separadores de miles en números (1.023.456.789 -> 1023456789)."""
    return _SEPARADOR_MILES.sub("", indexable(texto))


def palabras(texto: str, limite: int = MAX_PALABRAS) -> list[str]:
    """Palabras normalizadas, sin vacías ni repetidas, en orden de aparición."""
    vistas: dict[str, None] = {}
    for token in _PALABRA.findall(indexable(texto)):
        if len(token) > 1 and token not in PALABRAS_VACIAS:
            vistas.setdefault(token, None)
        if len(vistas) >= limite:
            break
    return list(vistas)


def tokens_exactos(texto: str, limite: int = MAX_EXACTOS) -> list[str]:
    """Tokens que se buscan literalmente: contienen dígitos (documentos, siniestros, radicados, fechas)."""
    vistos: dict[str, None] = {}
    for token in _TOKEN_EXACTO.findall(compactar(texto)):
        if len(token) >= 3 and any(c.isdigit() for c in token):
            vistos.setdefault(token, None)
        if len(vistos) >= limite:
            break
    return list(vistos)


def raiz(palabra: str) -> str:
    """Raíz simple para coincidir por prefijo (plurales y derivados): identificacion -> identific."""
    if len(palabra) < 6 or palabra.isdigit():
        return palabra
    return palabra[: max(5, math.ceil(len(palabra) * 0.7))]


@dataclass(frozen=True)
class ConsultaPreparada:
    """Consulta ya normalizada y separada por canal. Nunca se concatena en SQL: solo viaja como parámetro."""
    texto: str
    exactos: tuple[str, ...]
    palabras: tuple[str, ...]
    raices: tuple[str, ...]

    @property
    def vacia(self) -> bool:
        return not (self.exactos or self.palabras)


def preparar_consulta(consulta: str) -> ConsultaPreparada:
    texto = (consulta or "")[:MAX_CARACTERES_CONSULTA]
    lista = palabras(texto)
    raices = tuple(dict.fromkeys(raiz(p) for p in lista))
    return ConsultaPreparada(texto=texto, exactos=tuple(tokens_exactos(texto)), palabras=tuple(lista), raices=raices)
