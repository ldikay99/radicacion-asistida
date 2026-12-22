"""Cuántos casos se atienden a la vez: un máximo y, antes de cada uno, la memoria y los lectores libres en ese momento."""
from __future__ import annotations

import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import copy_context
from enum import IntEnum
from pathlib import Path
from typing import Any

MEMORIA_POR_CASO_MB = 300
ASENTAR_S = 5.0
REVISAR_S = 1.0
_CGROUP = Path("/sys/fs/cgroup")
_MEMINFO = Path("/proc/meminfo")


class Turno(IntEnum):
    """Quién pasa primero cuando se libera un cupo."""
    PERSONA = 0
    ANALISIS = 1
    LECTURA = 2


def _entero(ruta: Path) -> int | None:
    try:
        texto = ruta.read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return None
    return int(texto) if texto.isdigit() and int(texto) < 1 << 60 else None


def _renglon(ruta: Path, clave: str) -> int:
    try:
        for renglon in ruta.read_text(encoding="ascii").splitlines():
            partes = renglon.split()
            if partes and partes[0] == clave:
                return int(partes[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0


def memoria_libre_mb(cgroup: Path = _CGROUP, meminfo: Path = _MEMINFO) -> int | None:
    """Memoria libre ahora: la del contenedor (sin contar la caché de archivos) o la del equipo, la menor. None sin dato."""
    libres = []
    for limite, uso, detalle, cache in (("memory.max", "memory.current", "memory.stat", "inactive_file"),
                                        ("memory/memory.limit_in_bytes", "memory/memory.usage_in_bytes",
                                         "memory/memory.stat", "total_inactive_file")):
        tope, usada = _entero(cgroup / limite), _entero(cgroup / uso)
        if tope is not None and usada is not None:
            libres.append(tope - max(usada - _renglon(cgroup / detalle, cache), 0))
            break
    if equipo := _renglon(meminfo, "MemAvailable:"):
        libres.append(equipo * 1024)
    return max(min(libres), 0) // (1024 * 1024) if libres else None


def _lectura_llena() -> bool:
    from radicacion.p1_recepcion.lectores import lectura_llena
    return lectura_llena()


class Cupos:

    def __init__(self, maximo: int, *, memoria_libre: Callable[[], int | None] = memoria_libre_mb,
                 lectura_llena: Callable[[], bool] = _lectura_llena,
                 reloj: Callable[[], float] = time.monotonic) -> None:
        self.maximo = max(1, maximo)
        self._memoria_libre, self._lectura_llena, self._reloj = memoria_libre, lectura_llena, reloj
        self._novedad = threading.Condition()
        self._desde: dict[object, float] = {}
        self._esperan: Counter[Turno] = Counter()

    @property
    def en_uso(self) -> int:
        return len(self._desde)

    def _cabe(self, turno: Turno) -> bool:
        if len(self._desde) >= self.maximo or any(n for t, n in self._esperan.items() if t < turno):
            return False
        if not self._desde:
            return True
        # Lo recién tomado todavía no ocupa su memoria: se le reserva.
        ahora = self._reloj()
        recientes = sum(ahora - desde < ASENTAR_S for desde in self._desde.values())
        libre = self._memoria_libre()
        if libre is not None and libre < MEMORIA_POR_CASO_MB * (1 + recientes):
            return False
        return turno != Turno.LECTURA or not self._lectura_llena()

    def tomar(self, turno: Turno, seguir: Callable[[], bool] = lambda: True) -> Callable[[], None] | None:
        """Espera un cupo y devuelve cómo soltarlo; None si `seguir` deja de cumplirse."""
        cupo = object()
        with self._novedad:
            self._esperan[turno] += 1
            try:
                while not self._cabe(turno):
                    if not seguir():
                        return None
                    self._novedad.wait(REVISAR_S)
                self._desde[cupo] = self._reloj()
            finally:
                self._esperan[turno] -= 1
                self._novedad.notify_all()

        def soltar() -> None:
            with self._novedad:
                self._desde.pop(cupo, None)
                self._novedad.notify_all()
        return soltar

    @contextmanager
    def ocupar(self, turno: Turno, seguir: Callable[[], bool] = lambda: True) -> Iterator[bool]:
        soltar = self.tomar(turno, seguir)
        try:
            yield soltar is not None
        finally:
            if soltar is not None:
                soltar()


def lanzar(nombre: str, funcion: Callable[..., Any], *argumentos: Any,
           al_terminar: Callable[[], None] | None = None) -> Future:
    """Corre en un hilo que no retiene el apagado del proceso."""
    futuro: Future = Future()
    contexto = copy_context()

    def correr() -> None:
        try:
            resultado = contexto.run(funcion, *argumentos)
        except BaseException as error:  # noqa: BLE001 - viaja a quien espera el resultado
            if al_terminar is not None:
                al_terminar()
            futuro.set_exception(error)
        else:
            if al_terminar is not None:
                al_terminar()
            futuro.set_result(resultado)

    threading.Thread(target=correr, name=nombre, daemon=True).start()
    return futuro
