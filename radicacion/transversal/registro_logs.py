"""Logging con enmascarado de datos personales y formato JSON de una línea (apto para Cloud Logging)."""
from __future__ import annotations

import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, TextIO
from uuid import uuid4

from radicacion.seguridad.pii import enmascarar, enmascarar_dict

_ATRIBUTOS_ESTANDAR = frozenset(vars(logging.LogRecord("", 0, "", 0, "", None, None)).keys()) | {"message", "asctime"}
_MARCA_HANDLER = "_radicacion_json"
_CONTEXTO: dict[str, str] = {}


class FiltroPII(logging.Filter):
    """Enmascara mensaje, argumentos, extras y trazas antes de que lleguen a cualquier salida."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            mensaje = record.getMessage()
        except Exception:
            mensaje = f"{record.msg} {record.args}"
        record.msg = enmascarar(str(mensaje))
        record.args = None
        if record.exc_info:
            record.exc_text = enmascarar(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        if record.stack_info:
            record.stack_info = enmascarar(record.stack_info)
        for clave in [k for k in vars(record) if k not in _ATRIBUTOS_ESTANDAR]:
            setattr(record, clave, enmascarar_dict({clave: getattr(record, clave)})[clave])
        return True


class FiltroContexto(logging.Filter):
    """Agrega `job` y `corrida_id` de la corrida en curso y copia `alerta` en `evento`."""

    def filter(self, record: logging.LogRecord) -> bool:
        for clave, valor in tuple(_CONTEXTO.items()):
            if not hasattr(record, clave):
                setattr(record, clave, valor)
        alerta = getattr(record, "alerta", None)
        if alerta and not getattr(record, "evento", None):
            record.evento = alerta
        return True


@contextmanager
def contexto_corrida(job: str) -> Iterator[str]:
    """Marca los registros del proceso con el job y un identificador nuevo de corrida, que devuelve."""
    previo = dict(_CONTEXTO)
    corrida_id = f"{job}_{uuid4().hex[:16]}"
    _CONTEXTO.clear()
    _CONTEXTO.update(job=job, corrida_id=corrida_id)
    try:
        yield corrida_id
    finally:
        _CONTEXTO.clear()
        _CONTEXTO.update(previo)


class FormateadorJSON(logging.Formatter):
    """Una línea JSON por registro, con los campos que reconoce Cloud Logging (severity, message, time)."""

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
    return handler
