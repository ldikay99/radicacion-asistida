"""Comparación de palabras guía y citas (reglas, validación e IA simulada)."""
from __future__ import annotations

import re
from radicacion.seguridad.instrucciones import normalizar
from radicacion.texto import colapsar_espacios, fechas_en, plegar, solo_digitos

__all__ = ["contar_palabras", "fechas_en", "normalizar_espacios", "patron_palabra", "plegar", "solo_digitos"]


def normalizar_espacios(texto: str) -> str:
    """NFKC, sin caracteres invisibles y con espacios colapsados: base de la comparación de citas."""
    return colapsar_espacios(normalizar(texto))


def patron_palabra(palabra: str) -> re.Pattern[str]:
    """Patrón de palabra completa (admite plural simple) sobre texto plegado."""
    return re.compile(r"(?<!\w)" + re.escape(plegar(palabra)) + r"(?:es|s)?(?!\w)")


def contar_palabras(texto_plegado: str, palabras: list[str]) -> int:
    """Cuántas palabras guía distintas aparecen en el texto (ya plegado)."""
    return sum(1 for p in palabras if patron_palabra(p).search(texto_plegado))
