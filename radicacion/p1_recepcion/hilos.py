from __future__ import annotations

from collections.abc import Iterable

from radicacion.campos.contacto import es_dominio_propio
from radicacion.campos.reenvios import remitente_confiable, remitente_original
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


def puede_complementar(destino: Solicitud, entrante: Solicitud) -> bool:
    remitente = (entrante.remitente or "").strip().lower()
    if not remitente or not remitente_confiable(remitente, entrante.autenticacion_remitente):
        return False
    if es_dominio_propio(remitente):
        return True
    original = remitente_original(destino.cuerpo, destino.remitente)
    return remitente in {(c or "").strip().lower() for c in (destino.remitente, original.correo if original else None)}


def del_remitente(kb: BaseConocimiento, candidatas: Iterable[str],
                  entrante: Solicitud) -> tuple[Solicitud | None, str | None, str | None]:
    cerrada = ajeno = None
    for solicitud_id in candidatas:
        solicitud = kb.obtener_solicitud(solicitud_id)
        if solicitud is None:
            continue
        raiz = solicitud.duplicado_de or solicitud.id
        if cerrada_sin_radicar(kb, raiz):
            cerrada = raiz
            continue
        if puede_complementar(solicitud, entrante):
            return solicitud, None, None
        ajeno = ajeno or solicitud.hilo_ajeno or raiz
    return None, (None if ajeno else cerrada), ajeno


def enlazar_ajeno(kb: BaseConocimiento, solicitud_id: str, ajeno: str) -> None:
    solicitud = kb.obtener_solicitud(solicitud_id)
    if solicitud is not None and solicitud.hilo_ajeno != ajeno:
        solicitud.hilo_ajeno = ajeno
        kb.guardar_solicitud(solicitud)


def enlazar(kb: BaseConocimiento, solicitud_id: str, cerrada: str) -> None:
    solicitud = kb.obtener_solicitud(solicitud_id)
    if solicitud is not None and solicitud.hilo_cerrado != cerrada:
        solicitud.hilo_cerrado = cerrada
        kb.guardar_solicitud(solicitud)
