"""Tokens que gasta la IA, por hilo. Solo conteos."""
from __future__ import annotations

import logging
import threading

log = logging.getLogger(__name__)
_CONSUMO = threading.local()


def consumo_del_hilo(reiniciar: bool = False) -> dict[str, int]:
    """Tokens acumulados por las llamadas hechas en este hilo desde el último reinicio (para la caché y el costo)."""
    actual = getattr(_CONSUMO, "valor", None)
    if actual is None or reiniciar:
        _CONSUMO.valor = actual = {"llamadas": 0, "entrada": 0, "salida": 0, "razonamiento": 0}
    return actual


def anotar(proveedor: str, modelo: str, *, entrada: int | None, salida: int | None, razonamiento: int | None = 0) -> None:
    entrada, salida, razonamiento = entrada or 0, salida or 0, razonamiento or 0
    total = consumo_del_hilo()
    total["llamadas"] += 1
    total["entrada"] += entrada
    total["salida"] += salida
    total["razonamiento"] += razonamiento
    log.info("%s consumo modelo=%s entrada=%d salida=%d razonamiento=%d", proveedor, modelo, entrada, salida, razonamiento)
