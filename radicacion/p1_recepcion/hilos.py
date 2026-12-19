from __future__ import annotations

from collections.abc import Iterable

from radicacion.dominio.modelos import EstadoSolicitud, Solicitud
from radicacion.puertos import BaseConocimiento


def cerrada_sin_radicar(kb: BaseConocimiento, solicitud_id: str) -> bool:
    caso = kb.obtener_caso(solicitud_id)
    return caso is not None and caso.estado == EstadoSolicitud.CERRADA_SIN_RADICAR


def del_hilo(kb: BaseConocimiento, candidatas: Iterable[str]) -> tuple[Solicitud | None, str | None]:
    cerrada = None
    for solicitud_id in candidatas:
        solicitud = kb.obtener_solicitud(solicitud_id)
        if solicitud is None:
            continue
        raiz = solicitud.duplicado_de or solicitud.id
        if cerrada_sin_radicar(kb, raiz):
            cerrada = raiz
            continue
        return solicitud, None
    return None, cerrada


def enlazar(kb: BaseConocimiento, solicitud_id: str, cerrada: str) -> None:
    solicitud = kb.obtener_solicitud(solicitud_id)
    if solicitud is not None and solicitud.hilo_cerrado != cerrada:
        solicitud.hilo_cerrado = cerrada
        kb.guardar_solicitud(solicitud)
