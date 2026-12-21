from __future__ import annotations

import json
import logging
import re
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, TextIO
from uuid import uuid4

from radicacion.seguridad.pii import enmascarar, enmascarar_dict

_ATRIBUTOS_ESTANDAR = frozenset(vars(logging.LogRecord("", 0, "", 0, "", None, None)).keys()) | {"message", "asctime"}
_MARCA_HANDLER = "_radicacion_json"
_CONTEXTO: dict[str, str] = {}
_CONTEXTO_TAREA: ContextVar[dict[str, str] | None] = ContextVar("contexto_tarea", default=None)
# Identificadores de operación, no datos personales: sin ellos no se recupera un radicado recibido y no guardado.
_SIN_ENMASCARAR = frozenset({"numero_radicado", "id_sgdea", "solicitud_id", "anexo_id", "corrida_id", "job", "evento",
                             "alerta", "fase", "resultado", "actor", "metodo"})
# Sus registros de depuración llevan URL completas con parámetros y cuerpos de respuesta.
_TERCEROS = ("httpx", "httpcore", "urllib3", "requests", "google", "google_genai", "grpc", "msal", "hpack", "h2",
             "asyncio", "PIL", "pikepdf", "charset_normalizer")
_NO_CONTROLADAS = "radicacion.no_controlada"
_DE_RADICADO = frozenset({"numero_radicado", "id_sgdea"})
_FORMA_IDENTIFICADOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,79}")


def _es_identificador(clave: str, valor: Any) -> bool:
    if clave in _DE_RADICADO and isinstance(valor, int) and not isinstance(valor, bool):
        return True
    if not isinstance(valor, str) or not _FORMA_IDENTIFICADOR.fullmatch(valor):
        return False
    if clave in _DE_RADICADO:
        return any(c.isdigit() for c in valor)
    return enmascarar(valor, estricto=True) == valor


class FiltroPII(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            mensaje = record.getMessage()
        except Exception:
            mensaje = f"{record.msg} {record.args}"
        record.msg = enmascarar(str(mensaje), estricto=True)
        record.args = None
        if record.exc_info:
            record.exc_text = enmascarar(logging.Formatter().formatException(record.exc_info), estricto=True)
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = enmascarar(record.exc_text, estricto=True)
        if record.stack_info:
            record.stack_info = enmascarar(record.stack_info, estricto=True)
        for clave in [k for k in vars(record) if k not in _ATRIBUTOS_ESTANDAR]:
            valor = getattr(record, clave)
            if clave in _SIN_ENMASCARAR and _es_identificador(clave, valor):
                continue
            if clave in _DE_RADICADO and valor is not None:
                setattr(record, clave, "[oculto]")
                continue
            setattr(record, clave, next(iter(enmascarar_dict({clave: valor}, estricto=True).values())))
        return True


class FiltroContexto(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        for clave, valor in tuple({**_CONTEXTO, **(_CONTEXTO_TAREA.get() or {})}.items()):
            if not hasattr(record, clave):
                setattr(record, clave, valor)
        alerta = getattr(record, "alerta", None)
        if alerta and not getattr(record, "evento", None):
            record.evento = alerta
        return True


@contextmanager
def contexto_corrida(job: str) -> Iterator[str]:
    previo = dict(_CONTEXTO)
    corrida_id = f"{job}_{uuid4().hex[:16]}"
    _CONTEXTO.clear()
    _CONTEXTO.update(job=job, corrida_id=corrida_id)
    try:
        yield corrida_id
    finally:
        _CONTEXTO.clear()
        _CONTEXTO.update(previo)


@contextmanager
def contexto_tarea(job: str, corrida_id: str) -> Iterator[None]:
    marca = _CONTEXTO_TAREA.set({"job": job, "corrida_id": corrida_id})
    try:
        yield
    finally:
        _CONTEXTO_TAREA.reset(marca)


class FormateadorJSON(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        datos: dict[str, Any] = {
            "severity": record.levelname,
            "message": record.getMessage(),
            "time": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "logger": record.name,
            "logging.googleapis.com/sourceLocation": {"file": record.pathname, "line": record.lineno,
                                                      "function": record.funcName},
        }
        if record.exc_text:
            datos["exception"] = record.exc_text
        if record.stack_info:
            datos["stack"] = record.stack_info
        datos.update({k: v for k, v in vars(record).items() if k not in _ATRIBUTOS_ESTANDAR})
        return json.dumps(datos, ensure_ascii=False, default=str)


def _no_controlada(tipo: type[BaseException], valor: BaseException, traza: Any) -> None:
    if issubclass(tipo, KeyboardInterrupt):
        sys.__excepthook__(tipo, valor, traza)
        return
    logging.getLogger(_NO_CONTROLADAS).critical("excepción no controlada error=%s", tipo.__name__,
                                                exc_info=(tipo, valor, traza))


def _no_controlada_en_hilo(args: threading.ExceptHookArgs) -> None:
    if args.exc_type is not SystemExit:
        logging.getLogger(_NO_CONTROLADAS).critical(
            "excepción no controlada en un hilo error=%s", args.exc_type.__name__,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def configurar_logging(nivel: str | int = "INFO", flujo: TextIO | None = None) -> logging.Handler:
    """Configura el logger raíz: JSON de una línea, filtro de datos personales y contexto de corrida. Idempotente."""
    raiz = logging.getLogger()
    for handler in [h for h in raiz.handlers if getattr(h, _MARCA_HANDLER, False)]:
        raiz.removeHandler(handler)
    handler = logging.StreamHandler(flujo or sys.stderr)
    handler.addFilter(FiltroPII())
    handler.addFilter(FiltroContexto())
    handler.setFormatter(FormateadorJSON())
    setattr(handler, _MARCA_HANDLER, True)
    raiz.addHandler(handler)
    raiz.setLevel(nivel.upper() if isinstance(nivel, str) else nivel)
    for nombre in _TERCEROS:
        tercero = logging.getLogger(nombre)
        tercero.setLevel(max(tercero.level, logging.WARNING))
    # Las advertencias y las excepciones sin atrapar se escriben fuera de logging: sin esto salen sin enmascarar.
    logging.captureWarnings(False)
    logging.captureWarnings(True)
    sys.excepthook = _no_controlada
    threading.excepthook = _no_controlada_en_hilo
    return handler
