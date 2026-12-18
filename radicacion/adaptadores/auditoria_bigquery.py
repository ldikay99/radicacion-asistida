"""Historial de decisiones en BigQuery (tabla `eventos_auditoria`, solo inserción)."""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import date, datetime, timedelta
from typing import Any

from radicacion.base_conocimiento import tablas
from radicacion.base_conocimiento.consultas_bigquery import TOPE_BYTES_CONSULTA, EjecutorBigQuery, escalar
from radicacion.base_conocimiento.identificadores import TablasBigQuery
from radicacion.dominio.modelos import EventoAuditoria
from radicacion.transversal.auditoria import preparar_evento

TABLA = tablas.EVENTOS_AUDITORIA


def _canonico(evento: dict[str, Any]) -> bytes:
    return json.dumps(evento, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


def momento_canonico(valor: str | datetime) -> str:
    momento = valor if isinstance(valor, datetime) else datetime.fromisoformat(valor)
    return momento.isoformat(timespec="microseconds")


def sellar(llave: bytes, evento: dict[str, Any]) -> str:
    return hmac.new(llave, _canonico(evento), hashlib.sha256).hexdigest()


class AuditoriaBigQuery:
    """Implementa `RegistroAuditoria`. `job` (p1 o p2) etiqueta las consultas."""

    def __init__(self, proyecto: str, dataset: str, llave: bytes, cliente=None, ventana_dias: int = 400, *,
                 job: str, max_bytes_facturados: int = TOPE_BYTES_CONSULTA) -> None:
        if len(llave) < 32:
            raise ValueError("la llave de auditoría debe tener al menos 32 bytes")
        self._tabla = TablasBigQuery(proyecto, dataset).ref(TABLA)
        self._bq = EjecutorBigQuery(proyecto, job, cliente, max_bytes_facturados=max_bytes_facturados)
        self._llave = llave
        self._ventana = ventana_dias

    def registrar(self, evento: EventoAuditoria) -> None:
        datos = preparar_evento(evento)
        datos["momento"] = momento_canonico(datos["momento"])
        fila = {
            "evento_id": datos["id"], "solicitud_id": datos["solicitud_id"], "fecha_evento": datos["momento"][:10],
            "etapa": datos["etapa"], "accion": datos["accion"], "actor": datos["actor"], "momento": datos["momento"],
            "detalle": json.dumps(datos["detalle"], ensure_ascii=False, default=str), "sello": sellar(self._llave, datos),
        }
        self._bq.insertar(self._tabla, [fila], [datos["id"]])

    def eventos(self, solicitud_id: str) -> list[EventoAuditoria]:
        return [EventoAuditoria.model_validate(e) for e, _ in self._leer(solicitud_id)]

    def verificar_integridad(self, solicitud_id: str) -> bool:
        return all(hmac.compare_digest(sellar(self._llave, e), sello) for e, sello in self._leer(solicitud_id))

    def verificar_rango(self, desde: date, hasta: date, max_alterados: int = 100) -> dict[str, Any]:
        """Verifica el sello de todos los eventos con `fecha_evento` entre `desde` y `hasta` (inclusive)."""
        if hasta < desde:
            raise ValueError("el rango de fechas está invertido")
        consulta = (f"{_COLUMNAS} FROM `{self._tabla}` WHERE fecha_evento BETWEEN @desde AND @hasta")  # nosec B608 - identificador validado en __init__; valores parametrizados
        filas = self._bq.consultar(consulta, [escalar("desde", "DATE", desde), escalar("hasta", "DATE", hasta)],
                                   "auditoria_rango")
        total, alterados = 0, []
        for evento, sello in map(_evento_de_fila, filas):
            total += 1
            if not hmac.compare_digest(sellar(self._llave, evento), sello) and len(alterados) < max_alterados:
                alterados.append(evento["id"])
        return {"integra": not alterados, "eventos": total, "alterados": alterados,
                "desde": desde.isoformat(), "hasta": hasta.isoformat()}

    def _leer(self, solicitud_id: str) -> list[tuple[dict[str, Any], str]]:
        consulta = (f"{_COLUMNAS} FROM `{self._tabla}` WHERE fecha_evento >= @desde AND solicitud_id = @solicitud "
                    "ORDER BY momento")  # nosec B608 - identificador validado en __init__; valores parametrizados
        parametros = [escalar("desde", "DATE", date.today() - timedelta(days=self._ventana)),
                      escalar("solicitud", "STRING", solicitud_id)]
        return [_evento_de_fila(f) for f in self._bq.consultar(consulta, parametros, "auditoria")]


_COLUMNAS = "SELECT evento_id, solicitud_id, etapa, accion, actor, momento, TO_JSON_STRING(detalle) AS detalle, sello"


def _evento_de_fila(f) -> tuple[dict[str, Any], str]:
    evento = {"id": f["evento_id"], "solicitud_id": f["solicitud_id"], "etapa": f["etapa"], "accion": f["accion"],
              "actor": f["actor"], "momento": momento_canonico(f["momento"]), "detalle": json.loads(f["detalle"] or "{}")}
    return evento, f["sello"]
