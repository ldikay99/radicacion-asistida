from __future__ import annotations

import atexit
import logging
import multiprocessing
import os
import queue
import signal
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from radicacion.config import Config
from radicacion.p1_recepcion.lectores import capacidad

log = logging.getLogger(__name__)
_CONTEXTO = multiprocessing.get_context("spawn")
_ESPERA_ARRANQUE_S = 60.0


MOTIVOS_DE_TIEMPO = frozenset({"limite_tiempo", "sin_trabajador_libre", "arranque_trabajador"})


class LimiteExcedido(Exception):
    """La tarea superó el tiempo o la memoria del trabajador. `str(e)` es el motivo."""


MAX_BYTES_ARCHIVO = 256 * 1024 * 1024
MEMORIA_ACOTADA_MB = 1536


def _limitar_recursos(megabytes: int) -> None:
    if os.name != "posix":
        return
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))  # un volcado de memoria llevaría el documento al disco
    _bajar_limite(resource, resource.RLIMIT_FSIZE, MAX_BYTES_ARCHIVO)
    if megabytes > 0:
        limite = megabytes * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limite, limite))


def _bajar_limite(resource, recurso: int, valor: int) -> None:
    duro = resource.getrlimit(recurso)[1]
    if duro == resource.RLIM_INFINITY or duro > valor:
        resource.setrlimit(recurso, (valor, valor))


_ENTORNO_DEL_TRABAJADOR = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "USERNAME", "SHELL", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TEMP", "TMP",
    "VIRTUAL_ENV", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "LIBARCHIVE", "TESSDATA_PREFIX", "SSL_CERT_FILE",
    "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "SYSTEMROOT", "SYSTEMDRIVE",
    "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
    "PROGRAMFILES(X86)", "COMMONPROGRAMFILES", "OS", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
    "COMPUTERNAME", "HOMEDRIVE", "HOMEPATH",
})
_PREFIJOS_DEL_ENTORNO = ("LC_", "PYTHON", "OMP_", "OPENBLAS_", "MKL_", "COV_CORE_", "COVERAGE_")


def _necesaria(nombre: str) -> bool:
    mayusculas = nombre.upper()
    return mayusculas in _ENTORNO_DEL_TRABAJADOR or mayusculas.startswith(_PREFIJOS_DEL_ENTORNO)


def entorno_limpio() -> dict[str, str]:
    return {n: v for n, v in os.environ.items() if _necesaria(n)}


def limpiar_entorno() -> list[str]:
    sobrantes = [n for n in os.environ if not _necesaria(n)]
    if sys.platform == "linux":
        _borrar_del_bloque_inicial(sobrantes)
    for nombre in sobrantes:
        del os.environ[nombre]
    return sobrantes


def _borrar_del_bloque_inicial(nombres: list[str]) -> None:
    # /proc/<pid>/environ muestra el bloque con que arrancó el proceso aunque la variable ya no exista
    import ctypes

    try:
        entorno = ctypes.POINTER(ctypes.c_void_p).in_dll(ctypes.CDLL(None), "environ")
    except (OSError, ValueError):
        return
    prefijos = tuple(os.fsencode(n) + b"=" for n in nombres)
    posicion = 0
    while prefijos and (direccion := entorno[posicion]):
        variable = ctypes.string_at(direccion)
        if variable.startswith(prefijos):
            inicio = variable.index(b"=") + 1
            ctypes.memset(direccion + inicio, 0, len(variable) - inicio)
        posicion += 1


_SECRETOS_DE_CONFIG = {nombre: None for nombre, campo in Config.model_fields.items()
                       if "SecretStr" in str(campo.annotation)} | {"servicio_claves": {}}


def sin_secretos(argumento: Any) -> Any:
    return argumento.model_copy(update=_SECRETOS_DE_CONFIG) if isinstance(argumento, Config) else argumento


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
    from radicacion.transversal.registro_logs import configurar_logging

    configurar_logging("WARNING")
    if os.name == "posix":
        os.setsid()  # la señal de apagado del servidor no corta la página que se está leyendo
    limpiar_entorno()
    _limitar_recursos(megabytes)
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
        self.conexion.send((funcion, tuple(sin_secretos(a) for a in argumentos)))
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
                _terminar_grupo(self.proceso.pid)
                self.proceso.kill()
            self.proceso.join(5)


def _terminar_grupo(pid: int | None) -> None:
    # el trabajador es líder de su sesión: con él terminan los procesos que haya lanzado
    if os.name != "posix" or pid is None:
        return
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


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


def ejecutar_acotado(funcion: Callable, *argumentos, tiempo_maximo: float) -> Any:
    # Para quien no tiene la configuración a mano: usa el grupo ya creado o uno mínimo.
    if EN_TRABAJADOR:
        return funcion(*argumentos)
    with _candado:
        aislador = next(iter(_compartidos.values()), None)
    aislador = aislador or compartido(1, MEMORIA_ACOTADA_MB)
    return aislador.ejecutar(funcion, *argumentos, tiempo_maximo=tiempo_maximo)


@atexit.register
def _cerrar_compartidos() -> None:
    for aislador in _compartidos.values():
        aislador.cerrar()
