"""Ejecución aislada de los ataques: un proceso servidor (spawn) con P1 real que atiende un ataque a la vez."""
from __future__ import annotations

import logging
import multiprocessing
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import psutil

_TIEMPO_ARRANQUE_S = 300.0


@dataclass
class Ejecucion:
    """Resultado crudo de un ataque en el proceso servidor (o la causa de que no lo haya)."""
    datos: dict = field(default_factory=dict)
    duracion: float = 0.0
    memoria_mb: float = 0.0
    colgado: bool = False
    excepcion: str | None = None


class _CapturaLogs(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.mensajes: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.mensajes.append(record.getMessage())
        except Exception:  # noqa: BLE001 - un mensaje con formato roto se registra tal cual
            self.mensajes.append(str(record.msg))


def _solicitud(entrada: tuple):
    from radicacion.dominio.modelos import Canal
    from radicacion.p1_recepcion.correo import parsear_correo
    from radicacion.p1_recepcion.registro import crear_solicitud

    canal, datos = entrada
    if canal == "directo":
        return crear_solicitud(Canal.CORREO, id_externo="ataque-sintetico", **datos)
    parseado = parsear_correo(datos)
    return crear_solicitud(Canal.CORREO, remitente=parseado.remitente, asunto=parseado.asunto, cuerpo=parseado.cuerpo,
                           cuerpo_html=parseado.cuerpo_html,
                           anexos=[(a.nombre, a.contenido, a.tipo_mime_declarado) for a in parseado.adjuntos],
                           id_externo="ataque-sintetico")


def _procesar(entrada: tuple, carpeta: Path, motor: tuple) -> dict:
    """Como el job: un correo que no se puede procesar de forma segura pasa completo a revisión con su motivo."""
    from radicacion.adaptadores.originales import OriginalesEfimeros
    from radicacion.p1_recepcion.correo import CorreoNoProcesable
    from radicacion.p1_recepcion.pipeline import ProyectoRecepcion

    from .conftest import AuditoriaMemoria, KBMemoria, config_banco

    kb, auditoria = KBMemoria(), AuditoriaMemoria()
    p1 = ProyectoRecepcion(config_banco(carpeta / "datos", motor), kb, OriginalesEfimeros(dir_temporal=carpeta / "almacen"),
                           motor[0], auditoria)
    try:
        solicitud, contenidos = _solicitud(entrada)
    except CorreoNoProcesable as e:
        return {"revision": e.motivo}
    ingreso = p1.ingresar(solicitud, contenidos)
    p1.leer(ingreso.solicitud_id)
    final = kb.obtener_solicitud(ingreso.solicitud_id)
    datos: dict = {"remitente": final.remitente if final else None, "hallazgos": [], "errores_lectura": [],
                   "anexos": [(a.nombre, a.bloqueado, getattr(a.lectura, "value", a.lectura)) for a in final.anexos]
                   if final else [],
                   "fragmentos": [(f.texto, f.sospechoso) for f in kb.fragmentos(ingreso.solicitud_id)]}
    for evento in auditoria.lista:
        if evento.etapa == "p1.seguridad":
            datos["hallazgos"] += [(h["codigo"], h["severidad"]) for h in evento.detalle.get("hallazgos", [])]
        elif evento.etapa == "p1.lectura":
            datos["errores_lectura"] += [e["codigo"] for e in evento.detalle.get("errores", [])]
    return datos


def _atender(entrada: tuple, carpeta: Path, motor: tuple) -> dict:
    logs = _CapturaLogs()
    raiz = logging.getLogger("radicacion")
    raiz.addHandler(logs)
    raiz.setLevel(logging.DEBUG)
    try:
        datos = _procesar(entrada, carpeta, motor)
    except BaseException as e:  # noqa: BLE001 - el banco registra cualquier excepción que escape a P1
        datos = {"excepcion": f"{type(e).__name__}: {str(e)[:200]}"}
    finally:
        raiz.removeHandler(logs)
    datos["logs"] = logs.mensajes
    return datos


def _calentar(carpeta: Path, motor: tuple) -> None:
    from muestras import generar_muestras as gm

    entrada = ("directo", {"remitente": "a@correo-ejemplo.co", "asunto": "Precalentar", "cuerpo": "Hola",
                           "anexos": [("a.pdf", gm.pdf([["Hola"]]), "application/pdf"),
                                      ("b.png", gm.png_con_texto(["Hola"]), "image/png")]})
    _procesar(entrada, carpeta, motor)


def _servidor(conexion, ruta_tesseract: str | None, idioma: str, carpeta_calentar: str) -> None:
    from .conftest import crear_motor

    motor = crear_motor(ruta_tesseract, idioma)
    _calentar(Path(carpeta_calentar), motor)
    conexion.send("listo")
    while True:
        try:
            pedido = conexion.recv()
        except EOFError:
            return
        if pedido is None:
            return
        entrada, carpeta = pedido
        conexion.send(_atender(entrada, Path(carpeta), motor))


def _rss_arbol(proceso: psutil.Process) -> int:
    total = 0
    try:
        procesos = [proceso, *proceso.children(recursive=True)]
    except psutil.Error:
        return 0
    for p in procesos:
        try:
            total += p.memory_info().rss
        except psutil.Error:
            pass
    return total


class _Memoria(threading.Thread):
    """Pico de memoria residente del árbol del servidor durante un ataque, muestreado cada 50 ms."""

    def __init__(self, proceso: psutil.Process) -> None:
        super().__init__(daemon=True)
        self._proceso = proceso
        self._parar = threading.Event()
        self.base = _rss_arbol(proceso)
        self.pico = self.base

    def run(self) -> None:
        while not self._parar.wait(0.05):
            self.pico = max(self.pico, _rss_arbol(self._proceso))

    def detener(self) -> float:
        self._parar.set()
        self.join(1)
        return max(self.pico - self.base, 0) / (1024 * 1024)


def terminar_arbol(pid: int) -> None:
    """Mata el proceso y todos sus descendientes, y espera a que terminen."""
    try:
        raiz = psutil.Process(pid)
        procesos = [*raiz.children(recursive=True), raiz]
    except psutil.Error:
        return
    for p in procesos:
        try:
            p.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(procesos, timeout=10)


class Ejecutor:
    """Proceso servidor reutilizable; se reemplaza tras un cuelgue o una caída."""

    def __init__(self, ruta_tesseract: str | None, idioma: str, carpeta: Path) -> None:
        self._argumentos = (ruta_tesseract, idioma)
        self._carpeta = carpeta
        self._arranques = 0
        self._proceso = None
        self._conexion = None

    def _iniciar(self) -> None:
        contexto = multiprocessing.get_context("spawn")
        self._conexion, extremo = contexto.Pipe()
        self._arranques += 1
        calentar = self._carpeta / f"calentar_{self._arranques}"
        self._proceso = contexto.Process(target=_servidor, args=(extremo, *self._argumentos, str(calentar)),
                                         name="banco-ataques")
        self._proceso.start()
        extremo.close()
        if not self._conexion.poll(_TIEMPO_ARRANQUE_S) or self._conexion.recv() != "listo":
            self.cerrar()
            raise RuntimeError("el proceso del banco de ataques no arrancó")

    def ejecutar(self, entrada: tuple, carpeta: Path, limite_s: float) -> Ejecucion:
        if self._proceso is None or not self._proceso.is_alive():
            self._iniciar()
        memoria = _Memoria(psutil.Process(self._proceso.pid))
        memoria.start()
        inicio = time.monotonic()
        resultado = Ejecucion()
        try:
            self._conexion.send((entrada, str(carpeta)))
            if self._conexion.poll(limite_s):
                resultado.datos = self._conexion.recv()
            else:
                resultado.colgado = True
        except (EOFError, OSError, BrokenPipeError) as e:
            resultado.excepcion = f"el proceso del banco terminó: {type(e).__name__}"
        resultado.duracion = time.monotonic() - inicio
        resultado.memoria_mb = memoria.detener()
        if resultado.colgado or resultado.excepcion:
            self.cerrar()
        return resultado

    def cerrar(self) -> None:
        if self._proceso is not None:
            terminar_arbol(self._proceso.pid)
            self._proceso.join(10)
        if self._conexion is not None:
            self._conexion.close()
        self._proceso = self._conexion = None
