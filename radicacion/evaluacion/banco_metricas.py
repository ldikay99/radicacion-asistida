"""Métricas del banco de OCR: errores de caracteres y palabras."""
from __future__ import annotations

import math
import re
import statistics
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

import numpy as np

from radicacion.campos.documentos import NIT, separar_tipo
from radicacion.dominio.modelos import Fragmento, TipoDocumento
from radicacion.evaluacion.banco_paginas import CAMPOS_CRITICOS, Campo
from radicacion.p1_recepcion.extraccion import extraer_de_fragmento
from radicacion.p1_recepcion.ocr.metricas import UMBRALES
from radicacion.texto import colapsar_espacios, plegar, solo_digitos

UMBRAL_CER_ERRADA = 0.10
CONFIANZA_ALTA = UMBRALES.min_confianza
MAX_CARACTERES_BLANCA = 5
TRAMOS_CONFIANZA = (0.0, 0.55, 0.80, 0.90, 0.95)
_DE_EXTRACCION = {"documento_identidad": "documento", "nit": "nit", "fecha": "fecha",
                  "numero_siniestro": "siniestro", "radicado_referenciado": "radicado"}
_PUNTUACION = ".,;:()¿?¡!\"'«»"


def normalizar(texto: str) -> str:
    return colapsar_espacios(unicodedata.normalize("NFC", texto))


def sin_tildes(texto: str) -> str:
    descompuesto = unicodedata.normalize("NFD", texto)
    return unicodedata.normalize("NFC", "".join(c for c in descompuesto if unicodedata.category(c) != "Mn"))


def distancia(a: Sequence, b: Sequence) -> int:
    """Distancia de Levenshtein; cada fila de la tabla se calcula vectorizada con un mínimo acumulado."""
    if len(a) < len(b):
        a, b = b, a
    if not b:
        return len(a)
    vocabulario = {s: i for i, s in enumerate(set(a) | set(b))}
    fila_b = np.array([vocabulario[s] for s in b], dtype=np.int32)
    indices = np.arange(len(b) + 1, dtype=np.int64)
    previa = indices.copy()
    for i, simbolo in enumerate(a, start=1):
        candidatos = np.minimum(previa[:-1] + (fila_b != vocabulario[simbolo]), previa[1:] + 1)
        actual = np.concatenate(([i], candidatos))
        previa = np.minimum.accumulate(actual - indices) + indices
    return int(previa[-1])


def tasa_error(referencia: Sequence, lectura: Sequence) -> float:
    if not referencia:
        return 0.0 if len(lectura) <= MAX_CARACTERES_BLANCA else 1.0
    return min(distancia(referencia, lectura) / len(referencia), 1.0)


def cer(referencia: str, lectura: str, tildes: bool = True) -> float:
    ref, lei = normalizar(referencia), normalizar(lectura)
    if not tildes:
        ref, lei = sin_tildes(ref), sin_tildes(lei)
    if not ref:
        return tasa_error("", lei)
    return tasa_error(ref, lei)


def wer(referencia: str, lectura: str) -> float:
    ref, lei = normalizar(referencia).split(), normalizar(lectura).split()
    if not ref:
        return tasa_error([], lei)
    return tasa_error(ref, lei)


def palabras_recuperadas(referencia: str, lectura: str) -> float | None:
    def palabras(texto: str) -> Counter[str]:
        return Counter(p for p in (t.strip(_PUNTUACION) for t in normalizar(texto).split()) if p)

    ref = palabras(referencia)
    if not ref:
        return None
    return round(sum((ref & palabras(lectura)).values()) / sum(ref.values()), 4)


_NUMEROS = re.compile(r"\d+(?:[.,]\d+)*")


def valores_leidos(texto: str, extraidos: dict[str, set[str]]) -> dict[str, set[str]]:
    numeros = {solo_digitos(m).lstrip("0") for m in _NUMEROS.findall(texto)}
    return {"documento": numeros, "nit": numeros, "siniestro": numeros, "fecha": extraidos["fecha"],
            "radicado": extraidos["radicado"]}


