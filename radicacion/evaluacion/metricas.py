"""Métricas de calidad: clasificación, campos, decisión automática, curva de umbral y lectura OCR."""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from radicacion.dominio.modelos import Caso, MotivoRevision, OrigenDecision
from radicacion.evaluacion.etiquetas import DESTINO_AUTOMATICA, DESTINO_FORMULARIO, Etiqueta
from radicacion.p1_recepcion.ocr.metricas import UMBRALES, Umbrales
from radicacion.p2_analisis.conciliacion import comparar
from radicacion.p2_analisis.radicador import valores_sugeridos

UMBRALES_CURVA: tuple[float, ...] = tuple(round(0.80 + i / 100, 2) for i in range(20))
DECISION_AUTOMATICA = "automatica"
DECISION_FORMULARIO = "formulario"
DECISION_SIN_CASO = "sin_caso"
ERROR_CLASIFICACION = "clasificacion"
ERROR_SUBTIPO = "subtipo"
ERROR_DESTINO = "debia_ir_al_formulario"
_MOTIVO_UMBRAL = MotivoRevision.CONFIANZA_BAJO_UMBRAL.value


@dataclass(frozen=True)
class Observacion:
    """Lo que el sistema decidió y sugirió para una solicitud."""
    id: str
    solicitud_id: str | None
    decision: str
    confianza: float = 0.0
    bloqueos: frozenset[str] = frozenset()
    motivos: tuple[str, ...] = ()
    tipo_gestion: str | None = None
    subtipo: str | None = None
    valores: dict[str, str] | None = None

    @classmethod
    def desde_caso(cls, id: str, caso: Caso | None) -> Observacion:
        if caso is None:
            return cls(id, None, DECISION_SIN_CASO)
        automatica = caso.origen_decision == OrigenDecision.AUTOMATICA
        motivos = tuple(caso.motivos_revision)
        return cls(
            id=id, solicitud_id=caso.solicitud_id,
            decision=DECISION_AUTOMATICA if automatica else DECISION_FORMULARIO,
            confianza=caso.validacion.confianza_ajustada if caso.validacion else 0.0,
            bloqueos=frozenset() if automatica else frozenset(motivos) - {_MOTIVO_UMBRAL},
            motivos=() if automatica else motivos,
            tipo_gestion=caso.sugerencia.tipo_gestion.value if caso.sugerencia else None,
            subtipo=caso.sugerencia.subtipo if caso.sugerencia else None,
            valores=valores_sugeridos(caso))

    def automatica_con(self, umbral: float) -> bool:
        return self.decision != DECISION_SIN_CASO and not self.bloqueos and self.confianza >= umbral


@dataclass(frozen=True)
class PaginaOCR:
    """Una página (o región) leída con OCR: archivo de la solicitud."""
    archivo: str | None
    primera: float | None
    final: float | None
    reintento: bool
    segundos: float


def lectura_ocr(paginas: Sequence[PaginaOCR], etiquetas: Mapping[str, Etiqueta],
                umbrales: Umbrales = UMBRALES) -> dict:
    """Confianza y tiempo del OCR por etiqueta de dificultad (una página cuenta en cada etiqueta de su solicitud)."""
    grupos: dict[str, list[PaginaOCR]] = {}
    for pagina in paginas:
        etiqueta = etiquetas.get(pagina.archivo or "")
        for dificultad in (etiqueta.dificultad if etiqueta and etiqueta.dificultad else ("sin_etiqueta",)):
            grupos.setdefault(dificultad, []).append(pagina)
    return {"umbral_vision": umbrales.min_confianza, "umbral_dudosa": umbrales.confianza_pagina_dudosa,
            "por_dificultad": {nombre: _grupo_ocr(grupo, umbrales)
                               for nombre, grupo in [("todas", list(paginas)), *sorted(grupos.items())]}}


