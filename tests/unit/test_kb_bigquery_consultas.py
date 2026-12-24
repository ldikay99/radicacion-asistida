"""Consultas de BigQuery por caso en el análisis de P2."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from bq_falso import BigQueryRespaldado, instalar_modulo

from originales_apoyo import OriginalesPrueba
from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
from radicacion.adaptadores.formulario_local import FormularioLocal
from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from radicacion.adaptadores.ia_simulada import IASimulada
from radicacion.adaptadores.ocr_simulado import OCRSimulado
from radicacion.adaptadores.sgdea_simulado import SGDEASimulado
from radicacion.base_conocimiento.bigquery import BaseConocimientoBigQuery
from radicacion.base_conocimiento.consultas_bigquery import (
    MAX_FILAS_ENVIO,
    EjecutorBigQuery,
)
from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
from radicacion.config import Config
from radicacion.dominio.modelos import Canal, EstadoSolicitud, Solicitud
from radicacion.p1_recepcion.pipeline import ProyectoRecepcion
from radicacion.p2_analisis.pipeline import ProyectoAnalisis
from radicacion.reglas.catalogo import cargar_catalogo
from radicacion.reglas.motor import MotorReglas
from radicacion.transversal.auditoria import AuditoriaMemoria
from radicacion.transversal.observabilidad import en_fase

TOPE_CONSULTAS_CASO = 8
CUERPOS = (
    ("Buenos días. Presento controversia y apelación frente al dictamen de la junta regional de calificación.\n"
     "Afectada Laura Sintética Uno, con cédula 1012345678, siniestro 501234563.\n"
     "Empresa remitente Empresa Sintética A S.A.S., NIT 860.069.804-2."),
    ("Derecho de petición: presento queja y reclamo por inconformidad con la atención.\n"
     "Mi nombre es Pedro Sintético Tres, documento de identidad 80999888."),
)


@pytest.fixture(autouse=True)
def modulo_bigquery_falso(monkeypatch):
    instalar_modulo(monkeypatch)


def _sistema(tmp_path: Path, modo: str) -> tuple[ProyectoAnalisis, BaseConocimientoBigQuery, BigQueryRespaldado]:
    cfg = Config(dir_datos=tmp_path)
    embeddings = EmbeddingsLocal(dimension=64)
    sqlite = BaseConocimientoSQLite(":memory:", embeddings)
    p1 = ProyectoRecepcion(cfg, sqlite, OriginalesPrueba(tmp_path / "docs"), OCRSimulado(), AuditoriaMemoria())
    for cuerpo in CUERPOS:
        solicitud = Solicitud(canal=Canal.CORREO, remitente="remitente@empresa.example", asunto="Solicitud",
                              cuerpo=cuerpo)
        p1.recibir(solicitud, {})
        p1.leer(solicitud.id)
    cliente = BigQueryRespaldado(sqlite, embeddings)
    kb = BaseConocimientoBigQuery("proyecto-prueba", "kb", embeddings, cliente=cliente, job="p2",
                                  llave_seudonimo=b"s" * 32)
    catalogo = cargar_catalogo(cfg.dir_catalogos)
    p2 = ProyectoAnalisis(cfg, kb, IASimulada(catalogo, modo=modo), FormularioLocal(tmp_path), SGDEASimulado(),
                          FuenteInstitucionalLocal(), AuditoriaMemoria(), MotorReglas(cfg.dir_catalogos), catalogo)
    return p2, kb, cliente


@pytest.mark.parametrize("modo,estados", [
    ("normal", {EstadoSolicitud.RADICADA, EstadoSolicitud.ENVIADA_FORMULARIO}),
    ("falla", {EstadoSolicitud.ENVIADA_FORMULARIO}),
])
def test_cada_caso_del_analisis_usa_pocas_consultas(tmp_path, modo, estados):
    p2, kb, cliente = _sistema(tmp_path, modo)
    with en_fase("analisis"):
        pendientes = kb.solicitudes_por_analizar(10)
        assert len(pendientes) == len(CUERPOS)
        for pendiente in pendientes:
            antes = len(cliente.consultas)
            caso = p2.analizar(pendiente.solicitud_id, pendiente.lectura_version)
            consultas = cliente.consultas[antes:]
            assert caso.estado in estados
            assert len(consultas) <= TOPE_CONSULTAS_CASO, [sql[:60] for sql, _ in consultas]
            assert sum("AS fragmentos" in sql for sql, _ in consultas) == 1
            assert not any("VECTOR_SEARCH" in sql for sql, _ in consultas)
    for _, config in cliente.consultas:
        assert config.maximum_bytes_billed == kb._bq.max_bytes_facturados > 0
        assert config.labels["job"] == "p2" and config.labels["fase"] == "analisis" and config.labels["consulta"]


def test_el_caso_escrito_se_relee_de_memoria_y_un_conflicto_lo_descarta(tmp_path):
    p2, kb, cliente = _sistema(tmp_path, "falla")
    [pendiente, _] = kb.solicitudes_por_analizar(10)
    caso = p2.analizar(pendiente.solicitud_id, pendiente.lectura_version)
    antes = len(cliente.consultas)
    assert kb.obtener_caso(caso.solicitud_id).version == caso.version and len(cliente.consultas) == antes
    viejo = caso.model_copy(update={"version": caso.version + 1})
    assert not kb.actualizar_caso(viejo, caso.version - 1)
    assert kb.obtener_caso(caso.solicitud_id).version == caso.version and len(cliente.consultas) == antes + 2


def test_un_envio_grande_se_reparte_sin_pasar_el_tope_ni_perder_filas():
    enviados = []

    class Cliente:
        def insert_rows_json(self, tabla, filas, row_ids):
            enviados.append((filas, row_ids))
            return []

    filas = [{"n": i, "texto": "ñ" * 3000} for i in range(1200)] + [{"n": 1200, "texto": "a" * 6_000_000}]
    ids = [str(i) for i in range(len(filas))]
    EjecutorBigQuery("proyecto-x", "p1", Cliente()).insertar("p.d.t", filas, ids)

    assert [f for parte, _ in enviados for f in parte] == filas
    assert [i for _, parte in enviados for i in parte] == ids
    for parte, _ in enviados:
        assert len(parte) == 1 or (len(parte) <= MAX_FILAS_ENVIO and len(json.dumps(parte)) < 10 * 1024**2)
