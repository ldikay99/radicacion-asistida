from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Definicion:
    nombre: str
    tipo: type
    defecto: Any
    minimo: float | None = None
    maximo: float | None = None

    def validar(self, valor: Any) -> Any:
        if self.tipo is bool:
            if not isinstance(valor, bool):
                raise ValueError("se esperaba verdadero/falso")
            return valor
        if isinstance(valor, bool) or not isinstance(valor, (int, float)):
            raise ValueError("se esperaba un número")
        numero = self.tipo(valor)
        if (self.minimo is not None and numero < self.minimo) or (self.maximo is not None and numero > self.maximo):
            raise ValueError(f"fuera de rango [{self.minimo}, {self.maximo}]")
        return numero


DEFINICIONES: dict[str, Definicion] = {d.nombre: d for d in (
    Definicion("umbral_confianza", float, 0.90, minimo=0.5, maximo=1.0),
    Definicion("asignacion_automatica_activa", bool, True),
    Definicion("dias_maximos_conciliacion", float, 15.0, minimo=1.0, maximo=180.0),
)}


@runtime_checkable
class FuenteParametros(Protocol):
    def leer(self) -> dict[str, Any]: ...


class Parametros:
    def __init__(self, fuente: FuenteParametros, ttl_s: float = 300.0, reloj: Callable[[], float] = time.monotonic,
                 defectos: dict[str, Any] | None = None) -> None:
        self._fuente = fuente
        self._ttl = ttl_s
        self._reloj = reloj
        self._valores = {n: d.defecto for n, d in DEFINICIONES.items()} | (defectos or {})
        self._leido_en: float | None = None
        self._candado = threading.Lock()

    def obtener(self, nombre: str) -> Any:
        self._refrescar()
        return self._valores[nombre]

    @property
    def umbral_confianza(self) -> float:
        return self.obtener("umbral_confianza")

    @property
    def asignacion_automatica_activa(self) -> bool:
        return self.obtener("asignacion_automatica_activa")

    @property
    def dias_maximos_conciliacion(self) -> float:
        return self.obtener("dias_maximos_conciliacion")

    def _refrescar(self) -> None:
        with self._candado:
            if self._leido_en is not None and self._reloj() - self._leido_en < self._ttl:
                return
            self._leido_en = self._reloj()
            try:
                crudos = self._fuente.leer()
            except Exception as error:
                log.warning("parametros no leidos, se conservan los vigentes error=%s", type(error).__name__)
                return
            for nombre, valor in crudos.items():
                definicion = DEFINICIONES.get(nombre)
                if definicion is None:
                    continue
                try:
                    self._valores[nombre] = definicion.validar(valor)
                except (TypeError, ValueError) as error:
                    log.warning("parametro descartado nombre=%s motivo=%s", nombre, error)


class ParametrosArchivo:
    """Fuente local: JSON {nombre: valor}; si el archivo no existe, no hay cambios sobre los valores por defecto."""

    def __init__(self, ruta) -> None:
        self._ruta = Path(ruta)

    def leer(self) -> dict[str, Any]:
        return json.loads(self._ruta.read_text(encoding="utf-8")) if self._ruta.is_file() else {}


class ParametrosFijos:
    """Fuente sin almacenamiento externo (local y pruebas)."""

    def __init__(self, valores: dict[str, Any] | None = None) -> None:
        self.valores = dict(valores or {})

    def leer(self) -> dict[str, Any]:
        return dict(self.valores)