def valores_extraidos(texto: str) -> dict[str, set[str]]:
    """Valores normalizados que las reglas de extracción de P1 obtienen del texto, por campo crítico."""
    fragmento = Fragmento(solicitud_id="banco", documento_id="banco", documento_nombre="banco",
                          tipo_documento=TipoDocumento.ANEXO, texto=texto)
    valores: dict[str, set[str]] = {c: set() for c in CAMPOS_CRITICOS}
    for dato in extraer_de_fragmento(fragmento):
        campo = _DE_EXTRACCION.get(dato.campo)
        if campo == "documento":
            tipo, numero = separar_tipo(dato.valor)
            if tipo != NIT:
                valores[campo].add(solo_digitos(numero).lstrip("0"))
        elif campo == "fecha":
            try:
                valores[campo].add(datetime.strptime(dato.valor, "%d/%m/%Y").date().isoformat())
            except ValueError:
                valores[campo].add(dato.valor)
        elif campo:
            valores[campo].add(dato.valor)
    return valores


def _nombre_presente(nombre: str, plegado: str) -> bool:
    patron = r"(?<![a-z0-9])" + re.escape(colapsar_espacios(plegar(nombre))) + r"(?![a-z0-9])"
    return re.search(patron, plegado) is not None


@dataclass(frozen=True)
class EvaluacionCampos:
    """Por campo crítico impreso: esperados."""
    conteos: dict[str, dict[str, int]]

    @property
    def fallidos(self) -> list[str]:
        return [c for c, n in self.conteos.items() if n["correctos"] < n["esperados"] or n["errados"]]


_CLAVES_CAMPO = ("esperados", "correctos", "extraidos", "errados", "manuscritos_esperados", "manuscritos_correctos")


def evaluar_campos(campos: Iterable[Campo], lectura: str) -> EvaluacionCampos:
    extraidos = valores_extraidos(lectura)
    leidos = valores_leidos(lectura, extraidos)
    plegado = colapsar_espacios(plegar(lectura))
    esperados: dict[str, set[str]] = {c: set() for c in CAMPOS_CRITICOS}
    conteos = {c: Counter() for c in CAMPOS_CRITICOS}
    vistos: set[tuple[str, str]] = set()
    for campo in campos:
        clave = (campo.nombre, plegar(campo.valor) if campo.nombre == "nombre" else campo.valor)
        if clave in vistos:
            continue
        vistos.add(clave)
        esperados[campo.nombre].add(campo.valor)
        if campo.nombre == "nombre":
            leido = extraido = _nombre_presente(campo.valor, plegado)
        else:
            leido, extraido = campo.valor.lstrip("0") in leidos[campo.nombre], campo.valor in extraidos[campo.nombre]
        if campo.manuscrito:
            conteos[campo.nombre].update(manuscritos_esperados=1, manuscritos_correctos=int(leido))
        else:
            conteos[campo.nombre].update(esperados=1, correctos=int(leido), extraidos=int(extraido))
    for nombre, valores in extraidos.items():
        conteos[nombre]["errados"] += len(valores - esperados[nombre])
    return EvaluacionCampos({c: {k: conteos[c][k] for k in _CLAVES_CAMPO} for c in CAMPOS_CRITICOS
                             if any(conteos[c].values())})


@dataclass(frozen=True)
class LecturaPagina:
    """Lo que el motor devolvió para una página: texto, confianza mínima de sus partes, estado y motivos."""
    texto: str
    confianza: float | None
    revision: bool
    origenes: tuple[str, ...] = ()
    motivos: tuple[str, ...] = ()


def evaluar_pagina(identidad: dict, texto_referencia: str, campos: tuple[Campo, ...], lectura: LecturaPagina,
                   ilegible: bool) -> dict:
    valor_cer = cer(texto_referencia, lectura.texto)
    evaluacion = evaluar_campos(campos, lectura.texto)
    manuscrito = any(c.manuscrito for c in campos)
    errada = valor_cer > UMBRAL_CER_ERRADA or bool(evaluacion.fallidos)
    return {
        **identidad,
        "ilegible": ilegible, "manuscrito": manuscrito,
        "caracteres_referencia": len(normalizar(texto_referencia)), "caracteres_leidos": len(normalizar(lectura.texto)),
        "cer": round(valor_cer, 4), "cer_sin_tildes": round(cer(texto_referencia, lectura.texto, tildes=False), 4),
        "wer": round(wer(texto_referencia, lectura.texto), 4),
        "palabras_recuperadas": palabras_recuperadas(texto_referencia, lectura.texto),
        "confianza": None if lectura.confianza is None else round(lectura.confianza, 4),
        "origenes": list(lectura.origenes), "motivos": list(lectura.motivos),
        "campos": evaluacion.conteos, "campos_fallidos": evaluacion.fallidos,
        "lectura_errada": errada, "debe_revision": ilegible or manuscrito or errada, "fue_a_revision": lectura.revision,
    }


