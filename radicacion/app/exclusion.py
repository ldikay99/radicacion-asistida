"""Exclusión de corridas por job con el candado de la base de conocimiento."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from radicacion.puertos import CandadoCorridas
from radicacion.transversal.observabilidad import CANDADO_PERDIDO, CORRIDA_OMITIDA, en_fase
from radicacion.transversal.resiliencia import Presupuesto

log = logging.getLogger(__name__)

_ESPERA_AL_DETENER_S = 30.0
_activos: dict[tuple[str, str], list[PresupuestoExclusivo]] = {}
_registro = threading.Lock()


class PresupuestoExclusivo(Presupuesto):
    def __init__(self, base: Presupuesto, candado: CandadoCorridas, job: str, corrida_id: str, ttl_s: float,
                 reloj: Callable[[], float] = time.monotonic, *, margen_s: float | None = None,
                 iniciar: bool = True) -> None:
        self._base, self._candado, self._job, self._corrida_id, self._ttl_s = base, candado, job, corrida_id, ttl_s
        self._reloj_candado = reloj
        self._limite_sin_renovar = ttl_s - (ttl_s / 6 if margen_s is None else margen_s)
        self._intervalo = ttl_s / 3
        self._renovado = reloj()
        self._mutex = threading.Lock()
        self._detenido = threading.Event()
        self._hilo: threading.Thread | None = None
        self.perdido = False
        if iniciar:
            self._iniciar()

    @property
    def activo(self) -> bool:
        return self._hilo is not None and self._hilo.is_alive()

    def restante(self) -> float:
        with self._mutex:
            self._vigilar()
        return 0.0 if self.perdido else self._base.restante()

    @property
    def vigente(self) -> bool:
        return not self.perdido and self._base.vigente

    def renovar(self) -> bool:
        """Un intento de renovación. Una falla se tolera hasta el límite sin renovar; False si no quedó renovado."""
        if self.perdido:
            return False
        try:
            vigente = self._candado.renovar_candado(self._job, self._corrida_id, self._ttl_s)
        except Exception as error:
            log.warning("no se pudo renovar el candado de la corrida error=%s", type(error).__name__)
            with self._mutex:
                self._vigilar()
            return False
        with self._mutex:
            if vigente and not self.perdido:
                self._renovado = self._reloj_candado()
                return True
            if not vigente:
                self._perder("la corrida perdió el candado y deja de tomar trabajo")
            return False

    def detener(self) -> None:
        self._detenido.set()
        hilo = self._hilo
        if hilo is not None and hilo is not threading.current_thread():
            hilo.join(timeout=_ESPERA_AL_DETENER_S)
        with _registro:
            lista = _activos.get((self._job, self._corrida_id), [])
            if self in lista:
                lista.remove(self)

    def _iniciar(self) -> None:
        with _registro:
            _activos.setdefault((self._job, self._corrida_id), []).append(self)
        self._hilo = threading.Thread(target=self._ciclo, name=f"candado-{self._job}", daemon=True)
        self._hilo.start()

    def _ciclo(self) -> None:
        espera = self._intervalo
        with en_fase("candado"):
            while not self._detenido.wait(espera):
                renovado = self.renovar()
                if self.perdido:
                    return
                espera = self._intervalo if renovado else self._intervalo / 3

    def _vigilar(self) -> None:
        if not self.perdido and self._reloj_candado() - self._renovado >= self._limite_sin_renovar:
            self._perder("la corrida no renovó el candado a tiempo y deja de tomar trabajo")

    def _perder(self, mensaje: str) -> None:
        self.perdido = True
        log.warning(mensaje, extra={"alerta": CANDADO_PERDIDO[self._job]})


def _detener_temporizadores(job: str, corrida_id: str) -> None:
    with _registro:
        presupuestos = list(_activos.pop((job, corrida_id), []))
    for presupuesto in presupuestos:
        presupuesto.detener()


@contextmanager
def corrida_exclusiva(candado: CandadoCorridas, job: str, corrida_id: str, ttl_s: float) -> Iterator[bool]:
    """Toma el candado del job; entrega False sin trabajar si otra ejecución lo tiene."""
    with en_fase("candado"):
        propia = candado.adquirir_candado(job, corrida_id, ttl_s)
    if not propia:
        log.info("otra ejecución del job tiene el candado; la corrida termina sin trabajar",
                 extra={"evento": CORRIDA_OMITIDA[job]})
        yield False
        return
    try:
        yield True
    finally:
        _detener_temporizadores(job, corrida_id)
        try:
            with en_fase("candado"):
                candado.liberar_candado(job, corrida_id)
        except Exception as error:
            log.warning("no se pudo liberar el candado; vencerá solo error=%s", type(error).__name__)
