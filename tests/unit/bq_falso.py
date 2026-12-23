from __future__ import annotations

import sys
import types
from datetime import date
from types import SimpleNamespace
from typing import Any

from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
from radicacion.base_conocimiento.texto import compactar, palabras
from radicacion.dominio.modelos import Caso

FECHA = date(2026, 12, 1)


class Escalar:
    def __init__(self, name: str, type_: str, value: Any) -> None:
        self.name, self.type_, self.value = name, type_, value


class Arreglo:
    def __init__(self, name: str, array_type: str, values: list[Any]) -> None:
        self.name, self.array_type, self.values = name, array_type, values


class ConfigConsulta:
    def __init__(self, query_parameters: list[Any] | None = None, maximum_bytes_billed: int | None = None,
                 labels: dict[str, str] | None = None) -> None:
        self.query_parameters = query_parameters or []
        self.maximum_bytes_billed = maximum_bytes_billed
        self.labels = labels or {}


def instalar_modulo(monkeypatch) -> None:
    """Reemplaza `google.cloud.bigquery` por el módulo falso; crear un cliente real falla."""
    bigquery = types.ModuleType("google.cloud.bigquery")
    bigquery.ScalarQueryParameter = Escalar
    bigquery.ArrayQueryParameter = Arreglo
    bigquery.QueryJobConfig = ConfigConsulta

    def _cliente_real(**_: Any) -> None:
        raise AssertionError("no debe crearse un cliente real en pruebas")

    bigquery.Client = _cliente_real
    cloud = types.ModuleType("google.cloud")
    cloud.bigquery = bigquery
    google = types.ModuleType("google")
    google.cloud = cloud
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.cloud", cloud)
    monkeypatch.setitem(sys.modules, "google.cloud.bigquery", bigquery)


def parametros(config: ConfigConsulta) -> dict[str, Any]:
    return {p.name: (p.values if isinstance(p, Arreglo) else p.value) for p in config.query_parameters}


class BigQueryRespaldado:
    def __init__(self, kb: BaseConocimientoSQLite, embeddings) -> None:
        self.kb = kb
        self.embeddings = embeddings
        self.consultas: list[tuple[str, ConfigConsulta]] = []

    def query(self, sql: str, job_config: ConfigConsulta) -> SimpleNamespace:
        self.consultas.append((sql, job_config))
        p = parametros(job_config)
        afectadas = 0
        if sql.lstrip().startswith(("MERGE", "UPDATE")) and ".casos`" in sql:
            caso = Caso.model_validate_json(p["datos"])
            if "version_esperada" in p:
                afectadas = int(self.kb.actualizar_caso(caso, p["version_esperada"]))
            else:
                self.kb.guardar_caso(caso)
                afectadas = 1
            filas: list[dict[str, Any]] = []
        elif "AS fragmentos" in sql:
            filas = [self._contenido(p["solicitud_id"], "TO_JSON_STRING(datos) FROM" in sql)]
        elif ".casos`" in sql and "TO_JSON_STRING(datos)" in sql:
            caso = self.kb.obtener_caso(p["solicitud_id"])
            filas = [{"datos": caso.model_dump_json()}] if caso else []
        elif ".solicitudes`" in sql and "TO_JSON_STRING(datos)" in sql:
            solicitud = self.kb.obtener_solicitud(p["solicitud_id"])
            filas = [{"datos": solicitud.model_dump_json()}] if solicitud else []
        elif sql.startswith("SELECT fecha_recepcion"):
            filas = [{"fecha_recepcion": FECHA}] if self.kb.obtener_solicitud(p["solicitud_id"]) else []
        elif ".cola_analisis`" in sql:
            filas = [{"solicitud_id": x.solicitud_id, "fecha_recepcion": FECHA, "lectura_version": x.lectura_version}
                     for x in self.kb.solicitudes_por_analizar(p["limite"])]
        else:
            raise AssertionError(f"consulta no prevista en el doble: {sql[:80]}")
        return SimpleNamespace(result=lambda: filas, num_dml_affected_rows=afectadas)

    def insert_rows_json(self, *_: Any, **__: Any) -> list:
        return []

    def _contenido(self, solicitud_id: str, con_solicitud: bool) -> dict[str, Any]:
        solicitud = self.kb.obtener_solicitud(solicitud_id)
        fragmentos = self.kb.fragmentos(solicitud_id)
        vectores = self.embeddings.vectorizar([f.texto for f in fragmentos])
        return {
            "solicitud": solicitud.model_dump_json() if con_solicitud and solicitud else None,
            "fragmentos": [{**f.model_dump(mode="json"), "fragmento_id": f.id, "texto_compacto": compactar(f.texto),
                            "palabras": palabras(f.texto, limite=400), "vector": v,
                            "modelo_vector": self.embeddings.modelo,
                            "insertado_en": "2026-12-01T08:00:00+00:00"}
                           for f, v in zip(fragmentos, vectores, strict=True)],
            "datos": [{"campo": d.campo, "valor": d.valor, "fragmento_id": d.evidencia.fragmento_id,
                       "documento_nombre": d.evidencia.documento_nombre, "pagina": d.evidencia.pagina,
                       "cita": d.evidencia.cita, "primero": f"2026-12-01T08:00:{i:02d}+00:00"}
                      for i, d in enumerate(self.kb.datos(solicitud_id))],
            "lecturas": int(self.kb.lectura_completa(solicitud_id)),
        }