def _media(valores: Iterable[float | None], decimales: int = 4) -> float | None:
    lista = [v for v in valores if v is not None]
    return round(statistics.fmean(lista), decimales) if lista else None


def _percentil(valores: Sequence[float], q: float) -> float | None:
    if not valores:
        return None
    return round(float(np.percentile(np.array(valores, dtype=np.float64), q)), 3)


def _tasa(parte: int, total: int) -> float | None:
    return round(parte / total, 4) if total else None


def _confianza_alta(pagina: dict) -> bool:
    return pagina["confianza"] is not None and pagina["confianza"] >= CONFIANZA_ALTA


def resumir(paginas: Sequence[dict]) -> dict:
    campos: dict[str, Counter] = {}
    for p in paginas:
        for nombre, conteo in p["campos"].items():
            campos.setdefault(nombre, Counter()).update(conteo)
    total = Counter()
    for conteo in campos.values():
        total.update(conteo)
    revision = Counter(("debe" if p["debe_revision"] else "no_debe")
                       + ("_y_fue" if p["fue_a_revision"] else "_y_no_fue") for p in paginas)
    segundos = [p["segundos"] for p in paginas if p.get("segundos") is not None]
    return {
        "paginas": len(paginas),
        "cer_medio": _media(p["cer"] for p in paginas),
        "cer_sin_tildes_medio": _media(p["cer_sin_tildes"] for p in paginas),
        "wer_medio": _media(p["wer"] for p in paginas),
        "palabras_recuperadas_media": _media(p["palabras_recuperadas"] for p in paginas),
        "confianza_media": _media(p["confianza"] for p in paginas),
        "exactitud_campos": _tasa(total["correctos"], total["esperados"]),
        "exactitud_extraccion": _tasa(total["extraidos"], total["esperados"]),
        "valores_errados": total["errados"],
        "campos": {nombre: {"esperados": c["esperados"], "correctos": c["correctos"], "extraidos": c["extraidos"],
                            "errados": c["errados"], "exactitud": _tasa(c["correctos"], c["esperados"])}
                   for nombre, c in sorted(campos.items()) if c["esperados"] or c["errados"]},
        "manuscritos": {"esperados": total["manuscritos_esperados"], "correctos": total["manuscritos_correctos"],
                        "exactitud": _tasa(total["manuscritos_correctos"], total["manuscritos_esperados"])},
        "revision": {k: revision[k] for k in ("debe_y_fue", "debe_y_no_fue", "no_debe_y_fue", "no_debe_y_no_fue")},
        "lecturas_erradas": sum(p["lectura_errada"] for p in paginas),
        "errores_confianza_alta": sum(p["lectura_errada"] and _confianza_alta(p) for p in paginas),
        "errores_silenciosos": sum(p["lectura_errada"] and _confianza_alta(p) and not p["fue_a_revision"]
                                   for p in paginas),
        "segundos_mediana": _percentil(segundos, 50),
        "segundos_p95": _percentil(segundos, 95),
        "memoria_pico_mb": _maximo(paginas, "memoria_mb"),
        "memoria_tesseract_pico_mb": _maximo(paginas, "memoria_tesseract_mb"),
        "memoria_trabajador_pico_mb": _maximo(paginas, "memoria_trabajador_mb"),
        "memoria_trabajador_residente_pico_mb": _maximo(paginas, "memoria_trabajador_residente_mb"),
        "limite_trabajador_mb": _maximo(paginas, "limite_trabajador_mb"),
        "pico_sobre_limite": _maximo(paginas, "pico_sobre_limite"),
    }


