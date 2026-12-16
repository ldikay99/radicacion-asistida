"""Lectores de páginas del equipo: un solo grupo para todos los anexos de todas las solicitudes."""
from __future__ import annotations

import threading
from collections import OrderedDict, deque
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any


@dataclass
class _Tarea:
    futuro: Future
    funcion: Callable[..., Any]
    argumentos: tuple


class Lectores:
    """Las solicitudes se turnan página a página. Lo de fondo usa hasta la mitad de los lectores y cede el turno."""

    def __init__(self, cantidad: int) -> None:
        self.cantidad = max(cantidad, 1)
        self.maximo_de_fondo = max(self.cantidad // 2, 1)
        self._colas: dict[bool, OrderedDict[str, deque[_Tarea]]] = {False: OrderedDict(), True: OrderedDict()}
        self._de_fondo = 0
        self._hilos: list[threading.Thread] = []
        self._novedad = threading.Condition()

    def enviar(self, solicitud: str, funcion: Callable[..., Any], *argumentos: Any, de_fondo: bool = False) -> Future:
        futuro: Future = Future()
        with self._novedad:
            self._colas[de_fondo].setdefault(solicitud, deque()).append(_Tarea(futuro, funcion, argumentos))
            if len(self._hilos) < self.cantidad:
                hilo = threading.Thread(target=self._leer, daemon=True, name=f"lector-{len(self._hilos)}")
                self._hilos.append(hilo)
                hilo.start()
            self._novedad.notify()
        return futuro

    def _siguiente(self) -> tuple[_Tarea, bool] | None:
        for de_fondo in (False, True):
            cola = self._colas[de_fondo]
            if not cola or (de_fondo and self._de_fondo >= self.maximo_de_fondo):
                continue
            solicitud, tareas = cola.popitem(last=False)
            tarea = tareas.popleft()
            if tareas:
                cola[solicitud] = tareas
            return tarea, de_fondo
        return None

    def _leer(self) -> None:
        while True:
            with self._novedad:
                while (tomada := self._siguiente()) is None:
                    self._novedad.wait()
                tarea, de_fondo = tomada
                self._de_fondo += de_fondo
            try:
                _ejecutar(tarea)
            finally:
                del tarea, tomada
                if de_fondo:
                    with self._novedad:
                        self._de_fondo -= 1
                        self._novedad.notify()


def _ejecutar(tarea: _Tarea) -> None:
    if not tarea.futuro.set_running_or_notify_cancel():
        return
    try:
        resultado = tarea.funcion(*tarea.argumentos)
    except BaseException as error:  # noqa: BLE001 - también la cancelación viaja a quien espera la página
        tarea.futuro.set_exception(error)
    else:
        tarea.futuro.set_result(resultado)


_compartidos: dict[int, Lectores] = {}
_candado = threading.Lock()


def compartidos(cantidad: int) -> Lectores:
    with _candado:
        return _compartidos.setdefault(max(cantidad, 1), Lectores(cantidad))
