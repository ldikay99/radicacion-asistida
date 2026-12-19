from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from radicacion.base_conocimiento.consultas_bigquery import TOPE_BYTES_CONSULTA, EjecutorBigQuery, arreglo, escalar
from radicacion.base_conocimiento.identificadores import TablasBigQuery

TIPO_DOCUMENTO_NIT = 10
CANAL_MAIL = 1


@dataclass(frozen=True)
class RadicadoHistorico:
    id_radicado: str
    fecha: str | None
    tipo_solicitud: int | None
    tipo_remitente: int | None
    descripcion: str
    nombres: tuple[str, ...]


class HistoricoSGDEA:
    """Consultas de solo lectura sobre las tablas `public_medicina_laboral*` de la réplica."""

    def __init__(self, proyecto: str, dataset: str, cliente: Any | None = None, *,
                 max_bytes_facturados: int = TOPE_BYTES_CONSULTA, proyecto_consultas: str | None = None) -> None:
        self._tablas = TablasBigQuery(proyecto, dataset)
        self._bq = EjecutorBigQuery(proyecto_consultas or proyecto, "carga", cliente,
                                    max_bytes_facturados=max_bytes_facturados, solo_lectura=True)

    def _t(self, tabla: str) -> str:
        return self._tablas.sql(tabla)

    def lexico_nombres(self) -> set[str]:
        """Palabras de los nombres de afectados y remitentes que son personas (sin NIT)."""
        sql = (
            "SELECT DISTINCT w FROM ("
            f"SELECT nombre FROM {self._t('public_medicina_laboral_afectado')} "  # nosec B608 - tablas validadas
            "WHERE COALESCE(tipo_documento_id, 0) <> @nit "
            f"UNION ALL SELECT nombre FROM {self._t('public_medicina_laboral_remitente')} "
            "WHERE COALESCE(tipo_documento_id, 0) <> @nit), "
            "UNNEST(REGEXP_EXTRACT_ALL(LOWER(nombre), r'[a-záéíóúñü]+')) AS w")
        return {f["w"] for f in self._bq.consultar(sql, [escalar("nit", "INT64", TIPO_DOCUMENTO_NIT)],
                                                   "historico_lexico")}

    def radicados(self, desde: date, hasta: date, excluir: Sequence[str] = (), excluir_usuarios: Sequence[int] = (),
                  canales: Sequence[int] = (CANAL_MAIL,)) -> Iterator[RadicadoHistorico]:
        """Radicados con fecha en [desde, hasta], de los canales dados, con descripción."""
        ml, sol = self._t("public_medicina_laboral"), self._t("public_medicina_laboral_solicitud")
        rem, af = self._t("public_medicina_laboral_remitente"), self._t("public_medicina_laboral_afectado")
        sql = (
            f"WITH excluidos AS (SELECT a.numero_documento FROM {ml} m JOIN {af} a ON a.id = m.afectado_id "  # nosec B608 - tablas validadas; valores parametrizados
            "WHERE m.id_radicado IN UNNEST(@excluir) AND a.numero_documento IS NOT NULL) "
            "SELECT m.id_radicado, CAST(DATE(m.fecha_radicacion) AS STRING) AS fecha, s.tipo_solicitud_id, "
            "r.tipo_remitente_id, s.descripcion, a.nombre AS nombre_afectado, a.tipo_documento_id AS tdoc_afectado, "
            "r.nombre AS nombre_remitente, r.tipo_documento_id AS tdoc_remitente "
            f"FROM {ml} m JOIN {sol} s ON s.id = m.solicitud_id JOIN {rem} r ON r.id = m.remitente_id "
            f"JOIN {af} a ON a.id = m.afectado_id "
            "WHERE m.fecha_radicacion >= @desde AND m.fecha_radicacion < @hasta "
            "AND r.canal_radicacion_id IN UNNEST(@canales) AND s.descripcion IS NOT NULL "
            "AND m.id_radicado NOT IN UNNEST(@excluir) "
            "AND COALESCE(m.usuario_creador, -1) NOT IN UNNEST(@usuarios) "
            "AND COALESCE(a.numero_documento, '') NOT IN (SELECT numero_documento FROM excluidos) "
            "ORDER BY m.fecha_radicacion, m.id_radicado")
        parametros = [escalar("desde", "TIMESTAMP", desde.isoformat()),
                      escalar("hasta", "TIMESTAMP", (hasta + timedelta(days=1)).isoformat()),
                      arreglo("canales", "INT64", list(canales)), arreglo("excluir", "STRING", list(excluir)),
                      arreglo("usuarios", "INT64", list(excluir_usuarios))]
        for f in self._bq.consultar(sql, parametros, "historico_radicados"):
            nombres = tuple(n for n, t in ((f["nombre_afectado"], f["tdoc_afectado"]),
                                           (f["nombre_remitente"], f["tdoc_remitente"]))
                            if n and t != TIPO_DOCUMENTO_NIT)
            yield RadicadoHistorico(f["id_radicado"], f["fecha"], f["tipo_solicitud_id"], f["tipo_remitente_id"],
                                    f["descripcion"] or "", nombres)