def _maximo(paginas: Sequence[dict], clave: str) -> float | None:
    return max((p[clave] for p in paginas if p.get(clave) is not None), default=None)


def calibracion(paginas: Sequence[dict]) -> list[dict]:
    """Por tramo de confianza reportada: páginas."""
    tramos = [*zip(TRAMOS_CONFIANZA, (*TRAMOS_CONFIANZA[1:], 1.0))]
    filas = []
    for desde, hasta in tramos:
        grupo = [p for p in paginas if p["confianza"] is not None and desde <= p["confianza"]
                 and (p["confianza"] < hasta or hasta == 1.0)]
        filas.append(_fila_calibracion(f"{desde:.2f}-{hasta:.2f}", grupo))
    filas.append(_fila_calibracion("sin_confianza", [p for p in paginas if p["confianza"] is None]))
    return filas


def _fila_calibracion(tramo: str, grupo: list[dict]) -> dict:
    confianza, error = _media(p["confianza"] for p in grupo), _media(p["cer"] for p in grupo)
    return {"tramo": tramo, "paginas": len(grupo), "confianza_media": confianza, "cer_medio": error,
            "lecturas_erradas": sum(p["lectura_errada"] for p in grupo),
            "brecha": None if confianza is None or error is None else round(confianza - (1 - error), 4)}


@dataclass(frozen=True)
class Tolerancias:
    """Cambios permitidos frente a la línea base antes de marcar una regresión."""
    cer: float = 0.02
    campos: float = 0.05
    errores: int = 0
    errores_relativos: float = 0.0
    tiempo: float = 0.5
    tiempo_minimo_s: float = 0.5


TOLERANCIAS_GLOBALES = Tolerancias(cer=0.05, campos=0.10, errores=2, errores_relativos=0.25)


def comparar(actual: dict, base: dict, tol: Tolerancias = Tolerancias(), estricta: bool = True,
             tiempos: bool = True) -> dict:
    """Regresiones y mejoras de un perfil frente a su línea base."""
    regresiones: list[str] = []
    mejoras: list[str] = []

    def revisar(ambito: str, nombre: str, antes, ahora, limite: float, mayor_es_peor: bool) -> None:
        if antes is None or ahora is None:
            return
        cambio = (ahora - antes) if mayor_es_peor else (antes - ahora)
        texto = f"{ambito}: {nombre} {antes} → {ahora}"
        if cambio > limite:
            regresiones.append(f"{texto} (tolerancia {limite})")
        elif cambio < -limite:
            mejoras.append(texto)

    def conteo(nombre: str, antes: int, ahora: int) -> None:
        revisar("global", nombre, antes, ahora, max(tol.errores, math.ceil(antes * tol.errores_relativos)), True)

    g, b = actual["global"], base["global"]
    revisar("global", "CER medio", b["cer_medio"], g["cer_medio"], tol.cer, True)
    revisar("global", "exactitud de campos", b["exactitud_campos"], g["exactitud_campos"], tol.campos, False)
    conteo("valores errados", b["valores_errados"], g["valores_errados"])
    conteo("errores silenciosos", b["errores_silenciosos"], g["errores_silenciosos"])
    if not estricta:
        return {"regresiones": regresiones, "mejoras": mejoras}
    conteo("errores con confianza alta", b["errores_confianza_alta"], g["errores_confianza_alta"])
    conteo("debían ir a revisión y no fueron", b["revision"]["debe_y_no_fue"], g["revision"]["debe_y_no_fue"])
    for medida in ("segundos_mediana", "segundos_p95"):
        if tiempos and b[medida] is not None:
            revisar("global", medida, b[medida], g[medida], max(b[medida] * tol.tiempo, tol.tiempo_minimo_s), True)
    for familia, fb in base.get("por_familia", {}).items():
        fa = actual.get("por_familia", {}).get(familia)
        if fa is None:
            continue
        revisar(familia, "CER medio", fb["cer_medio"], fa["cer_medio"], tol.cer, True)
        revisar(familia, "exactitud de campos", fb["exactitud_campos"], fa["exactitud_campos"], tol.campos, False)
    return {"regresiones": regresiones, "mejoras": mejoras}
