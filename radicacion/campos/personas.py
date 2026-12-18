from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

import yaml

from radicacion.campos.resultado import Resultado, ok, rechazo, revision
from radicacion.texto import colapsar_espacios, plegar

RUTA_PALABRAS = Path(__file__).parent / "catalogos" / "palabras.yaml"
_BASURA = set("|[]{}~^¨_=+*/\\@#$%<>")
_PERMITIDOS = set(" '’-.")
_CONSONANTES = re.compile(r"[bcdfgjklmnpqrstvwxz]{4,}")
_LONGITUD_COMPONENTE = 60
TIPOS_EMPRESA = frozenset({"NIT", "SX", "FI"})
CAMPOS_NOMBRE = frozenset({"nombre_afectado", "nombre_remitente"})


@lru_cache(maxsize=1)
def _palabras() -> dict[str, frozenset[str]]:
    datos = yaml.safe_load(RUTA_PALABRAS.read_text(encoding="utf-8"))
    return {clave: frozenset(valores) for clave, valores in datos.items() if isinstance(valores, list)}


def _clave(palabra: str) -> str:
    return plegar(palabra).strip(".,")


def _sin_dato(texto: str) -> bool:
    return colapsar_espacios(plegar(texto)).strip(" .") in _palabras()["sin_dato"]


def _tokens_nombre(texto: str) -> list[str]:
    """Palabras sin tildes ni puntos ('S.A.S.' → 'sas'); las letras sueltas seguidas forman una sigla ('S. A. S.')."""
    tokens: list[str] = []
    sigla = ""
    for t in re.findall(r"[a-z0-9]+", plegar(texto).replace(".", "")):
        if len(t) == 1 and t.isalpha():
            sigla += t
            continue
        tokens.extend([sigla, t] if sigla else [t])
        sigla = ""
    return [*tokens, sigla] if sigla else tokens


def es_razon_social(texto: str) -> bool:
    tokens = _tokens_nombre(texto)
    entidad = _palabras()["empresa"]
    unido = " ".join(tokens)
    if any(t in entidad for t in tokens) or any(" " in p and re.search(rf"\b{p}\b", unido) for p in entidad):
        return True
    while tokens and (any(c.isdigit() for c in tokens[-1]) or tokens[-1] in _SIGLAS_TIPO):
        tokens.pop()
    return bool(tokens) and tokens[-1] in _palabras()["formas_societarias"] - {"en"}


_SIGLA_DOCUMENTO = (r"(?:identificad[oa]\s+con\s+)?(?:(?:la\s+)?c[eé]dula(?:\s+de\s+(?:ciudadan[ií]a|extranjer[ií]a))?"
                    r"|documento(?:\s+de\s+identidad)?|n[uú]mero|C\.?\s?C|T\.?\s?I|C\.?\s?E|R\.?\s?C|P\.?\s?[AP]T?"
                    r"|N\.?\s?I\.?\s?T|N[º°]|No)\.?")
_DOCUMENTO_EN_NOMBRE = re.compile(
    rf"[\s,;:(\-–]*\b{_SIGLA_DOCUMENTO}(?:\s*(?:No\.?|N[º°]\.?|n[uú]mero))?\s*[:#.]?\s*\d[\d.,\s\-]*\)?",
    re.IGNORECASE)
_NUMERO_SUELTO = re.compile(r"(?<![\w])\d[\d.,\-]*(?![\w])")
_SIGLAS_TIPO = frozenset({"cc", "ti", "ce", "rc", "pa", "pp", "ppt", "nit", "no", "nº", "n°", "nro"})


def siglas_de_documento(texto: str) -> list[str]:
    """Palabras que pueden ser una sigla de tipo de documento ('CC', 'Pa', 'No'), escritas como sigla o no."""
    return [p for p in re.findall(r"[^\s,;:()]+", texto) if plegar(p).replace(".", "") in _SIGLAS_TIPO]


def _escrita_como_sigla(palabra: str, nombre_en_mayusculas: bool) -> bool:
    letras = palabra.strip(",;:")
    return any(c in letras for c in ".º°") or (letras.isupper() and not nombre_en_mayusculas)


def limpiar_nombre(valor: str) -> str:
    texto = _DOCUMENTO_EN_NOMBRE.sub(" ", valor or "")
    texto = _NUMERO_SUELTO.sub(" ", texto)
    palabras = colapsar_espacios(texto).strip(" ,;:-–(").split(" ")
    letras = [c for c in " ".join(palabras) if c.isalpha()]
    en_mayusculas = bool(letras) and all(c.isupper() for c in letras)
    while palabras and plegar(palabras[-1]).replace(".", "").strip(",;:") in _SIGLAS_TIPO \
            and _escrita_como_sigla(palabras[-1], en_mayusculas):
        palabras.pop()
    return " ".join(palabras).strip(" ,;:-–(")


