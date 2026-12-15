"""Segunda lectura de los campos críticos de una página: cédula, NIT, siniestro, radicado, fechas y números largos."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from radicacion.campos.documentos import separar_nit, validar_documento, validar_nit
from radicacion.campos.validadores import validar_fecha, validar_radicado, validar_siniestro
from radicacion.puertos import Caja, LineaOCR, PalabraOCR, ResultadoOCR
from radicacion.texto import buscar_fechas, plegar

CONFIANZA_SEGURA = 0.80
MAX_CAMPOS = 200
VARIANTES = ("gris", "otsu", "mediana")
MIN_VOTOS = 2
DIGITOS = "0123456789.-/,:;"

_ANCLAS = (
    ("siniestro", re.compile(r"siniestro|evento|furat|furel")),
    ("nit", re.compile(r"(?<![a-z])nit(?![a-z])")),
    ("radicado", re.compile(r"radicad|expediente")),
    ("cedula", re.compile(r"(?<![a-z])c\.?\s?c(?![a-z])|cedula|documento|identificad|(?<![a-z])numero(?![a-z])")),
)
_NUMERICA = re.compile(r"^[\d.,\-/:]*\d[\d.,\-/:]*[.,;:]?$")
_RADICADO = re.compile(r"^(?:ENT|SAL|EXP)[\d\-]{6,}[.,;:]?$")
_SEPARADORES = re.compile(r"[^\d]")
_FECHA = re.compile(r"\d{1,2}([/\-.])\d{1,2}\1(?:\d{4}|\d{2})[.,;:]?|\d{1,2},\d{1,2},\d{4}[.,;:]?")


@dataclass(frozen=True)
class Ubicado:
    campo: str
    texto: str
    caja: Caja
    confianza: float

    def caja_de_lectura(self) -> Caja:
        """De un radicado."""
        if self.campo != "radicado":
            return self.caja
        x0, y0, x1, y1 = self.caja
        digitos = max(len(_SEPARADORES.sub("", self.texto)), 1)
        return x0 + (x1 - x0) * (3 * 0.65 + 0.2) / (3 * 0.65 + digitos * 0.5), y0, x1, y1

    def lectura(self, texto: str) -> str:
        return f"{self.texto[:3].upper()}{texto}" if self.campo == "radicado" and texto else texto


@dataclass
class CampoLeido:
    campo: str
    texto_ocr: str
    caja: Caja
    lecturas: tuple[str, ...] = ()
    valor: str | None = None
    estado: str = "dudoso"
    propuesta: str | None = None
    texto_final: str | None = None


def ubicar(resultado: ResultadoOCR) -> list[Ubicado]:
    """Grupos de palabras de cada línea que parecen un campo crítico, con su tipo y su caja."""
    lineas = _palabras_por_linea(resultado)
    ubicados: list[Ubicado] = []
    for linea, palabras in lineas:
        antes = ""
        grupo: list[PalabraOCR] = []
        for palabra in palabras + [None]:
            if palabra is not None and _es_parte(palabra.texto, grupo):
                grupo.append(palabra)
                continue
            if grupo:
                campo = _tipo(antes, grupo)
                if campo is not None and all(p.caja for p in grupo):
                    ubicados.append(Ubicado(campo, " ".join(p.texto for p in grupo), _union(grupo),
                                            min(p.confianza for p in grupo)))
                antes = ""
                grupo = []
            if palabra is not None:
                antes = f"{antes} {plegar(palabra.texto)}"[-40:]
    return ubicados[:MAX_CAMPOS]


def _palabras_por_linea(resultado: ResultadoOCR) -> list[tuple[LineaOCR, list[PalabraOCR]]]:
    """Las palabras de cada línea, en orden (el texto de cada línea es la unión de sus palabras)."""
    palabras = list(resultado.palabras)
    salida, i = [], 0
    for linea in resultado.lineas:
        n = len(linea.texto.split())
        grupo = palabras[i:i + n]
        if len(grupo) != n or " ".join(p.texto for p in grupo) != " ".join(linea.texto.split()):
            return []
        salida.append((linea, grupo))
        i += n
    return salida if i == len(palabras) else []


def _es_parte(texto: str, grupo: list[PalabraOCR]) -> bool:
    if _RADICADO.match(texto.upper()):
        return not grupo
    if not _NUMERICA.match(texto):
        return False
    return not grupo or not _RADICADO.match(grupo[0].texto.upper())


def _tipo(antes: str, grupo: list[PalabraOCR]) -> str | None:
    texto = " ".join(p.texto for p in grupo)
    digitos = _SEPARADORES.sub("", texto)
    if _RADICADO.match(grupo[0].texto.upper()):
        return "radicado"
    if _FECHA.fullmatch(texto):
        return "fecha"
    if len(digitos) < 3:
        return None
    for campo, patron in _ANCLAS:
        if patron.search(antes):
            return campo
    return "numero" if len(digitos) >= 6 else None


def _union(palabras: list[PalabraOCR]) -> Caja:
    cajas = [p.caja for p in palabras if p.caja]
    return (min(c[0] for c in cajas), min(c[1] for c in cajas), max(c[2] for c in cajas), max(c[3] for c in cajas))


def normalizar(campo: str, texto: str) -> str | None:
    """Valor comparable de una lectura (None si no tiene la forma del campo)."""
    texto = texto.strip().strip(".,;:")
    if campo != "radicado" and re.search(r"[A-Za-z]", texto):
        return None
    if campo == "fecha":
        fechas = buscar_fechas(punto_de_fecha(texto))
        return fechas[0][0].isoformat() if len(fechas) == 1 else None
    if campo == "radicado":
        limpio = re.sub(r"[\s\-]", "", texto.upper())
        return limpio if _RADICADO.match(limpio) else None
    if campo == "nit":
        base, dv = separar_nit(texto)
        return f"{base}-{dv}" if base and dv else (base or None)
    digitos = _SEPARADORES.sub("", texto)
    return digitos if len(digitos) >= 3 else None


def valido(campo: str, valor: str) -> bool:
    if campo == "cedula":
        return validar_documento(valor, "CC").valido
    if campo == "nit":
        return "-" in valor and validar_nit(valor).valido
    if campo == "siniestro":
        return validar_siniestro(valor).valido
    if campo == "radicado":
        return validar_radicado(valor).valido
    if campo == "fecha":
        return validar_fecha(valor).valido
    return len(valor) >= 6


def necesita_relectura(u: Ubicado, pagina_dudosa: bool) -> bool:
    if pagina_dudosa or u.confianza < CONFIANZA_SEGURA:
        return True
    valor = normalizar(u.campo, u.texto)
    return valor is None or (u.campo != "numero" and not valido(u.campo, valor))


def _valido_en_pagina(campo: str, texto: str) -> str | None:
    valor = normalizar(campo, texto)
    return valor if valor is not None and valido(campo, valor) else None


def decidido(campo: str, texto_ocr: str, lecturas: list[str]) -> bool:
    """Ya se puede votar: la lectura de la página es válida y una variante la repite."""
    original = _valido_en_pagina(campo, texto_ocr)
    normalizadas = [normalizar(campo, t) for t in lecturas]
    if original is not None:
        return original in normalizadas
    cuenta = Counter(v for v in normalizadas if v)
    return any(n >= MIN_VOTOS and valido(campo, v) for v, n in cuenta.items())


def votar(campo: CampoLeido) -> None:
    """Decide el campo (ver el docstring del módulo)."""
    normalizadas = [(normalizar(campo.campo, t), t) for t in campo.lecturas]
    original = _valido_en_pagina(campo.campo, campo.texto_ocr)
    if original is not None:
        confirmada = any(v == original for v, _ in normalizadas)
        campo.estado, campo.valor = ("confirmado", original) if confirmada else ("dudoso", None)
        return
    cuenta = Counter(v for v, _ in normalizadas if v)
    if not cuenta:
        return
    (valor, votos), *resto = cuenta.most_common()
    if votos < MIN_VOTOS or (resto and resto[0][1] == votos) or not valido(campo.campo, valor):
        return
    texto = next(t.strip().strip(".,;:") for v, t in normalizadas if v == valor)
    campo.valor, campo.propuesta = valor, punto_de_fecha(texto) if campo.campo == "fecha" else texto
    if campo.campo == "nit":
        campo.estado, campo.texto_final = "corregido", campo.propuesta
    else:
        campo.estado = "propuesto"


def punto_de_fecha(texto: str) -> str:
    """El OCR suele leer el punto de una fecha (29.06.2026) como coma."""
    m = re.fullmatch(r"(\d{1,2}),(\d{1,2}),(\d{4})([.,;:]?)", texto.strip())
    if not m:
        return texto
    fecha = f"{m.group(1)}.{m.group(2)}.{m.group(3)}"
    return texto.replace(m.group(0), fecha + m.group(4)) if validar_fecha(fecha).valido else texto
