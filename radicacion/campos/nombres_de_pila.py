from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml

from radicacion.texto import plegar

RUTA_NOMBRES = Path(__file__).parent / "catalogos" / "nombres_de_pila.yaml"
HOMBRE, MUJER = "HOMBRE", "MUJER"
_PARTICULAS = frozenset({"de", "del", "la", "las", "los", "y", "san", "santa", "da", "do", "dos", "van", "von"})


@lru_cache(maxsize=1)
def _listas() -> dict[str, frozenset[str]]:
    datos = yaml.safe_load(RUTA_NOMBRES.read_text(encoding="utf-8"))
    return {clave: frozenset(valores) for clave, valores in datos.items() if isinstance(valores, list)}


def es_nombre_de_pila(palabra: str) -> bool:
    listas = _listas()
    clave = plegar(palabra)
    return any(clave in listas[lista] for lista in ("femenino", "masculino", "ambiguos"))


def _genero(palabra: str) -> str | None:
    listas = _listas()
    return MUJER if palabra in listas["femenino"] else HOMBRE if palabra in listas["masculino"] else None


def _leer(nombres: list[tuple[str, bool]], resto: list[tuple[str, bool]], al_final: bool) -> dict[str, bool]:
    """Géneros que dicen `nombres` si `resto` son los apellidos, y si cada uno es firme (no puede ser un apellido)."""
    listas = _listas()
    dichos: dict[str, list[bool]] = {}
    for i, (palabra, tras_particula) in enumerate(nombres):
        genero = _genero(palabra)
        # Tras una partícula es una advocación ("de Jesús", "del Carmen") o parte del apellido.
        if genero is None or tras_particula:
            continue
        propio = palabra not in listas["tambien_apellidos"]
        if i and genero not in dichos and (palabra in listas["acompanan"] or dichos and not propio and len(resto) < 2):
            continue
        dichos.setdefault(genero, []).append(propio)
    if len(dichos) > 1:
        return dict.fromkeys(dichos, False)
    desconocidas = any(p not in listas["apellidos"] | listas["tambien_apellidos"] for p, _ in resto)
    # Con una palabra sin identificar, un solo nombre al final puede ser el segundo apellido: "Yorlenis Díaz Ricardo".
    minimo = 2 if al_final and desconocidas else 1
    return {g: len(veces) >= minimo and (any(veces) or len(veces) > 1) for g, veces in dichos.items()}


def genero_por_nombre(nombre: str | None) -> str | None:
    """Género que dicen los nombres de pila, antes o después de los apellidos; None si no es claro."""
    palabras: list[tuple[str, bool]] = []
    tras_particula = False
    for p in re.findall(r"[a-zñ]+", plegar(nombre or "")):
        if p in _PARTICULAS:
            tras_particula = True
            continue
        palabras.append((p.replace("ñ", "n"), tras_particula))
        tras_particula = False
    if len(palabras) < 2:
        return None
    if len(palabras) == 3 and not es_nombre_de_pila(palabras[0][0]) and es_nombre_de_pila(palabras[1][0]):
        lecturas = [(palabras[1:], palabras[:1], True)]
    else:
        corte = min(2, len(palabras) - 1)
        lecturas = [(palabras[:corte], palabras[corte:], False), (palabras[corte:], palabras[:corte], True)]
    listas = _listas()
    leidos = [_leer(*lectura) for lectura in lecturas]
    firmes = {g for dichos in leidos for g, firme in dichos.items() if firme}
    if firmes:
        return firmes.pop() if len(firmes) == 1 else None
    dudosos = {g for dichos in leidos for g in dichos}
    conocidas = all(es_nombre_de_pila(p) or p in listas["apellidos"] for p, _ in palabras)
    return dudosos.pop() if len(dudosos) == 1 and conocidas else None
