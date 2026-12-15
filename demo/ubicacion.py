"""Ubicación del VALOR de un dato dentro de su cita, en el texto o en las palabras de una página."""
from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

Caja = tuple[float, float, float, float]

EXACTO = "exacto"
VALOR = "valor"
SOLO_CITA = "solo_cita"
NO_UBICADA = "no_ubicada"

_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre")
_MINIMO_CITA = 0.72
_MINIMO_PALABRA = 0.8


def normalizar(texto: str) -> str:
    """Minúsculas, sin tildes y solo letras y dígitos."""
    plano = unicodedata.normalize("NFKD", str(texto).lower())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in plano if not unicodedata.combining(c)))


def digitos(texto: str) -> str:
    return re.sub(r"\D", "", str(texto))


@dataclass(frozen=True)
class Token:
    norma: str
    inicio: int
    fin: int


@dataclass
class Resultado:
    estado: str
    valor: list[tuple[int, int]] = field(default_factory=list)
    cita: list[tuple[int, int]] = field(default_factory=list)
    motivo: str = ""


def tokens_de_texto(texto: str) -> list[Token]:
    """Palabras del texto con su posición (caracteres)."""
    salida = []
    for m in re.finditer(r"[^\s/\-–—_|]+", texto):
        norma = normalizar(m.group())
        if norma:
            salida.append(Token(norma, m.start(), m.end()))
    return salida


def tokens_de_palabras(palabras: list[str]) -> list[Token]:
    """Palabras de una página (PDF u OCR). Una palabra con guiones o barras se parte en tokens que comparten caja."""
    salida = []
    for i, palabra in enumerate(palabras):
        for parte in re.split(r"[/\-–—_|]+", palabra):
            norma = normalizar(parte)
            if norma:
                salida.append(Token(norma, i, i + 1))
    return salida


def variantes(valor: str, mostrado: str | None = None) -> list[list[str]]:
    """Secuencias de tokens normalizados con que el valor puede aparecer escrito (la primera es la principal)."""
    salida: list[list[str]] = []

    def agregar(seq: list[str]) -> None:
        seq = [t for t in seq if t]
        if seq and seq not in salida:
            salida.append(seq)

    for crudo in (valor, mostrado):
        if not crudo:
            continue
        texto = str(crudo)
        m = re.fullmatch(r"\s*(\d{4})-(\d{2})-(\d{2})\s*", texto)
        if m:
            a, mes, d = int(m[1]), int(m[2]), int(m[3])
            try:
                date(a, mes, d)
            except ValueError:
                pass
            else:
                agregar([f"{d:02d}", f"{mes:02d}", str(a)])
                agregar([str(d), str(mes), str(a)])
                agregar([str(d), "de", _MESES[mes - 1], "de", str(a)])
                agregar([f"{d:02d}", "de", _MESES[mes - 1], "de", str(a)])
                agregar([_MESES[mes - 1], str(d), "de", str(a)])
                agregar([f"{d:02d}", _MESES[mes - 1][:3], str(a)])
                agregar([str(d), _MESES[mes - 1][:3], str(a)])
                agregar([str(a), f"{mes:02d}", f"{d:02d}"])
                continue
        texto = re.sub(r"\s*\(\d+\)\s*$", "", texto)
        agregar([t.norma for t in tokens_de_texto(texto)])
    return salida


def _es_numerico(seq: list[str]) -> bool:
    junto = "".join(seq)
    return len(digitos(junto)) >= 5 and len(digitos(junto)) >= 0.8 * len(junto)


