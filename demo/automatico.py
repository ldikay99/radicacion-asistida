"""Proceso automático: con el interruptor encendido, lee y analiza lo pendiente del buzón y lo que va llegando. Nunca radica ni mueve."""
from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from demo.llaves import AUTOMATICO
from radicacion.adaptadores.buzon_lectura import BuzonNoDisponible
from radicacion.servicio.trabajos import Prioridad
from radicacion.transversal.cupos import lanzar

if TYPE_CHECKING:
    from demo.motor import Corrida, Motor

log = logging.getLogger(__name__)

REVISAR_S = 10.0
PAUSA_SIN_IA_S = 60.0
PAUSA_MAXIMA_S = 600.0
INTENTOS = 3
_VIGILAR_S = 0.3
_MARGEN = timedelta(hours=1)
_SIEMPRE = datetime(2000, 1, 1, tzinfo=UTC)


class Automatico:
    """Varios a la vez, el más antiguo primero. Apagar el interruptor impide que los que se leen lleguen a la IA."""

    def __init__(self, motor: Motor, *, revisar_s: float = REVISAR_S, pausa_s: float = PAUSA_SIN_IA_S) -> None:
        self._motor, self._revisar_s, self._pausa_s = motor, revisar_s, pausa_s
        self._candado = threading.Lock()
        self._despertar = threading.Event()
        self._hilo: threading.Thread | None = None
        self._consultar_desde = _SIEMPRE
        self._fallas: dict[str, tuple[str | None, int]] = {}
        self._sin_ia_seguidas = 0
        self._sin_ia_hasta = 0.0
        self._hechas: set[str] = set()
        self._en_espera = 0
        self._actuales: dict[str, Corrida] = {}
        self._tomando: dict[str, bool] = {}
        self._error: str | None = None

    def encender(self) -> None:
        """Toma lo que está sin procesar en la bandeja de entrada del buzón y lo que siga llegando."""
        with self._candado:
            if self._motor.llaves.activa(AUTOMATICO):
                return
            self._motor.llaves.poner(AUTOMATICO, True)
            self._consultar_desde = _SIEMPRE
            self._fallas, self._hechas, self._en_espera, self._error = {}, set(), 0, None
            self._sin_ia_seguidas, self._sin_ia_hasta = 0, 0.0
            if self._hilo is None:
                self._hilo = threading.Thread(target=self._ciclo, name="automatico", daemon=True)
                self._hilo.start()
        self._despertar.set()

    def apagar(self) -> None:
        self._motor.llaves.poner(AUTOMATICO, False)
        for corrida_id in list(self._actuales):
            self._motor.soltar_automatica(corrida_id)
        self._despertar.set()

    def estado(self) -> dict[str, Any]:
        activo = self._motor.llaves.activa(AUTOMATICO)
        return {"activo": activo, "hechos": len(self._hechas), "en_espera": self._en_espera, "en_proceso": self._en_proceso(),
                "sin_terminar": sum(n >= INTENTOS for _, n in self._fallas.values()), "error": self._error}

    def _en_proceso(self) -> int:
        return len(self._actuales) + len(self._tomando)

    def _ciclo(self) -> None:
        while True:
            self._despertar.clear()
            pausa = self._revisar_s
            self._recoger()
            if self._motor.llaves.activa(AUTOMATICO):
                try:
                    pausa = self._una_vuelta()
                    self._error = None
                except BuzonNoDisponible as error:
                    self._error = str(error)
                except Exception as error:
                    log.error("proceso automático sin avanzar error=%s", type(error).__name__)
                    self._error = "No se pudo revisar el buzón. Se intenta de nuevo en unos segundos."
            self._esperar(pausa)

    def _una_vuelta(self) -> float:
        ahora, pendientes = datetime.now(UTC), self._pendientes()
        self._en_espera = len(pendientes)
        if not pendientes and not self._en_proceso():
            self._consultar_desde = max(self._consultar_desde, ahora - _MARGEN)
        if time.monotonic() < self._sin_ia_hasta:
            return min(self._sin_ia_hasta - time.monotonic(), self._revisar_s)
        for caso in pendientes:
            if self._en_proceso() >= self._motor.cupos.maximo or not self._motor.llaves.activa(AUTOMATICO):
                break
            self._en_espera -= 1
            self._tomando[caso] = True
            lanzar("automatico-traer", self._empezar, caso)
        return self._revisar_s

    def _empezar(self, caso: str) -> None:
        """En su propio hilo: varios correos se descargan a la vez."""
        fallida, veces = self._fallas.get(self._motor.original(caso), (None, 0))
        try:
            corrida = self._motor.procesar(caso, despues_de=fallida, prioridad=Prioridad.FONDO)
            self._actuales[corrida.id] = corrida
        except Exception as error:
            log.warning("correo automático sin traer caso=%s error=%s", caso, type(error).__name__)
            self._fallas[caso] = (fallida, veces + 1)
            return
        finally:
            self._tomando.pop(caso, None)
            self._despertar.set()
        if not self._motor.llaves.activa(AUTOMATICO):
            self._motor.soltar_automatica(corrida.id)

    def _terminadas(self) -> list[Corrida]:
        registro = self._motor.gestor.registro
        return [c for c in list(self._actuales.values())
                if (t := registro.trabajo(c.trabajo_id)) is None or not t.activo]

    def _recoger(self) -> None:
        for corrida in self._terminadas():
            pausa = self._anotar(corrida)
            del self._actuales[corrida.id]
            if pausa:
                self._sin_ia_hasta = time.monotonic() + pausa

    def _esperar(self, pausa: float) -> None:
        """Hasta la próxima revisión, hasta que alguno termine o hasta que se cambie el interruptor."""
        limite = time.monotonic() + pausa
        while (falta := limite - time.monotonic()) > 0:
            if self._despertar.wait(min(falta, _VIGILAR_S) if self._en_proceso() else falta) or self._terminadas():
                return

    def _pendientes(self) -> list[str]:
        motor = self._motor
        casos = [c for c in motor.buzon.llegados(self._consultar_desde) if self._falta(c)]
        return sorted(casos, key=lambda c: self._fallas.get(motor.original(c), (None, 0))[1])

    def _falta(self, caso: str) -> bool:
        if caso in self._tomando:
            return False
        caso = self._motor.original(caso)
        if any(c.caso_id == caso for c in list(self._actuales.values())):
            return False
        vigente = self._motor.vigente(caso)
        corrida_id, veces = self._fallas.get(caso, (None, 0))
        if self._motor.radicaciones.de(caso) is not None:
            return False
        return veces < INTENTOS and vigente in (None, corrida_id)

    def _anotar(self, corrida: Corrida) -> float:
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
