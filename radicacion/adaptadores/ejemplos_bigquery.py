"""Índice de ejemplos de clasificación en BigQuery (tabla `ejemplos_clasificacion` del dataset del producto)."""
from __future__ import annotations

import threading
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from radicacion.adaptadores.ejemplos_sqlite import EjemploIndexado, EjemplosSQLite
from radicacion.base_conocimiento import tablas
from radicacion.base_conocimiento.consultas_bigquery import TOPE_BYTES_CONSULTA, EjecutorBigQuery
from radicacion.base_conocimiento.identificadores import TablasBigQuery
from radicacion.base_conocimiento.recuperacion import Candidatos
from radicacion.base_conocimiento.texto import ConsultaPreparada
from radicacion.dominio.modelos import Fragmento
from radicacion.puertos import EjemploClasificacion

TABLA = tablas.EJEMPLOS_CLASIFICACION
CON_RESPUESTA = frozenset({tablas.EJEMPLOS_RECLASIFICACION})
TABLA_LEXICO = tablas.EJEMPLOS_LEXICO
_LOTE = 500


class EjemplosBigQuery:
    """`FuenteEjemplos` sobre BigQuery. `cliente` permite inyectar un `bigquery.Client` (o uno falso)."""

    def __init__(self, proyecto: str, dataset: str, cliente: Any | None = None, *, job: str = "p2",
                 max_bytes_facturados: int = TOPE_BYTES_CONSULTA, tabla: str = TABLA) -> None:
        self._tabla = tabla
        self._tablas = TablasBigQuery(proyecto, dataset)
        self._bq = EjecutorBigQuery(proyecto, job, cliente, max_bytes_facturados=max_bytes_facturados)
        self._memoria: EjemplosSQLite | None = None
        self._lexico: frozenset[str] | None = None
        self._lock = threading.Lock()

    def ids(self) -> set[str]:
        filas = self._bq.consultar(f"SELECT DISTINCT ejemplo_id FROM {self._tablas.sql(self._tabla)}",  # nosec B608 - tabla validada
                                   [], "ejemplos_ids")
        return {f["ejemplo_id"] for f in filas}

    def modelo_guardado(self) -> str | None:
        filas = self._bq.consultar(
            f"SELECT modelo_vector FROM {self._tablas.sql(self._tabla)} "  # nosec B608 - tabla validada
            "ORDER BY cargado_en DESC LIMIT 1", [], "ejemplos_modelo")
        return filas[0]["modelo_vector"] if filas else None

    def guardar(self, ejemplos: Sequence[EjemploIndexado], vectores: Sequence[Sequence[float]], modelo: str) -> None:
        if len(ejemplos) != len(vectores):
            raise ValueError("cada ejemplo necesita su vector")
        previo = self.modelo_guardado()
        if previo is not None and previo != modelo:
            raise ValueError("la tabla tiene vectores de otro modelo: vacíela antes de cargar con un modelo nuevo")
        momento = datetime.now(UTC).isoformat()
        filas = [{"ejemplo_id": e.id, "texto": e.texto, "tipo_gestion": e.tipo_gestion, "subtipo": e.subtipo,
                  "tipo_remitente": e.tipo_remitente, "fecha_radicacion": e.fecha, "vector": [float(x) for x in v],
                  "modelo_vector": modelo, "cargado_en": momento} for e, v in zip(ejemplos, vectores, strict=True)]
        if self._tabla in CON_RESPUESTA:
            for f, e in zip(filas, ejemplos, strict=True):
                f["respuesta"] = e.respuesta
        for inicio in range(0, len(filas), _LOTE):
            lote = filas[inicio:inicio + _LOTE]
            self._bq.insertar(self._tablas.ref(self._tabla), lote, [f"{f['ejemplo_id']}:{momento}" for f in lote])
        with self._lock:
            self._memoria = None

    def guardar_lexico(self, palabras: Iterable[str]) -> None:
        momento = datetime.now(UTC).isoformat()
        filas = [{"palabra": p, "cargado_en": momento} for p in sorted(set(palabras)) if p]
        for inicio in range(0, len(filas), _LOTE):
            lote = filas[inicio:inicio + _LOTE]
            self._bq.insertar(self._tablas.ref(TABLA_LEXICO), lote, [f"lexico:{f['palabra']}" for f in lote])
        with self._lock:
            self._lexico = None

    def lexico(self) -> frozenset[str]:
        with self._lock:
            if self._lexico is None:
                sql = f"SELECT DISTINCT palabra FROM {self._tablas.sql(TABLA_LEXICO)}"  # nosec B608 - tabla validada
                filas = self._bq.consultar(sql, [], "ejemplos_lexico")
                self._lexico = frozenset(f["palabra"] for f in filas)
            return self._lexico

    def _indice(self) -> EjemplosSQLite:
        with self._lock:
            if self._memoria is None:
                filas = self._bq.consultar(
                    "SELECT ejemplo_id, texto, tipo_gestion, subtipo, tipo_remitente, "
                    "CAST(fecha_radicacion AS STRING) AS fecha, vector, modelo_vector"
                    + (", respuesta " if self._tabla in CON_RESPUESTA else " ") +
                    f"FROM {self._tablas.sql(self._tabla)} "  # nosec B608 - tabla validada
                    "QUALIFY ROW_NUMBER() OVER (PARTITION BY ejemplo_id ORDER BY cargado_en DESC) = 1",
                    [], "ejemplos_indice")
                memoria = EjemplosSQLite(":memory:")
                if filas:
                    modelo = filas[0]["modelo_vector"]
                    vigentes = [f for f in filas if f["modelo_vector"] == modelo]
                    memoria.guardar([EjemploIndexado(f["ejemplo_id"], f["texto"], f["tipo_gestion"], f["subtipo"],
                                                     f["tipo_remitente"], f["fecha"], f.get("respuesta"))
                                     for f in vigentes],
                                    [list(f["vector"]) for f in vigentes], modelo)
                self._memoria = memoria
            return self._memoria

    def modelo_vectores(self) -> str | None:
        return self._indice().modelo_vectores()

    def etiquetas(self, ids: Sequence[str]) -> dict[str, EjemploClasificacion]:
        return self._indice().etiquetas(ids)

    def candidatos(self, solicitud_id: str, consulta: ConsultaPreparada, vector: list[float],
                   limite: int, similitud_minima: float) -> Candidatos:
        return self._indice().candidatos(solicitud_id, consulta, vector, limite, similitud_minima)

    def por_ids(self, solicitud_id: str, ids: Sequence[str]) -> dict[str, Fragmento]:
        return self._indice().por_ids(solicitud_id, ids)

    def primeros(self, solicitud_id: str, limite: int) -> list[Fragmento]:
        return []
