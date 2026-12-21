from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from typing import Any

_FALTA = object()


def _medir(valor: Any) -> int:
    if valor is None:
        return 0
    if isinstance(valor, (bytes, bytearray)):
        return len(valor)
    if isinstance(valor, dict):
        return sum(_medir(v) for v in valor.values())
    if isinstance(valor, (tuple, list)):
        return sum(_medir(v) for v in valor)
    return 64


class _Vuelo:
    def __init__(self) -> None:
        self.listo = threading.Event()
        self.bien = False
        self.valor: Any = None


class MemoriaEfimera:

    def __init__(self, tope_bytes: int, vigencia_s: float, reloj: Callable[[], float] = time.monotonic) -> None:
        self.tope, self.vigencia = tope_bytes, vigencia_s
        self._reloj = reloj
        self._datos: OrderedDict[Hashable, tuple[float, int, Any]] = OrderedDict()
        self._vuelos: dict[Hashable, _Vuelo] = {}
        self._candado = threading.Lock()
        self._barrido: threading.Timer | None = None
        self.ocupado = 0

    def __len__(self) -> int:
        with self._candado:
            self._vencer()
            return len(self._datos)

    def tomar(self, llave: Hashable, hacer: Callable[[], Any], medir: Callable[[Any], int] = _medir) -> Any:
        while True:
            with self._candado:
                self._vencer()
                if llave in self._datos:
                    return self._datos[llave][2]
                vuelo = self._vuelos.get(llave)
                if vuelo is None:
                    vuelo = self._vuelos[llave] = _Vuelo()
                    break
            vuelo.listo.wait()
            if vuelo.bien:
                return vuelo.valor
            # Si falló quien lo traía (por ejemplo, sin cupo), cada uno lo intenta por su cuenta.
        try:
            valor = hacer()
        except BaseException:
            with self._candado:
                del self._vuelos[llave]
            vuelo.listo.set()
            raise
        with self._candado:
            self._guardar(llave, valor, medir(valor))
            del self._vuelos[llave]
        vuelo.valor, vuelo.bien = valor, True
        vuelo.listo.set()
        return valor

    def olvidar(self, llave: Hashable) -> None:
        with self._candado:
            guardado = self._datos.pop(llave, None)
            if guardado is not None:
                self.ocupado -= guardado[1]

    def vaciar(self) -> None:
        with self._candado:
            self._datos.clear()
            self.ocupado = 0

    def _guardar(self, llave: Hashable, valor: Any, tamano: int) -> None:
        if tamano > self.tope:
            return
        self._datos[llave] = (self._reloj(), tamano, valor)
        self.ocupado += tamano
        while self.ocupado > self.tope:
            self.ocupado -= self._datos.popitem(last=False)[1][1]
        if self._barrido is None:
            self._programar(self.vigencia)

    def _vencer(self) -> None:
        limite = self._reloj() - self.vigencia
        while self._datos:
            llave, (momento, tamano, _) = next(iter(self._datos.items()))
            if momento > limite:
                return
            del self._datos[llave]
            self.ocupado -= tamano

    def _programar(self, espera_s: float) -> None:
        self._barrido = threading.Timer(max(1.0, espera_s), self._barrer)
        self._barrido.daemon = True
        self._barrido.start()

    def _barrer(self) -> None:
        with self._candado:
            self._vencer()
            self._barrido = None
            if self._datos:
                momento = next(iter(self._datos.values()))[0]
                self._programar(momento + self.vigencia - self._reloj())