def validar_nombre_persona(valor: str, tipo_documento: str | None = None) -> Resultado:
    if tipo_documento in TIPOS_EMPRESA:
        return validar_razon_social(valor)
    texto = colapsar_espacios((valor or "").replace(",", " "))
    if not texto:
        return rechazo("vacio")
    if _sin_dato(texto):
        return rechazo("sin_dato")
    palabras = texto.split(" ")
    while palabras and _clave(palabras[0]) in _palabras()["tratamientos"]:
        palabras.pop(0)
    nombre = " ".join(palabras)
    if not nombre:
        return rechazo("sin_nombre")
    motivo = _rechazo_nombre(nombre)
    if motivo:
        return rechazo(motivo, nombre)
    motivo = _revision_nombre(palabras)
    return revision(motivo, nombre) if motivo else ok(nombre)


def _rechazo_nombre(nombre: str) -> str | None:
    if any(c.isdigit() for c in nombre):
        return "contiene_digitos"
    if any(c in _BASURA for c in nombre):
        return "basura_ocr"
    if any(not (c.isalpha() or c in _PERMITIDOS) for c in nombre):
        return "caracteres_invalidos"
    if len(nombre) > 120:
        return "longitud_invalida"
    significativas = [_clave(p) for p in nombre.split(" ") if _clave(p) not in _palabras()["particulas"]]
    if significativas and all(p in _palabras()["formulario"] for p in significativas):
        return "palabra_de_formulario"
    return None


def _revision_nombre(palabras: list[str]) -> str | None:
    nombre = " ".join(palabras)
    if siglas_de_documento(nombre):
        return "contiene_tipo_documento"
    if es_razon_social(nombre):
        return "parece_razon_social"
    claves = [_clave(p) for p in palabras]
    significativas = [c for c in claves if c not in _palabras()["particulas"]]
    if any(c in _palabras()["formulario"] for c in significativas):
        return "contiene_palabra_de_formulario"
    if len(significativas) < 2:
        return "nombre_incompleto"
    if len(significativas) > 6:
        return "demasiadas_palabras"
    if len(" ".join(palabras)) < 5:
        return "nombre_corto"
    if any(len(p) > _LONGITUD_COMPONENTE for p in palabras):
        return "componente_largo"
    if any(len(p) == 2 and p.endswith(".") for p in palabras):
        return "con_iniciales"
    if any(len(c) == 1 and c != "y" for c in claves):
        return "letra_suelta"
    if any(sum(1 for a, b in zip(p, p[1:]) if a.islower() and b.isupper()) >= 2 for p in palabras):
        return "mayusculas_mezcladas"
    if sum(1 for c in claves if _CONSONANTES.search(c)) >= 2:
        return "consonantes_improbables"
    if any(a == b == c for a, b, c in zip(claves, claves[1:], claves[2:])):
        return "palabra_repetida"
    return None


def validar_razon_social(valor: str) -> Resultado:
    texto = colapsar_espacios(valor or "")
    if not texto:
        return rechazo("vacio")
    if _sin_dato(texto):
        return rechazo("sin_dato")
    if len(texto) > 200:
        return rechazo("longitud_invalida")
    if sum(c.isalpha() for c in texto) < 2:
        return rechazo("sin_letras", texto)
    claves = [_clave(p) for p in texto.split(" ")]
    if all(c in _palabras()["formulario"] for c in claves):
        return rechazo("palabra_de_formulario", texto)
    if any(c in _BASURA - {"@", "#"} for c in texto):
        return revision("basura_ocr", texto)
    return ok(texto, razon_social="si" if es_razon_social(texto) else "no")


IGUAL = "igual"
CERCANO = "cercano"
PARCIAL = "parcial"
DISTINTO = "distinto"


def _palabras_nombre(texto: str, razon_social: bool) -> list[str]:
    plano = plegar(texto or "").replace(".", "")
    omitidas = _palabras()["particulas"] | (_palabras()["formas_societarias"] if razon_social else frozenset())
    return [p for p in re.findall(r"[a-z0-9]+", plano) if p not in omitidas]


def a_una_edicion(a: str, b: str) -> bool:
    """Un carácter cambiado, quitado o agregado, o dos vecinos invertidos (sirve para palabras y números)."""
    if a == b or abs(len(a) - len(b)) > 1 or not a or not b:
        return False
    if len(a) == len(b):
        distintas = [i for i in range(len(a)) if a[i] != b[i]]
        return len(distintas) == 1 or (len(distintas) == 2 and distintas[1] == distintas[0] + 1
                                       and a[distintas[0]] == b[distintas[1]] and a[distintas[1]] == b[distintas[0]])
    corto, largo = sorted((a, b), key=len)
    return any(largo[:i] + largo[i + 1:] == corto for i in range(len(largo)))


def _a_una_letra(a: str, b: str) -> bool:
    return min(len(a), len(b)) >= 3 and a_una_edicion(a, b)


def _emparejar(a: list[str], b: list[str]) -> bool:
    """Cada palabra de `a` con una distinta de `b` a una letra de distancia (listas cortas: búsqueda exhaustiva)."""
    if not a:
        return True
    return any(_a_una_letra(a[0], x) and _emparejar(a[1:], b[:i] + b[i + 1:]) for i, x in enumerate(b))


