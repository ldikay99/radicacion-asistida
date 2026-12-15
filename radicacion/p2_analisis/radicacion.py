"""Radicación oficial (SGDEA), idempotente: un caso con radicado no se vuelve a radicar."""
from __future__ import annotations

import logging

from radicacion.dominio.modelos import (
    DESENLACES_RADICADOR,
    DESENLACES_RADICADOS,
    Caso,
    Desenlace,
    EstadoSolicitud,
    ResultadoRadicacion,
    Solicitud,
)
from radicacion.puertos import SistemaRadicacion
from radicacion.transversal.resiliencia import CircuitoAbierto

log = logging.getLogger(__name__)

MOTIVO_EN_CURSO = "radicacion_en_curso"


def ya_radicado(caso: Caso | None) -> bool:
    return bool(caso and caso.radicacion and caso.radicacion.exitoso and caso.radicacion.numero_radicado)


def en_manos_del_radicador(caso: Caso | None) -> bool:
    """La radicación quedó en el formulario de SGDEA: no se reintenta por API."""
    return bool(caso and caso.radicacion and caso.radicacion.desenlace in DESENLACES_RADICADOR)


def por_verificar(caso: Caso | None) -> bool:
    return bool(caso and caso.radicacion and caso.radicacion.desenlace == Desenlace.POR_VERIFICAR)


def envio_pendiente(caso: Caso) -> bool:
    """La siguiente radicación enviaría el formulario a SGDEA (no verifica ni completa adjuntos)."""
    return trabajo_pendiente(caso) and not ya_radicado(caso) and not por_verificar(caso)


def en_curso() -> ResultadoRadicacion:
    """Marca que se guarda antes del envío: si el desenlace no alcanza a guardarse."""
    return ResultadoRadicacion(exitoso=False, error=Desenlace.POR_VERIFICAR.value, desenlace=Desenlace.POR_VERIFICAR,
                               motivo=MOTIVO_EN_CURSO)


def trabajo_pendiente(caso: Caso) -> bool:
    """Hay algo que hacer en SGDEA: radicar, verificar o completar adjuntos."""
    if en_manos_del_radicador(caso):
        return False
    if ya_radicado(caso):
        return bool(caso.radicacion.adjuntos_pendientes)
    return True


def estado_por_desenlace(resultado: ResultadoRadicacion) -> EstadoSolicitud:
    if resultado.desenlace in DESENLACES_RADICADOS and resultado.exitoso and resultado.numero_radicado:
        return EstadoSolicitud.RADICADA
    if resultado.desenlace in DESENLACES_RADICADOR:
        return EstadoSolicitud.ENVIADA_FORMULARIO
    return EstadoSolicitud.APLAZADA


def radicar(caso: Caso, solicitud: Solicitud, sgdea: SistemaRadicacion) -> Caso:
    """Radica un caso asignado, verifica una radicación por verificar o continúa los adjuntos de uno radicado."""
    if not trabajo_pendiente(caso):
        log.info("radicacion omitida solicitud=%s desenlace=%s", caso.solicitud_id,
                 caso.radicacion.desenlace.value if caso.radicacion and caso.radicacion.desenlace else None)
        return caso
    if caso.asignacion is None and not ya_radicado(caso):
        raise ValueError("no se puede radicar un caso sin asignación")
    try:
        resultado = sgdea.radicar(caso, solicitud)
    except Exception as error:
        log.warning("fallo SGDEA solicitud=%s error=%s", caso.solicitud_id, type(error).__name__)
        if ya_radicado(caso) or por_verificar(caso):
            return caso
        desenlace = Desenlace.APLAZADO if isinstance(error, CircuitoAbierto) else Desenlace.POR_VERIFICAR
        resultado = ResultadoRadicacion(exitoso=False, error=type(error).__name__, desenlace=desenlace,
                                        motivo=_motivo_excepcion(error))
    nuevo = caso.model_copy(deep=True)
    nuevo.radicacion = resultado
    nuevo.estado = estado_por_desenlace(resultado)
    if ya_radicado(nuevo) and resultado.anexos_incluidos is None:
        previos = caso.radicacion.anexos_incluidos if caso.radicacion else None
        resultado.anexos_incluidos = list(previos) if previos is not None else [a.id for a in solicitud.anexos]
    return nuevo


def _motivo_excepcion(error: Exception) -> str:
    return "circuito_abierto" if isinstance(error, CircuitoAbierto) else "falla_inesperada"
