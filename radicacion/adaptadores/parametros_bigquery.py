from __future__ import annotations

import json
from typing import Any

from radicacion.base_conocimiento import tablas
from radicacion.base_conocimiento.consultas_bigquery import TOPE_BYTES_CONSULTA, EjecutorBigQuery
from radicacion.base_conocimiento.identificadores import TablasBigQuery

TABLA = tablas.PARAMETROS_NEGOCIO


class ParametrosBigQuery:
    """Implementa `FuenteParametros`: devuelve el valor vigente más reciente de cada parámetro."""

    def __init__(self, proyecto: str, dataset: str, cliente=None, *, job: str,
                 max_bytes_facturados: int = TOPE_BYTES_CONSULTA) -> None:
        self._tabla = TablasBigQuery(proyecto, dataset).sql(TABLA)
        self._bq = EjecutorBigQuery(proyecto, job, cliente, max_bytes_facturados=max_bytes_facturados)

    def leer(self) -> dict[str, Any]:
        consulta = (f"SELECT nombre, TO_JSON_STRING(valor) AS valor FROM {self._tabla} "  # nosec B608 - identificador validado en __init__; sin valores interpolados
                    "WHERE vigente_desde <= CURRENT_TIMESTAMP() "
                    "QUALIFY ROW_NUMBER() OVER (PARTITION BY nombre ORDER BY vigente_desde DESC) = 1")
        return {f["nombre"]: json.loads(f["valor"]) for f in self._bq.consultar(consulta, [], "parametros")}
