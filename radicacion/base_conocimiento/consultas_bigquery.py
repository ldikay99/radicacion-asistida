"""Ejecución de consultas de BigQuery compartida por los adaptadores (base de conocimiento, auditoría y parámetros)."""
from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from radicacion.transversal.observabilidad import fase_actual

TOPE_BYTES_CONSULTA = 1024**3
JOBS = frozenset({"p1", "p2", "carga"})
_ETIQUETA = re.compile(r"[a-z][a-z0-9_-]{0,62}")


def bigquery() -> Any:
    """Import perezoso de la librería oficial."""
    from google.cloud import bigquery as modulo

    return modulo


def _etiqueta(valor: str) -> str:
    if not _ETIQUETA.fullmatch(valor):
        raise ValueError(f"etiqueta de BigQuery no válida: {valor!r}")
    return valor


class EjecutorBigQuery:
    """Cliente de BigQuery de un job, con el tope de bytes y las etiquetas aplicados a cada consulta."""

    def __init__(self, proyecto: str, job: str, cliente: Any | None = None, *,
                 max_bytes_facturados: int = TOPE_BYTES_CONSULTA) -> None:
        if job not in JOBS:
            raise ValueError("job debe ser p1, p2 o carga")
        if max_bytes_facturados <= 0:
            raise ValueError("el tope de bytes facturables debe ser positivo")
        self.proyecto = proyecto
        self.job = job
        self.max_bytes_facturados = max_bytes_facturados
        self._cliente = cliente

    @property
    def cliente(self) -> Any:
        if self._cliente is None:
            self._cliente = bigquery().Client(project=self.proyecto)
        return self._cliente

    def etiquetas(self, consulta: str) -> dict[str, str]:
        return {"job": self.job, "fase": _etiqueta(fase_actual()), "consulta": _etiqueta(consulta)}

    def configuracion(self, parametros: Sequence[Any], consulta: str) -> Any:
        return bigquery().QueryJobConfig(query_parameters=list(parametros),
                                         maximum_bytes_billed=self.max_bytes_facturados,
                                         labels=self.etiquetas(consulta))

    def consultar(self, sql: str, parametros: Sequence[Any], consulta: str) -> list[Any]:
        return list(self.cliente.query(sql, job_config=self.configuracion(parametros, consulta)).result())

    def modificar(self, sql: str, parametros: Sequence[Any], consulta: str) -> int:
        """Ejecuta una sentencia DML y devuelve las filas afectadas."""
        trabajo = self.cliente.query(sql, job_config=self.configuracion(parametros, consulta))
        trabajo.result()
        return int(getattr(trabajo, "num_dml_affected_rows", 0) or 0)

    def insertar(self, tabla: str, filas: list[dict[str, Any]], ids_fila: list[str]) -> None:
        """Inserción por streaming (`tabla` como `proyecto.dataset.tabla`)."""
        if not filas:
            return
        errores = self.cliente.insert_rows_json(tabla, filas, row_ids=ids_fila)
        if errores:
            raise RuntimeError(f"BigQuery rechazó {len(errores)} filas en {tabla.rsplit('.', 1)[-1]}")


def escalar(nombre: str, tipo: str, valor: Any) -> Any:
    return bigquery().ScalarQueryParameter(nombre, tipo, valor)


def arreglo(nombre: str, tipo: str, valores: Sequence[Any]) -> Any:
    return bigquery().ArrayQueryParameter(nombre, tipo, list(valores))
