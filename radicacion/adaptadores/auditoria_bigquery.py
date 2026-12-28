"""Historial de decisiones en BigQuery (tabla `eventos_auditoria`, solo inserción)."""
from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta, timezone
from typing import Any

from radicacion.base_conocimiento import tablas
from radicacion.base_conocimiento.consultas_bigquery import TOPE_BYTES_CONSULTA, EjecutorBigQuery, arreglo, escalar
from radicacion.base_conocimiento.identificadores import TablasBigQuery
from radicacion.dominio.modelos import EventoAuditoria
from radicacion.transversal.auditoria import preparar_evento

TABLA = tablas.EVENTOS_AUDITORIA
LARGO_MINIMO_LLAVE = 32
MAX_LISTADOS = 1000


def _canonico(evento: dict[str, Any]) -> bytes:
    return json.dumps(evento, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


def momento_canonico(valor: str | datetime) -> str:
    momento = valor if isinstance(valor, datetime) else datetime.fromisoformat(valor)
    # BigQuery devuelve el instante en UTC: el sello se calcula sobre esa misma forma.
    momento = momento.replace(tzinfo=timezone.utc) if momento.tzinfo is None else momento.astimezone(timezone.utc)
    return momento.isoformat(timespec="microseconds")


def sellar(llave: bytes, evento: dict[str, Any]) -> str:
    return hmac.new(llave, _canonico(evento), hashlib.sha256).hexdigest()


class AuditoriaBigQuery:
    """Implementa `RegistroAuditoria`. `job` (p1 o p2) etiqueta las consultas."""

    def __init__(self, proyecto: str, dataset: str, llave: bytes, cliente=None, ventana_dias: int = 400, *,
                 job: str, max_bytes_facturados: int = TOPE_BYTES_CONSULTA,
                 llaves_anteriores: Sequence[bytes] = ()) -> None:
        if any(len(k) < LARGO_MINIMO_LLAVE for k in (llave, *llaves_anteriores)):
            raise ValueError("la llave de auditoría debe tener al menos 32 bytes")
        self._tablas = TablasBigQuery(proyecto, dataset)
        self._tabla = self._tablas.ref(TABLA)
        self._bq = EjecutorBigQuery(proyecto, job, cliente, max_bytes_facturados=max_bytes_facturados)
        self._llave = llave
        self._llaves = (llave, *llaves_anteriores)
        self._ventana = ventana_dias
        self.al_registrar: Callable[[str], None] | None = None

    def registrar(self, evento: EventoAuditoria) -> None:
        datos = preparar_evento(evento)
        datos["momento"] = momento_canonico(datos["momento"])
        fila = {
            "evento_id": datos["id"], "solicitud_id": datos["solicitud_id"], "fecha_evento": datos["momento"][:10],
            "etapa": datos["etapa"], "accion": datos["accion"], "actor": datos["actor"], "momento": datos["momento"],
            "detalle": json.dumps(datos["detalle"], ensure_ascii=False, default=str), "sello": sellar(self._llave, datos),
        }
        self._bq.insertar(self._tabla, [fila], [datos["id"]])
        if self.al_registrar is not None:
            self.al_registrar(datos["solicitud_id"])

    def eventos(self, solicitud_id: str) -> list[EventoAuditoria]:
        return [EventoAuditoria.model_validate(e) for e, _ in self._leer(solicitud_id)]

    def eventos_de(self, solicitudes: Sequence[str]) -> dict[str, list[EventoAuditoria]]:
        salida: dict[str, list[EventoAuditoria]] = {i: [] for i in solicitudes}
        for e, _ in self._leer(solicitudes):
            salida[e["solicitud_id"]].append(EventoAuditoria.model_validate(e))
        return salida

    def verificar_integridad(self, solicitud_id: str) -> bool:
        return all(self._sello_valido(e, sello) for e, sello in self._leer(solicitud_id))

    def verificar_rango(self, desde: date, hasta: date, max_alterados: int = 100) -> dict[str, Any]:
        """Verifica el sello de todos los eventos con `fecha_evento` entre `desde` y `hasta` (inclusive)."""
        if hasta < desde:
            raise ValueError("el rango de fechas está invertido")
        consulta = (f"{_COLUMNAS} FROM `{self._tabla}` WHERE fecha_evento BETWEEN @desde AND @hasta")  # nosec B608 - identificador validado en __init__; valores parametrizados
        filas = self._bq.consultar(consulta, [escalar("desde", "DATE", desde), escalar("hasta", "DATE", hasta)],
                                   "auditoria_rango")
        total = 0
        alterados: list[str] = []
        repetidos: list[str] = []
        fuera_de_fecha: list[str] = []
        vistos: set[tuple[str, str]] = set()
        for evento, sello, fecha in map(_evento_de_fila, filas):
            total += 1
            if not self._sello_valido(evento, sello):
                destino = alterados
            elif (evento["id"], sello) in vistos:
                destino = repetidos
            elif fecha != evento["momento"][:10]:
                destino = fuera_de_fecha
            else:
                destino = None
            vistos.add((evento["id"], sello))
            if destino is not None and len(destino) < max_alterados:
                destino.append(evento["id"])
        return {"integra": not alterados and not fuera_de_fecha, "eventos": total, "alterados": alterados,
                "repetidos": repetidos, "fuera_de_fecha": fuera_de_fecha,
                "desde": desde.isoformat(), "hasta": hasta.isoformat()}

    def verificar_contra_resguardo(self, dataset_resguardo: str, instantanea: date, desde: date, hasta: date,
                                   max_faltantes: int = 100) -> dict[str, Any]:
        if hasta < desde:
            raise ValueError("el rango de fechas está invertido")
        if not 1 <= max_faltantes <= MAX_LISTADOS:
            raise ValueError(f"max_faltantes debe estar entre 1 y {MAX_LISTADOS}")
        copia = f"{TABLA}_{instantanea:%Y%m%d}"
        resguardo = TablasBigQuery(self._tablas.proyecto, dataset_resguardo).sql(copia)
        consulta = (
            "SELECT COUNT(*) AS comparados, COUNTIF(a.evento_id IS NULL) AS faltantes, "  # nosec B608 - identificadores validados; tope entero acotado; valores parametrizados
            f"ARRAY_AGG(IF(a.evento_id IS NULL, r.evento_id, NULL) IGNORE NULLS ORDER BY r.evento_id LIMIT {int(max_faltantes)}) AS ids "
            f"FROM {resguardo} AS r LEFT JOIN (SELECT DISTINCT evento_id, sello FROM `{self._tabla}` "
            "WHERE fecha_evento BETWEEN @desde AND @hasta) AS a ON a.evento_id = r.evento_id AND a.sello = r.sello "
            "WHERE r.fecha_evento BETWEEN @desde AND @hasta")
        filas = self._bq.consultar(consulta, [escalar("desde", "DATE", desde), escalar("hasta", "DATE", hasta)],
                                   "auditoria_resguardo")
        fila = filas[0] if filas else {"comparados": 0, "faltantes": 0, "ids": []}
        faltantes = int(fila["faltantes"] or 0)
        return {"integra": faltantes == 0, "instantanea": copia, "comparados": int(fila["comparados"] or 0),
                "faltantes": faltantes, "eventos_faltantes": list(fila["ids"] or [])}

    def _sello_valido(self, evento: dict[str, Any], sello: Any) -> bool:
        if not isinstance(sello, str):
            return False
        recibido = sello.encode("utf-8")
        return any(hmac.compare_digest(sellar(llave, evento).encode("ascii"), recibido) for llave in self._llaves)

    def _leer(self, solicitud: str | Sequence[str]) -> list[tuple[dict[str, Any], str]]:
        una = isinstance(solicitud, str)
        filtro = "solicitud_id = @solicitud" if una else "solicitud_id IN UNNEST(@solicitudes)"
        consulta = (f"{_COLUMNAS} FROM `{self._tabla}` WHERE fecha_evento >= @desde AND {filtro} "
                    "ORDER BY momento")  # nosec B608 - identificador validado en __init__; valores parametrizados
        parametros = [escalar("desde", "DATE", date.today() - timedelta(days=self._ventana)),
                      escalar("solicitud", "STRING", solicitud) if una else
                      arreglo("solicitudes", "STRING", solicitud)]
        unicos: dict[tuple[str, Any], tuple[dict[str, Any], str]] = {}
        for evento, sello, _ in map(_evento_de_fila, self._bq.consultar(consulta, parametros, "auditoria")):
            # Una copia exacta de un evento (mismo id y sello) cuenta una sola vez.
            unicos.setdefault((evento["id"], sello), (evento, sello))
        return list(unicos.values())


_COLUMNAS = ("SELECT evento_id, solicitud_id, fecha_evento, etapa, accion, actor, momento, "
             "TO_JSON_STRING(detalle) AS detalle, sello")


def _evento_de_fila(f) -> tuple[dict[str, Any], str, str]:
    evento = {"id": f["evento_id"], "solicitud_id": f["solicitud_id"], "etapa": f["etapa"], "accion": f["accion"],
              "actor": f["actor"], "momento": momento_canonico(f["momento"]), "detalle": json.loads(f["detalle"] or "{}")}
    return evento, f["sello"], str(f["fecha_evento"])[:10]
