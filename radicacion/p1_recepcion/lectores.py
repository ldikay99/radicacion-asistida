from __future__ import annotations

import logging
import math
import os
import threading
from collections import OrderedDict, deque
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)
MEMORIA_BASE_MB = 1024
MEMORIA_POR_LECTOR_MB = 512
SOLICITUDES_POR_LECTOR = 2
_CUOTA_CPU = Path("/sys/fs/cgroup/cpu.max")
_LIMITES_MEMORIA = (Path("/sys/fs/cgroup/memory.max"), Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"))


@dataclass
class _Tarea:
    futuro: Future
    funcion: Callable[..., Any]
    argumentos: tuple


class Lectores:
    """Las solicitudes se turnan página a página. Lo de fondo cede el turno y deja un lector libre."""

    def __init__(self, cantidad: int) -> None:
        self.cantidad = max(cantidad, 1)
        self.maximo_de_fondo = max(self.cantidad - 1, 1)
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

    @property
    def lleno(self) -> bool:
        """Ya esperan páginas de tantas solicitudes que otra más solo alargaría la fila."""
        with self._novedad:
            return sum(len(c) for c in self._colas.values()) >= SOLICITUDES_POR_LECTOR * self.cantidad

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


def lectura_llena() -> bool:
    with _candado:
        grupos = list(_compartidos.values())
    return any(g.lleno for g in grupos)


def nucleos_disponibles() -> int:
    """Núcleos del contenedor (cuota de cgroup) o, sin cuota, los asignados al proceso."""
    try:
        cuota, periodo = _CUOTA_CPU.read_text().split()[:2]
        if cuota != "max":
            return max(1, math.ceil(int(cuota) / int(periodo)))
    except (OSError, ValueError):
        pass
    try:
        return len(os.sched_getaffinity(0)) or 1
    except AttributeError:
        return os.cpu_count() or 1


def memoria_disponible_mb() -> int | None:
    """Límite de memoria del contenedor (cgroup v2 o v1) o, sin límite, la memoria física."""
    for ruta in _LIMITES_MEMORIA:
        try:
            valor = ruta.read_text().strip()
        except OSError:
            continue
        if valor.isdigit() and int(valor) < 1 << 60:
            return int(valor) // (1024 * 1024)
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // (1024 * 1024)
    except (AttributeError, OSError, ValueError):
        return None


def capacidad(hilos: int, procesos: int, memoria_proceso_mb: int) -> tuple[int, int]:
    """Lectores y procesos aislados que caben: un lector por núcleo (más se pasan del plazo por página) y la suma de
    memorias dentro del límite del contenedor; nunca menos procesos que lectores."""
    lectores = max(1, min(hilos, nucleos_disponibles()))
    trabajadores = max(procesos, lectores)
    total = memoria_disponible_mb()
    if total and memoria_proceso_mb > 0:
        def necesaria() -> int:
            return MEMORIA_BASE_MB + lectores * MEMORIA_POR_LECTOR_MB + trabajadores * memoria_proceso_mb

        while trabajadores > 1 and necesaria() > total:
            trabajadores -= 1
            lectores = min(lectores, trabajadores)
    if (lectores, trabajadores) != (max(hilos, 1), max(procesos, 1)):
        log.info("Lectura con %d lectores y %d procesos aislados (pedidos %d y %d; %d núcleos, %s MB)", lectores,
                 trabajadores, hilos, procesos, nucleos_disponibles(), total)
    return lectores, trabajadores
