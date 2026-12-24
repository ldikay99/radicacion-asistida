"""Ejecución de consultas de BigQuery compartida por los adaptadores (base de conocimiento, auditoría y parámetros)."""
from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Iterator, Sequence
from typing import Any

from radicacion.transversal.observabilidad import fase_actual
from radicacion.transversal.resiliencia import reintentar

log = logging.getLogger(__name__)

TOPE_BYTES_CONSULTA = 1024**3
TIEMPO_MAXIMO_CONSULTA_S = 300.0
# BigQuery rechaza con 400 un envío de más de 10 MB.
MAX_BYTES_ENVIO = 5 * 1024**2
MAX_FILAS_ENVIO = 500
JOBS = frozenset({"p1", "p2", "carga"})
_ETIQUETA = re.compile(r"[a-z][a-z0-9_-]{0,62}")
_SOLO_CONSULTA = re.compile(r"\s*(?:SELECT|WITH)\b", re.IGNORECASE)


# BigQuery rechaza dos escrituras simultáneas en la misma tabla: dentro del proceso van en fila.
_TABLA = re.compile(r"`([^`]+)`")
_filas: dict[str, threading.Lock] = {}
_candado_filas = threading.Lock()
CONFLICTOS = ("could not serialize access", "concurrent update")
INTENTOS_ESCRITURA = 4


def _fila(sql: str) -> threading.Lock:
    tabla = _TABLA.search(sql)
    with _candado_filas:
        return _filas.setdefault(tabla.group(1) if tabla else "", threading.Lock())


def es_conflicto(error: BaseException) -> bool:
    mensaje = str(error).casefold()
    return any(c in mensaje for c in CONFLICTOS)


# Solo motivos conocidos: el mensaje completo de BigQuery puede citar datos de la solicitud.
_MOTIVOS = (("without a filter over column", "falta_filtro_de_particion"), ("access denied", "sin_permiso"),
            ("not found", "no_existe"), ("unrecognized name", "columna_no_existe"), ("syntax error", "sql_no_valido"),
            ("bytes billed", "tope_de_bytes"), ("quota", "cuota_agotada"), *((c, "escritura_simultanea") for c in CONFLICTOS))


def motivo_error(error: BaseException) -> str:
    mensaje = str(error).casefold()
    return next((m for texto, m in _MOTIVOS if texto in mensaje), type(error).__name__)


class EscrituraNoPermitida(RuntimeError):
    """Un cliente de solo lectura recibió algo que no es una única consulta SELECT."""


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
                 max_bytes_facturados: int = TOPE_BYTES_CONSULTA, solo_lectura: bool = False,
                 tiempo_maximo_s: float = TIEMPO_MAXIMO_CONSULTA_S) -> None:
        if job not in JOBS:
            raise ValueError("job debe ser p1, p2 o carga")
        if max_bytes_facturados <= 0:
            raise ValueError("el tope de bytes facturables debe ser positivo")
        if tiempo_maximo_s <= 0:
            raise ValueError("el tiempo máximo de la consulta debe ser positivo")
        self.proyecto = proyecto
        self.job = job
        self.max_bytes_facturados = max_bytes_facturados
        self.solo_lectura = solo_lectura
        self.tiempo_maximo_s = tiempo_maximo_s
        self._cliente = cliente

    @property
    def cliente(self) -> Any:
        if self._cliente is None:
            self._cliente = bigquery().Client(project=self.proyecto)
        return self._cliente

    def etiquetas(self, consulta: str) -> dict[str, str]:
        return {"job": self.job, "fase": _etiqueta(fase_actual()), "consulta": _etiqueta(consulta)}

    def configuracion(self, parametros: Sequence[Any], consulta: str) -> Any:
        config = bigquery().QueryJobConfig(query_parameters=list(parametros),
                                           maximum_bytes_billed=self.max_bytes_facturados,
                                           labels=self.etiquetas(consulta))
        config.job_timeout_ms = round(self.tiempo_maximo_s * 1000)
        return config

    def _exigir_consulta(self, sql: str, consulta: str) -> None:
        if self.solo_lectura and (not _SOLO_CONSULTA.match(sql) or ";" in sql):
            raise EscrituraNoPermitida(f"consulta {consulta}: el cliente de solo lectura solo admite un SELECT")

    def consultar(self, sql: str, parametros: Sequence[Any], consulta: str) -> list[Any]:
        self._exigir_consulta(sql, consulta)
        try:
            return list(self.cliente.query(sql, job_config=self.configuracion(parametros, consulta)).result())
        except Exception as error:
            self._anotar(error, sql, consulta)
            raise

    def _anotar(self, error: Exception, sql: str, consulta: str) -> None:
        tabla = _TABLA.search(sql)
        log.error("bigquery rechazó consulta=%s tabla=%s motivo=%s error=%s", consulta,
                  tabla.group(1).rsplit(".", 1)[-1] if tabla else "", motivo_error(error), type(error).__name__)

    def estimar(self, sql: str, parametros: Sequence[Any], consulta: str) -> int:
        self._exigir_consulta(sql, consulta)
        config = self.configuracion(parametros, consulta)
        config.dry_run = True
        config.use_query_cache = False
        return int(self.cliente.query(sql, job_config=config).total_bytes_processed or 0)

    def _exigir_escritura(self, operacion: str) -> None:
        if self.solo_lectura:
            raise EscrituraNoPermitida(f"{operacion}: el cliente es de solo lectura")

    def modificar(self, sql: str, parametros: Sequence[Any], consulta: str, *, reintentar_conflicto: bool = True) -> int:
        """Un conflicto con otra escritura no aplica nada: se repite."""
        self._exigir_escritura(f"consulta {consulta}")

        def escribir() -> int:
            with _fila(sql):
                trabajo = self.cliente.query(sql, job_config=self.configuracion(parametros, consulta))
                trabajo.result()
                return int(getattr(trabajo, "num_dml_affected_rows", 0) or 0)
        try:
            return reintentar(escribir, INTENTOS_ESCRITURA if reintentar_conflicto else 1, 1.0, si=es_conflicto)
        except Exception as error:
            if reintentar_conflicto or not es_conflicto(error):
                self._anotar(error, sql, consulta)
            raise

    def insertar(self, tabla: str, filas: list[dict[str, Any]], ids_fila: list[str]) -> None:
        """Inserción por streaming (`tabla` como `proyecto.dataset.tabla`)."""
        self._exigir_escritura("inserción")
        if not filas:
            return
        for parte in _partes(filas):
            errores = self.cliente.insert_rows_json(tabla, filas[parte], row_ids=ids_fila[parte])
            if errores:
                raise RuntimeError(f"BigQuery rechazó {len(errores)} filas en {tabla.rsplit('.', 1)[-1]}")


def _partes(filas: Sequence[dict[str, Any]]) -> Iterator[slice]:
    inicio = bytes_parte = 0
    for i, fila in enumerate(filas):
        tamano = len(json.dumps(fila))
        if i > inicio and (bytes_parte + tamano > MAX_BYTES_ENVIO or i - inicio >= MAX_FILAS_ENVIO):
            yield slice(inicio, i)
            inicio, bytes_parte = i, 0
        bytes_parte += tamano
    yield slice(inicio, len(filas))


def escalar(nombre: str, tipo: str, valor: Any) -> Any:
    return bigquery().ScalarQueryParameter(nombre, tipo, valor)


def arreglo(nombre: str, tipo: str, valores: Sequence[Any]) -> Any:
    return bigquery().ArrayQueryParameter(nombre, tipo, list(valores))
