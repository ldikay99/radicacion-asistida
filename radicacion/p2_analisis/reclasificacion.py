from __future__ import annotations

import re

from radicacion.campos import validar
from radicacion.campos.esquema import CLASIFICACION, PRELLENADO
from radicacion.dominio.modelos import (
    CambioPrellenado,
    Caso,
    DecisionReclasificacion,
    PertinenciaReclasificacion,
    PropuestaReclasificacion,
    RadicadoRelacionado,
    Solicitud,
    TipoGestion,
)
from radicacion.p2_analisis.capas import PRELLENADO_DISTINTO
from radicacion.p2_analisis.casos import ConflictoVersion, RegistroCasos
from radicacion.puertos import BaseConocimiento
from radicacion.reglas.catalogo import Catalogo
from radicacion.reglas.texto import plegar

# Medido en la réplica: el prellenado de PQRD nunca los trae.
SIEMPRE_FALTAN = ("telefono_remitente", "direccion_remitente", "fecha_dictamen")
HORAS_DUPLICADO = 72
CONFIANZA_NO_ML = 0.85
# Elegido en validación temporal (reclasificaciones de sep.–dic. 2026 fuera de la muestra medida).
PARECIDAS_RECHAZADAS = 2
_NO_ALFANUMERICO = re.compile(r"[^a-z0-9]+")


def proponer(caso: Caso, solicitud: Solicitud, catalogo: Catalogo,
             pertinencia: PertinenciaReclasificacion | None = None,
             radicados_por_correo: list[str] | None = None) -> PropuestaReclasificacion:
    origen = solicitud.reclasificacion
    sugerencia = caso.sugerencia
    tipo = sugerencia.tipo_gestion if sugerencia else None
    prellenado = origen.tipo_solicitud_prellenado if origen else None
    sugerido = _codigo_subtipo(catalogo, sugerencia.subtipo if sugerencia else None)
    # Medido: el radicado final conservó el trámite del prellenado; el de la IA queda como diferencia por elegir.
    tipo_solicitud = prellenado or sugerido
    duplicados = duplicados_de(origen.radicados_ml if origen else [], {sugerido, prellenado} - {None})
    correos = list(origen.correos) if origen else []
    decision = DecisionReclasificacion.RECHAZAR_NO_ML if no_corresponde(pertinencia) else DecisionReclasificacion.APROBAR
    propuesta = PropuestaReclasificacion(
        decision=decision, numero_pqrd=origen.numero_pqrd if origen else "", duplicados=duplicados, correos=correos,
        radicados_por_correo=list(radicados_por_correo or []), tipo_gestion=tipo,
        confianza_tipo=sugerencia.confianza if sugerencia else None, pertinencia=pertinencia,
        tipo_solicitud=tipo_solicitud)
    _comparar(propuesta, caso, solicitud, catalogo)
    if prellenado and sugerido and sugerido != prellenado:
        nombres = _subtipos(catalogo)
        propuesta.diferencias.insert(0, CambioPrellenado(campo="tipo_solicitud", prellenado=nombres.get(prellenado),
                                                         sugerido=nombres.get(sugerido)))
    return propuesta


def avisar_radicado_por_correo(kb: BaseConocimiento, casos: RegistroCasos, correo: Solicitud,
                               numero: str) -> list[str]:
    actualizadas = []
    for reclasificacion_id in correo.reclasificaciones:
        previo = kb.obtener_caso(reclasificacion_id)
        # Sin propuesta todavía, la calcula P2 con el radicado ya a la vista.
        if previo is None or previo.propuesta is None or numero in previo.propuesta.radicados_por_correo:
            continue
        caso = casos.reclamar(reclasificacion_id)
        if caso is None:
            continue
        try:
            p = caso.propuesta
            if p is not None and numero not in p.radicados_por_correo:
                p.radicados_por_correo.append(numero)
                if correo.id not in p.correos:
                    p.correos.append(correo.id)
                casos.guardar(caso)
                actualizadas.append(reclasificacion_id)
        except ConflictoVersion:
            pass
        finally:
            casos.liberar(reclasificacion_id)
    return actualizadas


def no_corresponde(pertinencia: PertinenciaReclasificacion | None) -> bool:
    if pertinencia is None:
        return False
    return (pertinencia.corresponde is False and pertinencia.confianza >= CONFIANZA_NO_ML) \
        or pertinencia.parecidas_rechazadas >= PARECIDAS_RECHAZADAS


def tramites(catalogo: Catalogo) -> dict[int, str]:
    definicion = catalogo.tipo(TipoGestion.MEDICINA_LABORAL)
    return {s.codigo_sgdea: s.nombre for s in definicion.subtipos.values()} if definicion else {}


def duplicados_de(radicados: list[RadicadoRelacionado], tipos: set[int]) -> list[RadicadoRelacionado]:
    return [r for r in radicados if r.mismo_correo and r.horas is not None and r.horas <= HORAS_DUPLICADO
            and (not tipos or r.tipo_solicitud in tipos)]


def _subtipos(catalogo: Catalogo) -> dict[int, str]:
    definicion = catalogo.tipo(TipoGestion.MEDICINA_LABORAL)
    return {s.codigo_sgdea: clave for clave, s in definicion.subtipos.items()} if definicion else {}


def _codigo_subtipo(catalogo: Catalogo, subtipo: str | None) -> int | None:
    definicion = catalogo.tipo(TipoGestion.MEDICINA_LABORAL)
    if not subtipo or definicion is None or subtipo not in definicion.subtipos:
        return None
    return definicion.subtipos[subtipo].codigo_sgdea


def _comparar(propuesta: PropuestaReclasificacion, caso: Caso, solicitud: Solicitud, catalogo: Catalogo) -> None:
    estados = {c.campo: c for c in caso.validacion.campos} if caso.validacion else {}
    for campo, previo in solicitud.campos.items():
        estado = estados.get(campo)
        if estado is None or not estado.valor:
            continue
        if estado.fuente == PRELLENADO:
            if PRELLENADO_DISTINTO in estado.advertencias and len(estado.opciones) > 1:
                propuesta.diferencias.append(CambioPrellenado(campo=campo, prellenado=estado.valor,
                                                              sugerido=estado.opciones[1]))
            continue
        if campo in catalogo.campos:
            previo = validar(catalogo.campos[campo].validador, previo).normalizado or previo
        if _clave(estado.valor) == _clave(previo):
            propuesta.confirmados.append(campo)
        else:
            propuesta.cambios.append(CambioPrellenado(campo=campo, prellenado=previo, sugerido=estado.valor))
    for campo, estado in estados.items():
        if estado.valor and campo not in solicitud.campos and estado.fuente != CLASIFICACION:
            propuesta.completados.append(campo)
    for campo in dict.fromkeys([*catalogo.requeridos(TipoGestion.MEDICINA_LABORAL), *SIEMPRE_FALTAN]):
        estado = estados.get(campo)
        if estado is None or not estado.valor:
            propuesta.faltantes.append(campo)


def _clave(valor: str) -> str:
    return _NO_ALFANUMERICO.sub("", plegar(valor))
