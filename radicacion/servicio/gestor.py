"""Atiende los trabajos del registro: turnos por prioridad, latido, cancelación y avance en vivo."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from typing import Any

from radicacion.servicio.trabajos import Estado, Evento, Prioridad, RegistroTrabajos, Toma, Trabajo
from radicacion.transversal import avance

log = logging.getLogger(__name__)

PAUSA_LOTE_S = 0.15
Atender = Callable[[Trabajo], None]


class _Avance:
    """Recibe el avance de una toma y lo escribe en lotes; interrumpe a quien ya no la tiene."""

    def __init__(self, registro: RegistroTrabajos, toma: Toma, avisar: Callable[[], None]) -> None:
        self._registro, self._toma, self._avisar = registro, toma, avisar
        self._candado = threading.Lock()
        self._escritura = threading.Lock()
        self._pendientes: list[tuple[str, float, dict[str, Any]]] = []
        self.perdida = threading.Event()

    def __call__(self, tipo: str, datos: dict[str, Any]) -> None:
        if self.perdida.is_set():
            raise avance.Interrumpido(self._toma.trabajo.id)
        if tipo == avance.EN_ESPERA:
            return
        with self._candado:
            self._pendientes.append((tipo, time.time(), datos))

    def escribir(self) -> None:
        with self._escritura:
            with self._candado:
                lote, self._pendientes = self._pendientes, []
            if lote and not self.perdida.is_set():
                if self._registro.anotar(self._toma, lote):
                    self._avisar()
                else:
                    self.perdida.set()


class Gestor:
    """`atender(trabajo)` hace el trabajo y `publicar(trabajo)` deja visible su resultado, solo si la toma sigue vigente."""

    def __init__(self, registro: RegistroTrabajos, atender: Atender, *, personas: int = 3, fondo: int = 1,
                 publicar: Atender | None = None, latido_s: float = 10.0, revisar_s: float = 2.0,
                 antes_de_fondo: Callable[[], None] | None = None,
                 pausa_lote_s: float = PAUSA_LOTE_S) -> None:
        self.registro = registro
        self._atender = atender
        self._publicar = publicar
        self._latido_s = latido_s
        self._revisar_s = revisar_s
        self._antes_de_fondo = antes_de_fondo
        self._pausa_lote_s = pausa_lote_s
        self._novedad = threading.Condition()
        self._vuelta = 0
        self._detenido = threading.Event()
        self._en_curso: dict[str, _Avance] = {}
        self._hilos = [threading.Thread(target=self._ciclo, args=(prioridad,), daemon=True,
                                        name=f"trabajos-{prioridad.name.lower()}-{k}")
                       for prioridad, cantidad in ((Prioridad.PERSONA, personas), (Prioridad.FONDO, fondo))
                       for k in range(cantidad)]
        for hilo in self._hilos:
            hilo.start()

    def solicitar(self, clave: str, huella: str, prioridad: Prioridad = Prioridad.PERSONA, *,
                  despues_de: str | None = None) -> tuple[Trabajo, bool]:
        trabajo, nuevo = self.registro.solicitar(clave, huella, prioridad, despues_de)
        self._avisar()
        return trabajo, nuevo

    def cancelar(self, trabajo_id: str) -> bool:
        cancelado = self.registro.cancelar(trabajo_id)
        en_curso = self._en_curso.get(trabajo_id)
        if cancelado and en_curso is not None:
            en_curso.perdida.set()
        self._avisar()
        return cancelado

    def esperar(self, trabajo_id: str, limite_s: float | None = None) -> Trabajo | None:
        limite = None if limite_s is None else time.monotonic() + limite_s
        while True:
            vuelta = self._vuelta
            trabajo = self.registro.trabajo(trabajo_id)
            if trabajo is None or not trabajo.activo or (limite is not None and time.monotonic() >= limite):
                return trabajo
            self._aguardar(vuelta)

    def seguir(self, trabajo_id: str, desde: int = 0) -> Iterator[list[Evento] | Trabajo]:
        """Avance en vivo: lotes de eventos según ocurren; sin novedad, el estado del trabajo. Termina con él."""
        while not self._detenido.is_set():
            vuelta = self._vuelta
            trabajo = self.registro.trabajo(trabajo_id)
            if trabajo is None:
                return
            while eventos := self.registro.eventos(trabajo_id, desde):
                desde = eventos[-1].n
                yield eventos
            yield trabajo
            if not trabajo.activo:
                return
            self._aguardar(vuelta)

    def interrumpir(self) -> None:
        """No toma más trabajos ni publica los que están en curso. No espera: sirve dentro de una señal."""
        self._detenido.set()
        for en_curso in list(self._en_curso.values()):
            en_curso.perdida.set()

    def detener(self, espera_s: float = 5.0) -> None:
        """Lo que estaba en curso vuelve al turno: lo retoma el siguiente arranque u otro servidor."""
        self.interrumpir()
        self._avisar()
        limite = time.monotonic() + espera_s
        for hilo in self._hilos:
            hilo.join(max(0.0, limite - time.monotonic()))

    def _avisar(self) -> None:
        with self._novedad:
            self._vuelta += 1
            self._novedad.notify_all()

    def _aguardar(self, vuelta: int) -> None:
        with self._novedad:
            self._novedad.wait_for(lambda: self._vuelta != vuelta or self._detenido.is_set(), timeout=self._revisar_s)

    def _ciclo(self, prioridad: Prioridad) -> None:
        while not self._detenido.is_set():
            vuelta = self._vuelta
            try:
                if prioridad == Prioridad.FONDO and self._antes_de_fondo is not None:
                    self._antes_de_fondo()
                toma = self.registro.tomar(prioridad)
            except Exception as error:
                log.error("no se pudo tomar un trabajo error=%s", type(error).__name__)
                self._detenido.wait(self._revisar_s)
                continue
            if toma is None:
                self._aguardar(vuelta)
                continue
            self._procesar(toma)

    def _procesar(self, toma: Toma) -> None:
        trabajo = toma.trabajo
        recibe = _Avance(self.registro, toma, self._avisar)
        self._en_curso[trabajo.id] = recibe
        if self._detenido.is_set():
            recibe.perdida.set()
        fin = threading.Event()
        pulso = threading.Thread(target=self._pulso, args=(toma, recibe, fin), daemon=True, name=f"pulso-{trabajo.id}")
        pulso.start()
        estado, error = Estado.TERMINADO, None
        try:
            with avance.recibir(recibe):
                avance.emitir("inicio", intento=trabajo.intentos)
                self._atender(trabajo)
        except avance.Interrumpido:
            estado = Estado.CANCELADO
        except Exception as falla:
            log.error("trabajo fallido id=%s error=%s", trabajo.id, type(falla).__name__, exc_info=True)
            estado, error = Estado.FALLIDO, getattr(falla, "motivo", None) or type(falla).__name__
        finally:
            fin.set()
            pulso.join()
        try:
            recibe.escribir()
            if self._detenido.is_set():  # al apagar pueden caer procesos auxiliares: el resultado puede estar incompleto
                self.registro.soltar(toma)
            else:
                if estado == Estado.TERMINADO and self._publicar is not None and self.registro.latir(toma):
                    self._publicar(trabajo)
                self.registro.terminar(toma, estado, error)
        except Exception as falla:
            log.error("trabajo sin cerrar id=%s error=%s", trabajo.id, type(falla).__name__)
            with suppress(Exception):
                self.registro.terminar(toma, Estado.FALLIDO, type(falla).__name__)
        finally:
            self._en_curso.pop(trabajo.id, None)
            self._avisar()

    def _pulso(self, toma: Toma, recibe: _Avance, fin: threading.Event) -> None:
        latido = time.monotonic()
        while not fin.wait(self._pausa_lote_s):
            try:
                recibe.escribir()
                if time.monotonic() - latido >= self._latido_s:
                    latido = time.monotonic()
                    if not self.registro.latir(toma):
                        recibe.perdida.set()
            except Exception as error:
                log.warning("avance sin escribir id=%s error=%s", toma.trabajo.id, type(error).__name__)