def _grupo_ocr(paginas: list[PaginaOCR], u: Umbrales) -> dict:
    primeras = [p.primera for p in paginas if p.primera is not None]
    finales = [p.final if p.final is not None else 0.0 for p in paginas]
    segundos = [p.segundos for p in paginas]
    return {
        "paginas": len(paginas),
        "confianza_primera_media": _media(primeras),
        "confianza_final_media": _media(finales),
        "confianza_final_minima": round(min(finales), 4) if finales else None,
        "con_reintento": sum(p.reintento for p in paginas),
        "bajo_vision": sum(f < u.min_confianza for f in finales),
        "bajo_dudosa": sum(f < u.confianza_pagina_dudosa for f in finales),
        "segundos_por_pagina": _media(segundos),
        "segundos_maximo": round(max(segundos), 3) if segundos else None,
    }


def _media(valores: Sequence[float]) -> float | None:
    return round(sum(valores) / len(valores), 4) if valores else None


def errores(observacion: Observacion, etiqueta: Etiqueta) -> list[str]:
    """Diferencias de contenido con la verdad (sin considerar el destino)."""
    resultado: list[str] = []
    if etiqueta.tipo_gestion and observacion.tipo_gestion != etiqueta.tipo_gestion:
        resultado.append(ERROR_CLASIFICACION)
    if etiqueta.subtipo and observacion.subtipo != etiqueta.subtipo:
        resultado.append(ERROR_SUBTIPO)
    valores = observacion.valores or {}
    resultado.extend(f"campo:{c}" for c, igual in comparar(valores, etiqueta.campos).items() if not igual)
    return resultado


def equivocada_si_automatica(observacion: Observacion, etiqueta: Etiqueta) -> list[str]:
    """Motivos por los que radicarla automáticamente sería un error. Vacío: radicarla así es correcto."""
    resultado = errores(observacion, etiqueta)
    if etiqueta.destino == DESTINO_FORMULARIO:
        resultado.append(ERROR_DESTINO)
    return resultado


def evaluar(pares: Sequence[tuple[Observacion, Etiqueta]], *, umbral: float, tolerancia: float = 0.0,
            umbrales: Sequence[float] = UMBRALES_CURVA) -> dict:
    """Informe de calidad sobre pares (observación, verdad)."""
    total = len(pares)
    malos = {o.id: equivocada_si_automatica(o, e) for o, e in pares}
    automaticas = [o for o, _ in pares if o.decision == DECISION_AUTOMATICA]
    equivocadas = [o for o in automaticas if malos[o.id]]
    curva = [_punto(pares, malos, t) for t in umbrales]
    return {
        "solicitudes": total,
        "umbral": umbral,
        "clasificacion": _clasificacion(pares),
        "campos": _campos(pares),
        "decision": {
            "automaticas": len(automaticas),
            "tasa_automatica": _tasa(len(automaticas), total),
            "automaticas_equivocadas": len(equivocadas),
            "tasa_automatica_equivocada": _tasa(len(equivocadas), len(automaticas)),
            "tasa_automatica_equivocada_sobre_total": _tasa(len(equivocadas), total),
            "al_formulario": sum(o.decision == DECISION_FORMULARIO for o, _ in pares),
            "sin_caso": sum(o.decision == DECISION_SIN_CASO for o, _ in pares),
            "destino_acertado": _tasa(sum(_destino(o) == e.destino for o, e in pares if e.destino),
                                      sum(bool(e.destino) for _, e in pares)),
            "automatizables_enviadas_al_formulario": sum(
                e.destino == DESTINO_AUTOMATICA and o.decision != DECISION_AUTOMATICA for o, e in pares),
        },
        "motivos_formulario": dict(Counter(m for o, _ in pares if o.decision == DECISION_FORMULARIO
                                           for m in o.motivos).most_common()),
        "curva_umbral": curva,
        "umbral_recomendado": _recomendacion(curva, tolerancia),
        "casos": [_caso(o, e, malos[o.id]) for o, e in pares],
    }


def _destino(observacion: Observacion) -> str:
    return DESTINO_AUTOMATICA if observacion.decision == DECISION_AUTOMATICA else DESTINO_FORMULARIO


