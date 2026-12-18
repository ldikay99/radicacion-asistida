"""Ejecución aislada del análisis de documentos no confiables."""
from __future__ import annotations

import atexit
import logging
import multiprocessing
import os
import queue
import threading
import time
from collections.abc import Callable
from typing import Any

from radicacion.p1_recepcion.lectores import capacidad

log = logging.getLogger(__name__)
_CONTEXTO = multiprocessing.get_context("spawn")
_ESPERA_ARRANQUE_S = 60.0


MOTIVOS_DE_TIEMPO = frozenset({"limite_tiempo", "sin_trabajador_libre", "arranque_trabajador"})


class LimiteExcedido(Exception):
    """La tarea superó el tiempo o la memoria del trabajador. `str(e)` es el motivo."""


def _limitar_memoria(megabytes: int) -> None:
    if megabytes <= 0 or os.name != "posix":
        return
    import resource

    limite = megabytes * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (limite, limite))


EN_TRABAJADOR = False


def _precargar() -> None:
    """Importa los extractores antes de aceptar tareas: la importación no cuenta en el tiempo de un documento."""
    import pikepdf  # noqa: F401
    import pypdfium2  # noqa: F401

    from radicacion.p1_recepcion.formatos.despacho import formatos
    from radicacion.p1_recepcion.ocr.metricas import _lexico

    formatos()
    _lexico()


def _bucle_trabajador(conexion, megabytes: int) -> None:
    global EN_TRABAJADOR
    EN_TRABAJADOR = True
    if os.name == "posix":
        os.setsid()  # la señal de apagado del servidor no corta la página que se está leyendo
    _limitar_memoria(megabytes)
    _precargar()
    conexion.send(("listo", None))
    while True:
        try:
            mensaje = conexion.recv()
        except EOFError:
            return
        if mensaje is None:
            return
        funcion, argumentos = mensaje
        try:
            respuesta = ("ok", funcion(*argumentos))
        except MemoryError:
            respuesta = ("memoria", None)
        except Exception as e:  # noqa: BLE001 - el error viaja al proceso principal
            respuesta = ("error", e)
        try:
            conexion.send(respuesta)
        except Exception as e:  # noqa: BLE001 - resultado o excepción no serializable
            conexion.send(("error", RuntimeError(type(e).__name__)))


class _Trabajador:
    def __init__(self, megabytes: int) -> None:
        self.conexion, extremo = _CONTEXTO.Pipe()
        self.proceso = _CONTEXTO.Process(target=_bucle_trabajador, args=(extremo, megabytes), daemon=True)
        self.proceso.start()
        extremo.close()
        self.tareas = 0
        if not self.conexion.poll(_ESPERA_ARRANQUE_S):
            self.terminar()
            raise LimiteExcedido("arranque_trabajador")
        self.conexion.recv()

    def ejecutar(self, funcion: Callable, argumentos: tuple, tiempo_maximo: float) -> Any:
        self.tareas += 1
        self.conexion.send((funcion, argumentos))
        if not self.conexion.poll(max(tiempo_maximo, 0.0)):
            self.terminar()
            raise LimiteExcedido("limite_tiempo")
        try:
            estado, valor = self.conexion.recv()
        except (EOFError, OSError) as e:
            self.terminar()
            raise LimiteExcedido("proceso_terminado") from e
        if estado == "memoria":
            self.terminar()
            raise LimiteExcedido("limite_memoria")
        if estado == "error":
            raise valor
        return valor

    def vivo(self) -> bool:
        return self.proceso.is_alive()

    def terminar(self) -> None:
        try:
            self.conexion.close()
        finally:
            if self.proceso.is_alive():
                self.proceso.kill()
            self.proceso.join(5)


class Aislador:
    """Grupo de trabajadores reutilizables. Seguro entre hilos: cada hilo toma un trabajador libre."""

    def __init__(self, procesos: int = 2, memoria_mb: int = 0, tareas_por_trabajador: int = 200) -> None:
        self.memoria_mb = memoria_mb
        self.tareas_por_trabajador = tareas_por_trabajador
        self._libres: queue.Queue[_Trabajador | None] = queue.Queue()
        for _ in range(max(procesos, 1)):
            self._libres.put(None)
        self._cerrado = False

    def ejecutar(self, funcion: Callable, *argumentos, tiempo_maximo: float) -> Any:
        """Ejecuta `funcion(*argumentos)` en un trabajador."""
        limite = time.monotonic() + tiempo_maximo
        try:
            trabajador = self._libres.get(timeout=max(tiempo_maximo, 0.0))
        except queue.Empty as e:
            raise LimiteExcedido("sin_trabajador_libre") from e
        try:
            if trabajador is None or not trabajador.vivo() or trabajador.tareas >= self.tareas_por_trabajador:
                if trabajador is not None:
                    trabajador.terminar()
                trabajador = _Trabajador(self.memoria_mb)
            inicio = time.monotonic()
            try:
                return trabajador.ejecutar(funcion, argumentos, limite - time.monotonic())
            except LimiteExcedido:
                log.warning("Tarea aislada %s excedió límites tras %.1f s", getattr(funcion, "__name__", "?"),
                            time.monotonic() - inicio)
                trabajador = None
                raise
        finally:
            self._libres.put(trabajador if not self._cerrado else None)

    def cerrar(self) -> None:
        self._cerrado = True
        while True:
            try:
                trabajador = self._libres.get_nowait()
            except queue.Empty:
                return
            if trabajador is not None:
                trabajador.terminar()


_compartidos: dict[tuple[int, int], Aislador] = {}
_candado = threading.Lock()


def compartido(procesos: int, memoria_mb: int) -> Aislador:
    """Un grupo por configuración y por proceso: los trabajadores se reutilizan entre solicitudes."""
    with _candado:
        clave = (procesos, memoria_mb)
        if clave not in _compartidos:
            _compartidos[clave] = Aislador(procesos, memoria_mb)
        return _compartidos[clave]


def ejecutar_aislado(cfg, funcion: Callable, *argumentos, tiempo_maximo: float) -> Any:
    """Ejecuta en el grupo compartido según `cfg.aislar_lectura`; en línea si ya se está en un trabajador."""
    if EN_TRABAJADOR or not cfg.aislar_lectura:
        return funcion(*argumentos)
    procesos = capacidad(cfg.hilos_ocr, cfg.procesos_lectura, cfg.memoria_maxima_lectura_mb)[1]
    aislador = compartido(procesos, cfg.memoria_maxima_lectura_mb)
    return aislador.ejecutar(funcion, *argumentos, tiempo_maximo=tiempo_maximo)


@atexit.register
def _cerrar_compartidos() -> None:
    for aislador in _compartidos.values():
        aislador.cerrar()
