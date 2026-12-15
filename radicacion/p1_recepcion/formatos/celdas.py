"""Valor de una celda de hoja de cálculo tal como se ve, con la convención de Colombia."""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

_SECCION_CONDICION = re.compile(r"\[[^\]]*\]")
_LITERAL = re.compile(r'"([^"]*)"|\\(.)|_.|\*.')
_ESPACIOS = re.compile(r"\s+")


def texto(valor: object) -> str:
    """Texto de una celda en una sola línea (los saltos dentro de la celda pasan a espacio; '|' a '/')."""
    return _ESPACIOS.sub(" ", str(valor)).strip().replace("|", "/")


def mostrar(valor: object, formato: str | None = None) -> str:
    """Valor de la celda como se ve con `formato` (código de formato de número de Excel u OpenDocument)."""
    if valor is None:
        return ""
    if isinstance(valor, bool):
        return "VERDADERO" if valor else "FALSO"
    if isinstance(valor, datetime):
        return fecha_hora(valor, formato)
    if isinstance(valor, date):
        return f"{valor.day:02d}/{valor.month:02d}/{valor.year:04d}"
    if isinstance(valor, time):
        return valor.strftime("%H:%M:%S" if valor.second else "%H:%M")
    if isinstance(valor, timedelta):
        return str(valor)
    if isinstance(valor, (int, float, Decimal)):
        return numero(valor, formato)
    return texto(valor)


def fecha_hora(valor: datetime, formato: str | None = None) -> str:
    """dd/mm/aaaa, con la hora si el formato la muestra (o, sin formato, si no es medianoche)."""
    dia = f"{valor.day:02d}/{valor.month:02d}/{valor.year:04d}"
    codigo = _sin_literales((formato or "").split(";")[0]).lower()
    if formato and formato.strip().lower() != "general":
        con_hora = bool(re.search(r"[hs]", codigo))
        con_fecha = bool(re.search(r"[dy]", codigo)) or ("m" in codigo and not con_hora)
    else:
        con_hora, con_fecha = bool(valor.hour or valor.minute or valor.second), True
    if not con_hora:
        return dia
    hora = valor.strftime("%H:%M:%S" if valor.second or "ss" in codigo else "%H:%M")
    return f"{dia} {hora}" if con_fecha else hora


def _sin_literales(formato: str) -> str:
    return _LITERAL.sub("", _SECCION_CONDICION.sub("", formato))


def general(valor: int | float | Decimal) -> str:
    """Número completo, sin exponente y con 15 cifras significativas como máximo (la precisión de la hoja)."""
    if isinstance(valor, int):
        return str(valor)
    try:
        decimal = Decimal(f"{float(valor):.15g}")
    except (InvalidOperation, ValueError, OverflowError):
        return str(valor)
    if not decimal.is_finite():
        return str(valor)
    texto_numero = format(decimal, "f")
    if "." in texto_numero:
        texto_numero = texto_numero.rstrip("0").rstrip(".")
    return texto_numero.replace(".", ",") if texto_numero != "-0" else "0"


def numero(valor: int | float | Decimal, formato: str | None) -> str:
    """Número con el código de formato (las secciones positivo;negativo;cero se respetan)."""
    if not formato or formato.strip().lower() in ("general", "@", "standard"):
        return general(valor)
    secciones = formato.split(";")
    try:
        negativo = float(valor) < 0
        cero = float(valor) == 0
    except (TypeError, ValueError, OverflowError):
        return general(valor)
    seccion = secciones[0]
    signo = "-" if negativo else ""
    if negativo and len(secciones) > 1 and secciones[1].strip():
        seccion, signo = secciones[1], ""
    elif cero and len(secciones) > 2 and secciones[2].strip():
        seccion = secciones[2]
    return _aplicar(abs(valor), _SECCION_CONDICION.sub("", seccion), signo)


def _aplicar(valor: int | float | Decimal, seccion: str, signo: str) -> str:
    patron = _LITERAL.sub(lambda m: "\x00", seccion)
    marcadores = re.search(r"[0#?][0#?,.\s]*", patron)
    if marcadores is None or re.search(r"[eE][+-]|/", patron):
        return signo + general(valor)
    porcentaje = "%" in patron
    if porcentaje:
        valor = Decimal(str(valor)) * 100 if not isinstance(valor, Decimal) else valor * 100
    mascara = marcadores.group(0).replace(" ", "")
    entero, _, fraccion = mascara.partition(".")
    escala = 0
    while entero.endswith(","):
        escala += 1
        entero = entero[:-1]
    decimales = sum(1 for c in fraccion if c in "0#?")
    minimo = sum(1 for c in fraccion if c == "0")
    ceros = sum(1 for c in entero if c == "0")
    miles = "," in entero
    cuerpo = _redondear(valor, decimales, escala)
    parte_entera, _, parte_decimal = cuerpo.partition(".")
    parte_decimal = parte_decimal.rstrip("0").ljust(minimo, "0") if decimales else ""
    parte_entera = parte_entera.lstrip("0").rjust(ceros, "0") if ceros else parte_entera.lstrip("0")
    if miles:
        parte_entera = _con_miles(parte_entera)
    texto_numero = parte_entera + ("," + parte_decimal if parte_decimal else "")
    antes = _literales(seccion[:_posicion(seccion, marcadores.start())])
    despues = _literales(seccion[_posicion(seccion, marcadores.end()):])
    return f"{signo}{antes}{texto_numero or '0'}{despues}".strip()


def _redondear(valor: int | float | Decimal, decimales: int, escala: int) -> str:
    try:
        decimal = Decimal(f"{float(valor):.15g}") if not isinstance(valor, (int, Decimal)) else Decimal(valor)
    except (InvalidOperation, ValueError, OverflowError):
        return str(valor)
    if escala:
        decimal = decimal / (Decimal(1000) ** escala)
    cuantizado = decimal.quantize(Decimal(1).scaleb(-decimales), rounding=ROUND_HALF_UP)
    return format(cuantizado, "f")


def _con_miles(entero: str) -> str:
    grupos = []
    while len(entero) > 3:
        grupos.insert(0, entero[-3:])
        entero = entero[:-3]
    return ".".join([entero, *grupos]) if entero else ".".join(grupos)


def _posicion(seccion: str, posicion_en_patron: int) -> int:
    """Posición en la sección original que corresponde a `posicion_en_patron` (cada literal ocupa 1 en el patrón)."""
    original = patron = 0
    while patron < posicion_en_patron and original < len(seccion):
        literal = _LITERAL.match(seccion, original)
        original = literal.end() if literal else original + 1
        patron += 1
    return original


def _literales(fragmento: str) -> str:
    """Texto fijo de un trozo de formato: comillas, escapes y símbolos de moneda o unidades."""
    salida = []
    posicion = 0
    while posicion < len(fragmento):
        literal = _LITERAL.match(fragmento, posicion)
        if literal:
            if literal.group(1) is not None:
                salida.append(literal.group(1))
            elif literal.group(2) is not None:
                salida.append(literal.group(2))
            elif literal.group(0).startswith("_"):
                salida.append(" ")
            posicion = literal.end()
            continue
        caracter = fragmento[posicion]
        if caracter in "$€£¥%-+()/: " or caracter.isalpha():
            salida.append(caracter)
        posicion += 1
    return "".join(salida)
