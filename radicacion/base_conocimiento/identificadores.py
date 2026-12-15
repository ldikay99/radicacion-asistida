"""Identificadores de BigQuery (proyecto, dataset y tabla) validados antes de llegar al SQL."""
from __future__ import annotations

import re
from dataclasses import dataclass

_PROYECTO = re.compile(r"[a-z][a-z0-9-]{4,61}[a-z0-9]")
_DATASET = re.compile(r"[A-Za-z0-9_]{1,128}")
_TABLA = re.compile(r"[A-Za-z0-9_]{1,128}")


class IdentificadorInvalido(ValueError):
    """Proyecto, dataset o tabla con un formato no permitido."""


def _validar(tipo: str, valor: object, patron: re.Pattern[str]) -> str:
    if not isinstance(valor, str) or not patron.fullmatch(valor):
        raise IdentificadorInvalido(f"{tipo} de BigQuery no válido: solo se admiten {patron.pattern}")
    return valor


def validar_proyecto(valor: object) -> str:
    return _validar("proyecto", valor, _PROYECTO)


def validar_dataset(valor: object) -> str:
    return _validar("dataset", valor, _DATASET)


def validar_tabla(valor: object) -> str:
    return _validar("tabla", valor, _TABLA)


@dataclass(frozen=True)
class TablasBigQuery:
    """Proyecto y dataset validados al construir; arma referencias a tablas también validadas."""
    proyecto: str
    dataset: str

    def __post_init__(self) -> None:
        validar_proyecto(self.proyecto)
        validar_dataset(self.dataset)

    def ref(self, tabla: str) -> str:
        """`proyecto.dataset.tabla` (para la API de inserción)."""
        return f"{self.proyecto}.{self.dataset}.{validar_tabla(tabla)}"

    def sql(self, tabla: str) -> str:
        """Referencia entre backticks para el texto de una consulta."""
        return f"`{self.ref(tabla)}`"
