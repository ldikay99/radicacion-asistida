from __future__ import annotations

import logging
import threading

log = logging.getLogger(__name__)
_CONSUMO = threading.local()
_CLAVES = ("llamadas", "entrada", "cacheados", "salida", "razonamiento")
_PROCESO: dict[str, float] = {}
_CANDADO = threading.Lock()


def consumo_del_hilo(reiniciar: bool = False) -> dict[str, int]:
    """Tokens acumulados por las llamadas hechas en este hilo desde el último reinicio (para la caché y el costo)."""
    actual = getattr(_CONSUMO, "valor", None)
    if actual is None or reiniciar:
        _CONSUMO.valor = actual = dict.fromkeys(_CLAVES, 0)
    return actual


def consumo_del_proceso(reiniciar: bool = False) -> dict[str, float]:
    with _CANDADO:
        if reiniciar or not _PROCESO:
            _PROCESO.clear()
            _PROCESO.update(dict.fromkeys((*_CLAVES, "herramientas", "vacias", "pedidos", "segundos_ia"), 0))
        return dict(_PROCESO)


def sumar_al_proceso(consumo: dict, **extra: float) -> None:
    consumo_del_proceso()
    with _CANDADO:
        for clave, valor in {**consumo, **extra}.items():
            if clave in _PROCESO and isinstance(valor, (int, float)):
                _PROCESO[clave] += valor


def anotar(proveedor: str, modelo: str, *, entrada: int | None, salida: int | None, razonamiento: int | None = 0,
           cacheados: int | None = 0) -> None:
    entrada, salida, razonamiento, cacheados = entrada or 0, salida or 0, razonamiento or 0, cacheados or 0
    total = consumo_del_hilo()
    total["llamadas"] += 1
    total["entrada"] += entrada
    total["cacheados"] += cacheados
    total["salida"] += salida
    total["razonamiento"] += razonamiento
    log.info("%s consumo modelo=%s entrada=%d cacheados=%d salida=%d razonamiento=%d", proveedor, modelo, entrada,
             cacheados, salida, razonamiento)
