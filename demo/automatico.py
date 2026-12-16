"""Proceso automático: con el interruptor encendido, lee y analiza cada correo que llega. Nunca radica ni mueve."""
from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from demo.llaves import AUTOMATICO
from radicacion.adaptadores.buzon_lectura import BuzonNoDisponible
from radicacion.servicio.trabajos import Prioridad

if TYPE_CHECKING:
    from demo.motor import Corrida, Motor

log = logging.getLogger(__name__)

REVISAR_S = 10.0
PAUSA_SIN_IA_S = 60.0
PAUSA_MAXIMA_S = 600.0
INTENTOS = 3
_MARGEN = timedelta(hours=1)
_COLOMBIA = timezone(timedelta(hours=-5))


def inicio_del_dia(ahora: datetime) -> datetime:
    return ahora.astimezone(_COLOMBIA).replace(hour=0, minute=0, second=0, microsecond=0)


class Automatico:
    """De a un correo, el más antiguo primero. Apagar el interruptor impide que el siguiente llegue a la IA."""

    def __init__(self, motor: Motor, *, revisar_s: float = REVISAR_S, pausa_s: float = PAUSA_SIN_IA_S) -> None:
        self._motor, self._revisar_s, self._pausa_s = motor, revisar_s, pausa_s
        self._candado = threading.Lock()
        self._despertar = threading.Event()
        self._hilo: threading.Thread | None = None
        self._desde: datetime | None = None
        self._consultar_desde = datetime.now(UTC)
        self._fallas: dict[str, tuple[str | None, int]] = {}
        self._sin_ia_seguidas = 0
        self._hechas: set[str] = set()
        self._en_espera = 0
        self._actual: str | None = None
        self._error: str | None = None

    def encender(self, *, desde_hoy: bool = False) -> None:
        """Toma lo que llegue desde este momento o, con `desde_hoy`, también lo de hoy que no se ha procesado."""
        ahora = datetime.now(UTC)
        with self._candado:
            if self._motor.llaves.activa(AUTOMATICO):
                return
            self._motor.llaves.poner(AUTOMATICO, True)
            self._desde = self._consultar_desde = inicio_del_dia(ahora) if desde_hoy else ahora
            self._fallas, self._hechas, self._en_espera, self._error = {}, set(), 0, None
            self._sin_ia_seguidas = 0
            if self._hilo is None:
                self._hilo = threading.Thread(target=self._ciclo, name="automatico", daemon=True)
                self._hilo.start()
        self._despertar.set()

    def apagar(self) -> None:
        self._motor.llaves.poner(AUTOMATICO, False)
        if actual := self._actual:
            self._motor.soltar_automatica(actual)
        self._despertar.set()

    def estado(self) -> dict[str, Any]:
        activo = self._motor.llaves.activa(AUTOMATICO)
        actual = self._motor.corridas.get(self._actual or "")
        return {"activo": activo, "desde": self._desde.isoformat(timespec="seconds") if activo and self._desde else None,
                "hechos": len(self._hechas), "en_espera": self._en_espera, "caso": actual.caso_id if actual else None,
                "sin_terminar": sum(n >= INTENTOS for _, n in self._fallas.values()), "error": self._error}

    def _ciclo(self) -> None:
        while True:
            self._despertar.clear()
            pausa = self._revisar_s
            if self._motor.llaves.activa(AUTOMATICO):
                try:
                    pausa = self._una_vuelta()
                    self._error = None
                except BuzonNoDisponible as error:
                    self._error = str(error)
                except Exception as error:
                    log.error("proceso automático sin avanzar error=%s", type(error).__name__)
                    self._error = "No se pudo revisar el buzón. Se intenta de nuevo en unos segundos."
            self._despertar.wait(pausa)

    def _una_vuelta(self) -> float:
        """Atiende un correo. Devuelve cuánto esperar antes del siguiente."""
        ahora, pendientes = datetime.now(UTC), self._pendientes()
        self._en_espera = len(pendientes)
        if not pendientes:
            self._consultar_desde = max(self._consultar_desde, ahora - _MARGEN)
        if not pendientes or not self._motor.llaves.activa(AUTOMATICO):
            return self._revisar_s
        self._en_espera -= 1
        caso = pendientes[0]
        fallida, veces = self._fallas.get(self._motor.original(caso), (None, 0))
        try:
            corrida = self._motor.procesar(caso, despues_de=fallida, prioridad=Prioridad.FONDO)
        except Exception as error:
            log.warning("correo automático sin traer caso=%s error=%s", caso, type(error).__name__)
            self._fallas[caso] = (fallida, veces + 1)
            return self._revisar_s
        self._actual = corrida.id
        try:
            if not self._motor.llaves.activa(AUTOMATICO):
                self._motor.soltar_automatica(corrida.id)
            self._motor.gestor.esperar(corrida.trabajo_id)
        finally:
            self._actual = None
        return self._anotar(caso, corrida)

    def _pendientes(self) -> list[str]:
        motor = self._motor
        casos = [c for c in motor.buzon.llegados(self._consultar_desde) if self._falta(c)]
        return sorted(casos, key=lambda c: self._fallas.get(motor.original(c), (None, 0))[1])

    def _falta(self, caso: str) -> bool:
        caso = self._motor.original(caso)
        vigente = self._motor.vigente(caso)
        corrida_id, veces = self._fallas.get(caso, (None, 0))
        if self._motor.radicaciones.de(caso) is not None:
            return False
        return veces < INTENTOS and vigente in (None, corrida_id)

    def _anotar(self, caso: str, corrida: Corrida) -> float:
        if corrida.detenida:
            return 0.0
        caso = corrida.caso_id
        sin_ia = corrida.estado == "terminada" and self._motor.sin_ia(corrida)
        if corrida.estado == "terminada" and not sin_ia:
            self._fallas.pop(caso, None)
            self._hechas.add(corrida.id)
            self._sin_ia_seguidas = 0
            return 0.0
        self._fallas[caso] = (corrida.id, self._fallas.get(caso, (None, 0))[1] + 1)
        if not sin_ia:
            return 0.0
        self._sin_ia_seguidas += 1
        return min(self._pausa_s * self._sin_ia_seguidas, PAUSA_MAXIMA_S)