def _parecido(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if a.isdigit() or b.isdigit():
        return 1.0 if digitos(a) == digitos(b) else 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def buscar_valor(tokens: list[Token], seq: list[str], desde: int = 0, hasta: int | None = None) -> list[tuple[int, int]]:
    """Apariciones del valor en tokens[desde:hasta] como rangos [i, j) de tokens."""
    hasta = len(tokens) if hasta is None else min(hasta, len(tokens))
    hallados: list[tuple[int, int]] = []
    if _es_numerico(seq):
        objetivo = digitos("".join(seq))
        for i in range(desde, hasta):
            acumulado = ""
            for j in range(i, min(hasta, i + 8)):
                parte = digitos(tokens[j].norma)
                if not parte:
                    break
                acumulado += parte
                if acumulado == objetivo or (j == i and acumulado.startswith(objetivo) and len(acumulado) - len(objetivo) <= 1
                                             and len(objetivo) >= 7):
                    hallados.append((i, j + 1))
                    break
                if not objetivo.startswith(acumulado):
                    break
        return _sin_solapes(hallados)
    n = len(seq)
    for i in range(desde, hasta - n + 1):
        if all(_parecido(tokens[i + k].norma, seq[k]) >= _MINIMO_PALABRA for k in range(n)):
            hallados.append((i, i + n))
    return _sin_solapes(hallados)


def _palabras_en_desorden(tokens: list[Token], seq: list[str], desde: int, hasta: int) -> list[tuple[int, int]]:
    """Cada palabra (de 3 o más letras) de un valor de texto, en cualquier orden, dentro de la ventana."""
    if len(seq) < 2 or _es_numerico(seq):
        return []
    rangos: list[tuple[int, int]] = []
    for palabra in seq:
        if len(palabra) < 3:
            continue
        i = next((k for k in range(desde, min(hasta, len(tokens)))
                  if (k, k + 1) not in rangos and _parecido(tokens[k].norma, palabra) >= _MINIMO_PALABRA), None)
        if i is None:
            return []
        rangos.append((i, i + 1))
    return sorted(rangos)


def _sin_solapes(rangos: list[tuple[int, int]]) -> list[tuple[int, int]]:
    salida: list[tuple[int, int]] = []
    for r in rangos:
        if not salida or r[0] >= salida[-1][1]:
            salida.append(r)
    return salida


def buscar_cita(tokens: list[Token], cita: str) -> tuple[int, int] | None:
    """Ventana de tokens que mejor coincide con la cita (tolerante a OCR, tildes, signos y saltos de línea)."""
    buscadas = [t.norma for t in tokens_de_texto(cita)]
    if not buscadas or not tokens:
        return None
    normas = [t.norma for t in tokens]
    objetivo = " ".join(buscadas)
    n = len(buscadas)
    mejor, ventana = 0.0, None
    for tam in sorted({max(1, n - 2), max(1, n - 1), n, n + 1, n + 2}):
        for i in range(0, max(1, len(normas) - tam + 1)):
            if _parecido(normas[i], buscadas[0]) < 0.5 and _parecido(normas[min(i + tam, len(normas)) - 1], buscadas[-1]) < 0.5:
                continue
            comparador = difflib.SequenceMatcher(None, objetivo, " ".join(normas[i:i + tam]), autojunk=False)
            umbral = max(mejor, _MINIMO_CITA)
            if comparador.real_quick_ratio() < umbral or comparador.quick_ratio() < umbral:
                continue
            razon = comparador.ratio()
            if razon > mejor:
                mejor, ventana = razon, (i, min(i + tam, len(normas)))
    if ventana is None or mejor < _MINIMO_CITA:
        return None
    elegidas = set(normas[ventana[0]:ventana[1]])
    largos = [t for t in buscadas if len(digitos(t)) >= 6]
    if any(not any(digitos(t) == digitos(e) for e in elegidas) for t in largos):
        return None
    return ventana


def ubicar(tokens: list[Token], cita: str | None, valor: str | None, mostrado: str | None = None) -> Resultado:
    """Ubica la cita y, dentro de ella, el valor. Sin certeza, no resalta otra cosa."""
    seqs = variantes(valor or "", mostrado)
    ventana = buscar_cita(tokens, cita) if cita else None
    if ventana is not None:
        margen = 2
        desde, hasta = max(0, ventana[0] - margen), ventana[1] + margen
        for seq in seqs:
            dentro = buscar_valor(tokens, seq, desde, hasta)
            if dentro:
                return Resultado(EXACTO, valor=[dentro[0]], cita=[ventana])
        for seq in seqs:
            partes = _palabras_en_desorden(tokens, seq, desde, hasta)
            if partes:
                return Resultado(EXACTO, valor=partes, cita=[ventana])
        return Resultado(SOLO_CITA, cita=[ventana], motivo="el valor no aparece tal cual en la cita")
    for seq in seqs:
        if len("".join(seq)) < 6:
            continue
        en_pagina = buscar_valor(tokens, seq)
        if len(en_pagina) == 1:
            return Resultado(VALOR, valor=en_pagina, motivo="la cita no se ubicó; el valor es único en la página")
    return Resultado(NO_UBICADA, motivo="cita no ubicada en la página")


def rangos_de_texto(tokens: list[Token], rangos: list[tuple[int, int]], texto: str) -> list[tuple[int, int]]:
    """Rangos de tokens → rangos de caracteres del texto, sin los signos de los extremos (", 123." → "123")."""
    salida = []
    for i, j in rangos:
        a, b = tokens[i].inicio, tokens[j - 1].fin
        while a < b and not texto[a].isalnum():
            a += 1
        while b > a and not texto[b - 1].isalnum():
            b -= 1
        salida.append((a, b))
    return salida


def ubicar_en_texto(texto: str, cita: str | None, valor: str | None, mostrado: str | None = None) -> dict:
    """Para el cuerpo del correo o el texto leído: posiciones de caracteres del valor y de la cita."""
    tokens = tokens_de_texto(texto or "")
    r = ubicar(tokens, cita, valor, mostrado)
    return {"estado": r.estado, "valor": rangos_de_texto(tokens, r.valor, texto or ""),
            "cita": rangos_de_texto(tokens, r.cita, texto or ""),
            "motivo": r.motivo}
