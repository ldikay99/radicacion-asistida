from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from radicacion.adaptadores.sgdea_cliente import ErrorConfiguracion
from radicacion.base_conocimiento.consultas_bigquery import TOPE_BYTES_CONSULTA, EjecutorBigQuery, escalar
from radicacion.base_conocimiento.identificadores import TablasBigQuery
from radicacion.puertos import RadicadoExistente

# SGDEA guarda `fecha_radicacion` sin zona, en hora de Colombia; la réplica la expone como si fuera UTC.
ZONA_SGDEA = ZoneInfo("America/Bogota")
MAX_FILAS = 5
_ESTADOS_PERMANENTES = frozenset({400, 401, 403, 404})
_BLANCOS = " \t\r\n"


def hora_sgdea(momento: datetime) -> str:
    return momento.astimezone(ZONA_SGDEA).replace(tzinfo=None).isoformat(sep=" ")


class VerificacionReplicaSGDEA:
    def __init__(self, proyecto_replica: str, dataset: str, proyecto_consultas: str | None = None,
                 cliente: Any | None = None, *, max_bytes_facturados: int = TOPE_BYTES_CONSULTA) -> None:
        self._tablas = TablasBigQuery(proyecto_replica, dataset)
        self._bq = EjecutorBigQuery(proyecto_consultas or proyecto_replica, "p2", cliente,
                                    max_bytes_facturados=max_bytes_facturados, solo_lectura=True)

    def sql(self) -> str:
        ml, sol = self._tablas.sql("public_medicina_laboral"), self._tablas.sql("public_medicina_laboral_solicitud")
        return (
            "SELECT CAST(m.id AS STRING) AS id_sgdea, m.id_radicado AS numero "  # nosec B608 - tablas validadas; valores parametrizados
            f"FROM {ml} m JOIN {sol} s ON s.id = m.solicitud_id "
            "WHERE m.usuario_creador = @usuario AND m.fecha_radicacion >= @desde AND m.fecha_radicacion < @hasta "
            "AND m.id_radicado IS NOT NULL AND STARTS_WITH(LTRIM(s.descripcion, @blancos), @marca) "
            "ORDER BY m.id LIMIT @tope")

    @staticmethod
    def parametros(marca: str, usuario_creador: int, desde: datetime, hasta: datetime) -> list[Any]:
        if not marca.strip():
            raise ValueError("la marca de la solicitud no puede estar vacía")
        return [escalar("marca", "STRING", marca), escalar("usuario", "INT64", usuario_creador),
                escalar("desde", "TIMESTAMP", hora_sgdea(desde)), escalar("hasta", "TIMESTAMP", hora_sgdea(hasta)),
                escalar("blancos", "STRING", _BLANCOS), escalar("tope", "INT64", MAX_FILAS)]

    def bytes_estimados(self, marca: str, usuario_creador: int, desde: datetime, hasta: datetime) -> int:
        return self._bq.estimar(self.sql(), self.parametros(marca, usuario_creador, desde, hasta),
                                "verificacion_referencia")

    def radicados_con_marca(self, marca: str, usuario_creador: int, desde: datetime,
                            hasta: datetime) -> list[RadicadoExistente]:
        filas = self._consultar(self.sql(), self.parametros(marca, usuario_creador, desde, hasta))
        return [RadicadoExistente(numero_radicado=str(f["numero"]).strip(), id_sgdea=f["id_sgdea"])
                for f in filas if str(f["numero"] or "").strip()]

    def al_dia_desde(self, momento: datetime) -> bool:
        """La réplica ya trae radicados posteriores a `momento`: lo que no está en ella no se creó."""
        ml, sol = self._tablas.sql("public_medicina_laboral"), self._tablas.sql("public_medicina_laboral_solicitud")
        return bool(self._consultar(
            f"SELECT m.id FROM {ml} m JOIN {sol} s ON s.id = m.solicitud_id "  # nosec B608 - tablas validadas; valores parametrizados
            "WHERE m.fecha_radicacion >= @desde LIMIT 1", [escalar("desde", "TIMESTAMP", hora_sgdea(momento))]))

    def _consultar(self, sql: str, parametros: list[Any]) -> list[Any]:
        try:
            return list(self._bq.consultar(sql, parametros, "verificacion_referencia"))
        except Exception as error:
            estado = getattr(error, "code", None)
            if isinstance(estado, int) and estado in _ESTADOS_PERMANENTES:
                raise ErrorConfiguracion("verificar_en_replica", estado) from None
            raise