def _tasa(parte: int, total: int) -> float:
    return round(parte / total, 4) if total else 0.0


def _clasificacion(pares: Sequence[tuple[Observacion, Etiqueta]]) -> dict:
    con_tipo = [(o, e) for o, e in pares if e.tipo_gestion]
    con_subtipo = [(o, e) for o, e in pares if e.subtipo]
    confusion = Counter(f"{e.tipo_gestion}->{o.tipo_gestion or 'sin_sugerencia'}" for o, e in con_tipo
                        if o.tipo_gestion != e.tipo_gestion)
    return {
        "evaluadas": len(con_tipo),
        "exactitud": _tasa(sum(o.tipo_gestion == e.tipo_gestion for o, e in con_tipo), len(con_tipo)),
        "exactitud_subtipo": _tasa(sum(o.subtipo == e.subtipo for o, e in con_subtipo), len(con_subtipo)),
        "confusiones": dict(confusion.most_common()),
    }


def _campos(pares: Sequence[tuple[Observacion, Etiqueta]]) -> dict:
    """Por campo: precisión (sugeridos correctos / sugeridos) y cobertura (sugeridos correctos / esperados)."""
    conteo: dict[str, Counter[str]] = {}
    for o, e in pares:
        valores = o.valores or {}
        for campo, esperado in e.campos.items():
            sugerido = valores.get(campo)
            c = conteo.setdefault(campo, Counter())
            c["esperados"] += esperado is not None
            c["sugeridos"] += sugerido is not None
            c["correctos"] += esperado is not None and sugerido is not None and \
                comparar({campo: sugerido}, {campo: esperado}).get(campo, False)
    return {campo: {"esperados": c["esperados"], "sugeridos": c["sugeridos"], "correctos": c["correctos"],
                    "precision": _tasa(c["correctos"], c["sugeridos"]) if c["sugeridos"] else None,
                    "cobertura": _tasa(c["correctos"], c["esperados"]) if c["esperados"] else None}
            for campo, c in sorted(conteo.items())}


def _punto(pares: Sequence[tuple[Observacion, Etiqueta]], malos: dict[str, list[str]], umbral: float) -> dict:
    automaticas = [o for o, _ in pares if o.automatica_con(umbral)]
    equivocadas = sum(bool(malos[o.id]) for o in automaticas)
    return {"umbral": umbral, "automaticas": len(automaticas), "tasa_automatica": _tasa(len(automaticas), len(pares)),
            "automaticas_equivocadas": equivocadas,
            "tasa_automatica_equivocada": _tasa(equivocadas, len(automaticas))}


def _recomendacion(curva: list[dict], tolerancia: float) -> dict:
    criterio = f"umbral más bajo con tasa de radicación automática equivocada <= {tolerancia}"
    candidatos = [p for p in curva if p["automaticas"] and p["tasa_automatica_equivocada"] <= tolerancia]
    if not candidatos:
        return {"umbral": None, "criterio": criterio,
                "motivo": "ningún umbral del rango produce radicación automática dentro de la tolerancia"}
    mejor = min(candidatos, key=lambda p: p["umbral"])
    return {"umbral": mejor["umbral"], "criterio": criterio, "tasa_automatica": mejor["tasa_automatica"],
            "tasa_automatica_equivocada": mejor["tasa_automatica_equivocada"]}


def _caso(o: Observacion, e: Etiqueta, malos: list[str]) -> dict:
    return {
        "id": o.id, "solicitud_id": o.solicitud_id, "decision": o.decision, "confianza": o.confianza,
        "motivos": list(o.motivos), "tipo_esperado": e.tipo_gestion, "tipo_sugerido": o.tipo_gestion,
        "subtipo_esperado": e.subtipo, "subtipo_sugerido": o.subtipo, "destino_esperado": e.destino,
        "errores": errores(o, e), "automatica_equivocada": o.decision == DECISION_AUTOMATICA and bool(malos),
        "dificultad": list(e.dificultad),
    }
