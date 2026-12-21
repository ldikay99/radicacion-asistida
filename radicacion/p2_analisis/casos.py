from __future__ import annotations

import threading
from datetime import datetime, timedelta

from radicacion.dominio.modelos import Caso, EstadoSolicitud, ahora
from radicacion.puertos import BaseConocimiento


class ConflictoVersion(RuntimeError):
    """Otro proceso cambió el caso desde que se leyó: no se escribe."""


def transicion(caso: Caso, estado: EstadoSolicitud) -> None:
    if caso.estado != estado or caso.estado_desde is None:
        caso.estado_desde = ahora()
    caso.estado = estado


class RegistroCasos:
    def __init__(self, kb: BaseConocimiento, proceso: str, duracion_reclamo: timedelta) -> None:
        self._kb = kb
        self.proceso = proceso
        self._duracion = duracion_reclamo
        self._tomados: set[str] = set()
        self._candado = threading.Lock()

    def reclamar(self, solicitud_id: str, momento: datetime | None = None) -> Caso | None:
        """Caso reclamado por esta corrida (lo crea en análisis si no existe), o None si otra lo tiene."""
        momento = momento or ahora()
        caso = self._kb.obtener_caso(solicitud_id) or Caso(solicitud_id=solicitud_id,
                                                           estado=EstadoSolicitud.EN_ANALISIS)
        if caso.reclamado_por not in (None, self.proceso) and caso.reclamado_hasta and caso.reclamado_hasta > momento:
            return None
        caso.reclamado_por = self.proceso
        caso.reclamado_hasta = momento + self._duracion
        try:
            self.guardar(caso)
        except ConflictoVersion:
            return None
        with self._candado:
            self._tomados.add(solicitud_id)
        return caso

    def soltar_todos(self) -> list[str]:
        with self._candado:
            tomados = sorted(self._tomados)
        soltados = []
        for solicitud_id in tomados:
            try:
                caso = self.liberar(solicitud_id)
            except Exception:  # noqa: BLE001 - el reclamo vence solo
                continue
            if caso is None or caso.reclamado_por != self.proceso:
                soltados.append(solicitud_id)
        return soltados

    def guardar(self, caso: Caso) -> None:
        """Escribe el caso si nadie lo cambió desde que se leyó; si no, `ConflictoVersion`."""
        esperada = caso.version
        caso.version = esperada + 1
        if not self._kb.actualizar_caso(caso, esperada):
            caso.version = esperada
            raise ConflictoVersion(caso.solicitud_id)

    def liberar(self, solicitud_id: str, lectura_evaluada: int | None = None) -> Caso | None:
        with self._candado:
            self._tomados.discard(solicitud_id)
        caso = self._kb.obtener_caso(solicitud_id)
        if caso is None or caso.reclamado_por != self.proceso:
            return caso
        caso.reclamado_por = None
        caso.reclamado_hasta = None
        if lectura_evaluada is not None:
            caso.lectura_evaluada = max(caso.lectura_evaluada, lectura_evaluada)
        try:
            self.guardar(caso)
        except ConflictoVersion:
            return self._kb.obtener_caso(solicitud_id)
        return caso
