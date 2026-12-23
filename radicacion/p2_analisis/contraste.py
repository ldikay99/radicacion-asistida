from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from radicacion.dominio.modelos import Evidencia, Fragmento, SugerenciaIA, TipoDocumento, TipoGestion
from radicacion.puertos import EjemploClasificacion
from radicacion.reglas.catalogo import Catalogo

PRECEDENTES = 15
MINIMO_PRECEDENTES = 5
CONFIANZA_EN_DUDA = 0.6
ORIGEN = "determinacion_origen"
JUNTAS = "comunicaciones_juntas"
DISCREPANCIA = "voto:tipo_solicitud"
_MAX_JUSTIFICACION = 1200
_MAX_CITA = 300

_JUNTA = re.compile(r"junta\s+(?:regional|nacional|de\s+calificaci[oó]n)", re.I)
_FORMULARIO = re.compile(r"informaci[oó]n\s+general\s+del\s+dictamen|formulario\s+de\s+(?:dictamen\s+)?(?:para\s+)?"
                         r"(?:la\s+)?calificaci[oó]n\s+de\s+la\s+p[eé]rdida", re.I)
_CALIFICADORA = re.compile(r"entidad\s+calificadora\b[\s\S]{0,160}", re.I)
_NOTIFICA = re.compile(r"[^\n]{0,80}\b(?:notificaci[oó]n|notificar|notificamos|ha\s+emitido|emisi[oó]n\s+del?\s+dictamen)\b"
                       r"[^\n]{0,80}", re.I)
_PAGINAS_DEL_FORMULARIO = 12
_INICIO_DEL_OFICIO = 3


@dataclass(frozen=True)
class Prueba:
    subtipo: str
    evidencias: tuple[Evidencia, ...]
    explicacion: str


def contrastar(s: SugerenciaIA | None, fragmentos: Sequence[Fragmento], precedentes: Sequence[EjemploClasificacion],
               catalogo: Catalogo, confianza_propia: float | None = None) -> SugerenciaIA | None:
    """La confianza del tipo de solicitud queda alta solo si el texto lo prueba o así se registró lo parecido."""
    if s is None or s.tipo_gestion != TipoGestion.MEDICINA_LABORAL or not s.subtipo:
        return s
    prueba = quien_califica(fragmentos)
    if prueba is not None and prueba.subtipo == s.subtipo:
        if DISCREPANCIA not in s.discrepancias or confianza_propia is None:
            return s
        return s.model_copy(update={"confianza": confianza_propia,
                                    "discrepancias": [d for d in s.discrepancias if d != DISCREPANCIA]})
    if prueba is not None and prueba.subtipo == ORIGEN and s.subtipo in ("perdida_capacidad_laboral", JUNTAS):
        return _en_duda(s, ORIGEN, s.subtipo, prueba.explicacion, prueba.evidencias)
    similares = [p.subtipo for p in precedentes if p.tipo_gestion == s.tipo_gestion.value and p.subtipo]
    if len(similares) < MINIMO_PRECEDENTES:
        return s
    a_favor = similares.count(s.subtipo)
    otros = Counter(x for x in similares if x != s.subtipo).most_common(1)
    if not otros or a_favor / len(similares) >= s.confianza:
        return s
    otro, veces = otros[0]
    if veces >= a_favor:
        nombre = catalogo.tipos[s.tipo_gestion].subtipos[otro].nombre
        return _en_duda(s, s.subtipo, otro, f"Solicitudes parecidas se registraron más como «{nombre}» "
                                            f"({veces} de {len(similares)}): confirme cuál es.")
    return s.model_copy(update={"confianza": round(a_favor / len(similares), 2),
                                "alternativas": [otro] if veces > 1 else []})


def _en_duda(s: SugerenciaIA, subtipo: str, otro: str, explicacion: str,
             evidencias: Sequence[Evidencia] = ()) -> SugerenciaIA:
    return s.model_copy(update={
        "subtipo": subtipo, "alternativas": [otro], "confianza": min(s.confianza, CONFIANZA_EN_DUDA),
        "justificacion": f"{explicacion} {s.justificacion}"[:_MAX_JUSTIFICACION],
        "evidencias_clasificacion": [*evidencias, *s.evidencias_clasificacion],
        "discrepancias": list(dict.fromkeys([*s.discrepancias, DISCREPANCIA]))})


def quien_califica(fragmentos: Sequence[Fragmento]) -> Prueba | None:
    """El dictamen que se comunica es de la entidad que califica: una junta, o una EPS, AFP o aseguradora."""
    cuerpo: list[Fragmento] = []
    documentos: dict[str, list[Fragmento]] = {}
    for f in fragmentos:
        if f.sospechoso:
            continue
        if f.tipo_documento == TipoDocumento.CUERPO:
            cuerpo.append(f)
        else:
            documentos.setdefault(f.documento_nombre, []).append(f)
    calificadoras, oficio = [], list(cuerpo)
    for paginas in documentos.values():
        if not _FORMULARIO.search("\n".join(f.texto for f in paginas[:6])):
            oficio += paginas[:_INICIO_DEL_OFICIO]
            continue
        hallada = next(((f, m) for f in paginas[:_PAGINAS_DEL_FORMULARIO] if (m := _CALIFICADORA.search(f.texto))), None)
        if hallada is None:
            return None
        calificadoras.append(hallada)
    if not calificadoras:
        return None
    de_junta = [bool(_JUNTA.search(m.group(0))) for _, m in calificadoras]
    nombra_junta = next((_evidencia(f, m) for f in oficio if (m := _JUNTA.search(f.texto))), None)
    calificadora = _evidencia(*calificadoras[0])
    if all(de_junta) and nombra_junta is not None:
        return Prueba(JUNTAS, (nombra_junta, calificadora), "El dictamen adjunto lo emite una junta de calificación.")
    notifica = next((_evidencia(f, m) for f in oficio if (m := _NOTIFICA.search(f.texto))), None)
    if not any(de_junta) and nombra_junta is None and notifica is not None:
        return Prueba(ORIGEN, (notifica, calificadora),
                      "Se notifica el dictamen de una entidad que no es una junta: esa calificación en primera "
                      "oportunidad se registra como determinación de origen, aunque también califique la pérdida de "
                      "capacidad laboral.")
    return None


def _evidencia(f: Fragmento, m: re.Match) -> Evidencia:
    return Evidencia(fragmento_id=f.id, documento_nombre=f.documento_nombre, pagina=f.pagina,
                     cita=m.group(0).strip()[:_MAX_CITA])
