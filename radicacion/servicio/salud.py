from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

log = logging.getLogger(__name__)

VIGENCIA_S = 60.0
OK, FALLA = "ok", "falla"


class Salud:
    def __init__(self, comprobaciones: dict[str, Callable[[], object]], vigencia_s: float = VIGENCIA_S,
                 reloj: Callable[[], float] = time.monotonic) -> None:
        self._comprobaciones = dict(comprobaciones)
        self._vigencia, self._reloj = vigencia_s, reloj
        self._vistos: dict[str, tuple[bool, float]] = {}
        self._candado = threading.Lock()

    def anotar(self, nombre: str, bien: bool) -> None:
        if nombre in self._comprobaciones:
            with self._candado:
                self._vistos[nombre] = (bien, self._reloj())

    def estado(self) -> dict[str, str]:
        salida = {}
        for nombre, comprobar in self._comprobaciones.items():
            with self._candado:
                visto = self._vistos.get(nombre)
            if visto is None or self._reloj() - visto[1] >= self._vigencia:
                try:
                    comprobar()
                    bien = True
                except Exception as error:  # noqa: BLE001 - el componente queda en falla hasta la próxima comprobación
                    log.warning("comprobacion fallida componente=%s error=%s", nombre, type(error).__name__)
                    bien = False
                self.anotar(nombre, bien)
                visto = (bien, self._reloj())
            salida[nombre] = OK if visto[0] else FALLA
        return salida