def contrastar_nombres(solicitud: str, referencia: str, razon_social: bool = False) -> str:
    a, b = _palabras_nombre(solicitud, razon_social), _palabras_nombre(referencia, razon_social)
    if not a or not b:
        return DISTINTO
    ca, cb = Counter(a), Counter(b)
    if ca == cb:
        return IGUAL
    if len(a) == len(b):
        restantes_a, restantes_b = list((ca - cb).elements()), list((cb - ca).elements())
        if _emparejar(restantes_a, restantes_b):
            return CERCANO
    if not ca - cb or not cb - ca:
        return PARCIAL
    return DISTINTO


PALABRA_PARTIDA = "palabra_partida"
FINAL_PERDIDO = "final_perdido"
OTRA_ESCRITURA = "otra_escritura"
_GLIFOS = (("rn", "m"), ("cl", "d"), ("1", "i"), ("l", "i"), ("0", "o"))
_MISMO_SONIDO = str.maketrans({"v": "b", "z": "s", "y": "i", "w": "u"})


def _como_se_escribe(palabra: str) -> str:
    for leida, letra in _GLIFOS:
        palabra = palabra.replace(leida, letra)
    palabra = re.sub(r"(?<!c)h", "", palabra).translate(_MISMO_SONIDO)
    palabra = re.sub(r"qu(?=[ei])", "k", re.sub(r"c(?=[ei])", "s", palabra))
    return re.sub(r"(.)\1+", r"\1", re.sub(r"c(?!h)", "k", palabra))


def _unir_partidas(palabras: list[str], otras: list[str]) -> list[str]:
    faltan = Counter(otras) - Counter(palabras)
    for i in range(len(palabras) - 1):
        unida = palabras[i] + palabras[i + 1]
        if min(len(palabras[i]), len(palabras[i + 1])) >= 2 and len(unida) >= 5 and unida in faltan:
            return _unir_partidas([*palabras[:i], unida, *palabras[i + 2:]], otras)
    return palabras


def variacion_de_nombre(solicitud: str, referencia: str) -> str | None:
    # una letra final que cambia o sobra distingue a dos personas (Mario/María, Daniel/Daniela): no es variación
    a, b = _palabras_nombre(solicitud, False), _palabras_nombre(referencia, False)
    if len(a) < 2 or len(b) < 2 or Counter(a) == Counter(b):
        return None
    a, b = _unir_partidas(a, b), _unir_partidas(b, a)
    if Counter(a) == Counter(b):
        return PALABRA_PARTIDA
    if Counter(map(_como_se_escribe, a)) == Counter(map(_como_se_escribe, b)):
        return OTRA_ESCRITURA
    sobra, falta = Counter(a) - Counter(b), Counter(b) - Counter(a)
    if sum(sobra.values()) == 1 and sum(falta.values()) == 1:
        leida, registrada = next(iter(sobra)), next(iter(falta))
        if leida == a[-1] and len(leida) >= 4 and registrada[:-1] == leida and registrada[-1] not in "aeiouy":
            return FINAL_PERDIDO
    return None


def nombres_compatibles(solicitud: str, referencia: str) -> bool:
    a, b = _palabras_nombre(solicitud, False), _palabras_nombre(referencia, False)
    if len(a) < 2 or len(b) < 2:
        return False
    contraste = contrastar_nombres(solicitud, referencia)
    return contraste in (IGUAL, CERCANO) or (contraste == PARCIAL and sum((Counter(a) & Counter(b)).values()) >= 2)


def mismo_nombre_incompleto(solicitud: str, referencia: str) -> bool:
    a, b = Counter(_palabras_nombre(solicitud, False)), Counter(_palabras_nombre(referencia, False))
    return sum((a & b).values()) >= 3 and not a - b


def razon_social_corta_de(corta: str, completa: str) -> bool:
    a, b = _palabras_nombre(corta, True), _palabras_nombre(completa, True)
    return bool(a) and a != b and not Counter(a) - Counter(b) and b[-1] in a and len(b[-1]) >= 4


def nombre_abreviado_de(corto: str, completo: str) -> bool:
    if not corto or not completo or es_razon_social(corto) or es_razon_social(completo):
        return False
    a, b = _palabras_nombre(corto, False), _palabras_nombre(completo, False)
    return len(a) >= 2 and len(b) >= 2 and a[0] == b[0] and not Counter(a) - Counter(b)


def es_entidad_propia(texto: str) -> bool:
    from radicacion.campos.contacto import propios
    palabras = set(_palabras_nombre(texto, True))
    return any((propio := set(_palabras_nombre(n, True))) and propio <= palabras for n in propios()["nombres"])


def validar_nombre_o_razon_social(valor: str, tipo_documento: str | None = None) -> Resultado:
    """Remitente: razón social si su documento es NIT o el texto trae forma societaria o palabra de entidad."""
    if es_entidad_propia(valor or ""):
        return rechazo("entidad_propia", valor)
    if tipo_documento in TIPOS_EMPRESA or es_razon_social(valor or ""):
        resultado = validar_razon_social(valor)
        if resultado.valido and tipo_documento and tipo_documento not in TIPOS_EMPRESA:
            return revision("razon_social_con_documento_de_persona", resultado.normalizado or valor)
        return resultado
    return validar_nombre_persona(valor)
