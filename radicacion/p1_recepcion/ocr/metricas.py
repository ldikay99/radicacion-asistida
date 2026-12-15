"""Calidad de un texto leído (capa nativa u OCR) y de un resultado de OCR."""
from __future__ import annotations

import gzip
import json
import re
import threading
from dataclasses import dataclass
from importlib import resources

from radicacion.puertos import ResultadoOCR
from radicacion.texto import plegar

_VALIDOS = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9 .,;:()/%°ºª\"'¿?¡!$#@\-\n\r\t|_*+=&]")
_BASURA = re.compile(r"[�-\x00-\x08\x0b\x0c\x0e-\x1f]|\(cid:\d+\)")
_TOKENS = re.compile(r"\S+")
_ALFABETICOS = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{3,}")
_REPETICIONES = re.compile(r"(.)\1{4,}")


@dataclass(frozen=True)
class Umbrales:
    min_caracteres: int = 25
    min_validos: float = 0.90
    max_basura: float = 0.01
    min_diccionario: float = 0.60
    min_palabras_para_diccionario: int = 8
    longitud_media: tuple[float, float] = (2.5, 12.0)
    max_un_caracter: float = 0.30
    max_repeticiones: float = 0.05
    min_confianza: float = 0.80
    confianza_pagina_dudosa: float = 0.55
    confianza_dudosa: float = 0.60
    max_dudosas: float = 0.10
    min_calidad: float = 0.50
    max_probabilidad_defecto: float = 0.50
    cobertura_region: tuple[float, float] = (0.10, 0.60)
    max_regiones_imagen: int = 4
    ppp_baja_resolucion: float = 150.0
    min_pixeles_imagen: int = 50_000


UMBRALES = Umbrales()
DEFECTOS_IRREPARABLES = {"blurry": "borrosa", "document_cutoff": "cortada", "text_cutoff": "cortada"}


@dataclass(frozen=True)
class MetricasTexto:
    caracteres: int
    validos: float
    basura: float
    diccionario: float | None
    longitud_media: float
    un_caracter: float
    repeticiones: float


def medir(texto: str) -> MetricasTexto:
    utiles = [c for c in texto if not c.isspace()]
    total = max(len(texto), 1)
    tokens = [t for t in _TOKENS.findall(texto) if t != "|"]
    alfabeticos = [plegar(t) for t in _ALFABETICOS.findall(texto)]
    diccionario = None
    if alfabeticos:
        lexico = _lexico()
        diccionario = sum(1 for p in alfabeticos if p in lexico) / len(alfabeticos)
    return MetricasTexto(
        caracteres=len(utiles),
        validos=len(_VALIDOS.findall(texto)) / total,
        basura=len(_BASURA.findall(texto)) / total,
        diccionario=diccionario,
        longitud_media=sum(len(t) for t in tokens) / len(tokens) if tokens else 0.0,
        un_caracter=sum(1 for t in tokens if len(t) == 1) / len(tokens) if tokens else 0.0,
        repeticiones=sum(len(m.group(0)) for m in _REPETICIONES.finditer(texto)) / total,
    )


def problema_texto(m: MetricasTexto, u: Umbrales = UMBRALES, palabras: int = 0) -> str | None:
    """Motivo por el que el texto se considera mal leído, o None si es aceptable."""
    if m.caracteres < u.min_caracteres:
        return "texto_insuficiente"
    if m.basura > u.max_basura:
        return "caracteres_basura"
    if m.validos < u.min_validos:
        return "caracteres_no_validos"
    if m.repeticiones > u.max_repeticiones:
        return "secuencias_repetidas"
    if not u.longitud_media[0] <= m.longitud_media <= u.longitud_media[1]:
        return "forma_de_palabras"
    if m.un_caracter > u.max_un_caracter:
        return "palabras_de_un_caracter"
    if m.diccionario is not None and palabras >= u.min_palabras_para_diccionario and m.diccionario < u.min_diccionario:
        return "palabras_fuera_de_diccionario"
    return None


def evaluar_texto(texto: str, u: Umbrales = UMBRALES) -> str | None:
    return problema_texto(medir(texto), u, len(_ALFABETICOS.findall(texto)))


def evaluar_ocr(resultado: ResultadoOCR, u: Umbrales = UMBRALES) -> str | None:
    """Motivo de rechazo de un resultado de OCR (confianza, tokens dudosos, calidad de imagen y forma del texto)."""
    if resultado.confianza_media is not None and resultado.confianza_media < u.min_confianza:
        return "confianza_baja"
    if resultado.palabras:
        dudosas = sum(1 for p in resultado.palabras if p.confianza < u.confianza_dudosa)
        if dudosas / len(resultado.palabras) > u.max_dudosas:
            return "palabras_dudosas"
    if resultado.calidad is not None and resultado.calidad < u.min_calidad:
        return "calidad_imagen"
    return evaluar_texto(resultado.texto, u)


def defecto_irreparable(resultado: ResultadoOCR, u: Umbrales = UMBRALES) -> str | None:
    """'borrosa' o 'cortada' cuando el motor lo reporta con calidad baja: reintentar no lo arregla."""
    if resultado.calidad is None or resultado.calidad >= u.min_calidad:
        return None
    for defecto, motivo in DEFECTOS_IRREPARABLES.items():
        if resultado.defectos.get(defecto, 0.0) > u.max_probabilidad_defecto:
            return motivo
    return None


_SOLO_LETRAS = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+")
_NUMERICO = re.compile(r"[$#(]?\d[\d.,:/\-]*[%)]?[.,;:]?")
_PUNTUACION = ".,;:()¿?¡!\"'-"


def puntaje(resultado: ResultadoOCR, u: Umbrales = UMBRALES) -> float:
    lexico = _lexico()
    total = 0.0
    for p in resultado.palabras:
        if p.confianza < u.confianza_dudosa:
            continue
        limpia = p.texto.strip(_PUNTUACION)
        if not limpia:
            continue
        if _SOLO_LETRAS.fullmatch(limpia):
            peso = 1.0 if len(limpia) < 3 or plegar(limpia) in lexico else 0.5
        elif _NUMERICO.fullmatch(p.texto):
            peso = 1.0
        else:
            peso = 0.2
        total += len(limpia) * peso * p.confianza
    if not resultado.palabras:
        return min(len(resultado.texto.strip()), 500) * 0.1
    return total


def confianza_media(palabras) -> float | None:
    """Media de la confianza ponderada por la longitud de cada palabra."""
    total = sum(len(p.texto) for p in palabras)
    if not total:
        return None
    return sum(p.confianza * len(p.texto) for p in palabras) / total


_lexico_cache: frozenset[str] | None = None
_candado = threading.Lock()


def _lexico() -> frozenset[str]:
    global _lexico_cache
    if _lexico_cache is None:
        with _candado:
            if _lexico_cache is None:
                ruta = resources.files("spellchecker") / "resources" / "es.json.gz"
                with ruta.open("rb") as f:
                    palabras = json.loads(gzip.decompress(f.read()))
                _lexico_cache = frozenset(plegar(p) for p in palabras)
    return _lexico_cache
