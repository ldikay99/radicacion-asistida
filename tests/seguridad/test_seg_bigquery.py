from __future__ import annotations

import ast
import re
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from radicacion.adaptadores.auditoria_bigquery import AuditoriaBigQuery
from radicacion.adaptadores.ejemplos_bigquery import EjemplosBigQuery
from radicacion.adaptadores.fuente_formulario_web import FuenteFormularioWebSGDEA
from radicacion.adaptadores.fuente_reclasificaciones import FuenteReclasificacionesSGDEA
from radicacion.adaptadores.historial_correos_sgdea import HistorialCorreosSGDEA
from radicacion.adaptadores.historico_sgdea import HistoricoSGDEA
from radicacion.adaptadores.parametros_bigquery import ParametrosBigQuery
from radicacion.adaptadores.verificacion_replica_sgdea import VerificacionReplicaSGDEA
from radicacion.base_conocimiento.bigquery import BaseConocimientoBigQuery
from radicacion.base_conocimiento.consultas_bigquery import (
    TIEMPO_MAXIMO_CONSULTA_S,
    EjecutorBigQuery,
    EscrituraNoPermitida,
)
from radicacion.base_conocimiento.identificadores import IdentificadorInvalido, TablasBigQuery
from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite, expresion_fts
from radicacion.config import Config

RAIZ = Path(__file__).resolve().parents[2]
REPLICA, APLICACION, DATASET = "proyecto-replica", "proyecto-aplicacion", "bronce_replica"
HOSTIL = "x' OR 1=1; DROP TABLE `casos` --"
_ESCRITURA = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|TRUNCATE|DROP|CREATE|ALTER|EXPORT|CALL|EXECUTE|GRANT)\b")
IDENTIFICADORES_HOSTILES = ["datos`; DROP TABLE x; --", "datos;", "da tos", "datos.otra", "datos`", "datos'", "datos\n",
                            "datos-- ", "datos/*", "", "ñandú"]


class Cliente:
    def __init__(self, filas: list | None = None) -> None:
        self.consultas: list[tuple[str, object]] = []
        self.inserciones: list[str] = []
        self.filas = filas or []

    def query(self, sql: str, job_config):
        self.consultas.append((sql, job_config))
        return SimpleNamespace(result=lambda: self.filas, num_dml_affected_rows=0)

    def insert_rows_json(self, tabla: str, filas: list[dict], row_ids=None) -> list:
        self.inserciones.append(tabla)
        return []


def _parametros(config) -> dict[str, object]:
    return {p.name: getattr(p, "values", None) or getattr(p, "value", None) for p in config.query_parameters}


def _fuentes_replica(cliente: Cliente) -> dict[str, object]:
    return {
        "historico": HistoricoSGDEA(REPLICA, DATASET, cliente),
        "historial": HistorialCorreosSGDEA(REPLICA, DATASET, APLICACION, cliente),
        "reclasificaciones": FuenteReclasificacionesSGDEA(REPLICA, DATASET, None, APLICACION, cliente),
        "formulario_web": FuenteFormularioWebSGDEA(REPLICA, DATASET, APLICACION, cliente),
        "verificacion": VerificacionReplicaSGDEA(REPLICA, DATASET, APLICACION, cliente),
    }


@pytest.mark.parametrize("sql", [
    "UPDATE `p.d.t` SET a = 1 WHERE TRUE", "DELETE FROM `p.d.t` WHERE TRUE", "INSERT INTO `p.d.t` (a) VALUES (1)",
    "MERGE `p.d.t` T USING (SELECT 1) S ON FALSE WHEN NOT MATCHED THEN INSERT ROW", "TRUNCATE TABLE `p.d.t`",
    "DROP TABLE `p.d.t`", "CREATE OR REPLACE TABLE `p.d.t` AS SELECT 1", "EXPORT DATA OPTIONS() AS SELECT 1",
    "SELECT 1; DELETE FROM `p.d.t` WHERE TRUE", "  /* x */ DELETE FROM `p.d.t` WHERE TRUE", "",
    "EXECUTE IMMEDIATE 'DELETE FROM x'", "CALL procedimiento()", "SELECTED",
])
def test_cliente_de_solo_lectura_no_envia_nada_que_no_sea_un_select(sql):
    cliente = Cliente()
    lector = EjecutorBigQuery(APLICACION, "p2", cliente, solo_lectura=True)
    with pytest.raises(EscrituraNoPermitida):
        lector.consultar(sql, [], "prueba")
    with pytest.raises(EscrituraNoPermitida):
        lector.modificar(sql or "DELETE FROM x", [], "prueba")
    with pytest.raises(EscrituraNoPermitida):
        lector.insertar("p.d.t", [{"a": 1}], ["1"])
    assert not cliente.consultas and not cliente.inserciones


def test_cliente_de_solo_lectura_admite_select_y_with():
    cliente = Cliente([{"n": 1}])
    lector = EjecutorBigQuery(APLICACION, "p2", cliente, solo_lectura=True)
    assert lector.consultar("  select 1 AS n", [], "prueba") == [{"n": 1}]
    assert lector.consultar("WITH a AS (SELECT 1 AS n) SELECT n FROM a", [], "prueba") == [{"n": 1}]


@pytest.mark.parametrize("nombre", ["historico", "historial", "reclasificaciones", "formulario_web", "verificacion"])
def test_las_fuentes_de_la_replica_no_pueden_escribir(nombre):
    cliente = Cliente()
    fuente = _fuentes_replica(cliente)[nombre]
    assert fuente._bq.solo_lectura
    with pytest.raises(EscrituraNoPermitida):
        fuente._bq.modificar(f"DELETE FROM `{REPLICA}.{DATASET}.public_medicina_laboral` WHERE TRUE", [], "prueba")
    with pytest.raises(EscrituraNoPermitida):
        fuente._bq.insertar(f"{REPLICA}.{DATASET}.public_medicina_laboral", [{"id": 1}], ["1"])
    assert not cliente.consultas and not cliente.inserciones


def test_todas_las_consultas_a_la_replica_son_un_solo_select_con_tope():
    cliente = Cliente()
    fuentes = _fuentes_replica(cliente)
    fuentes["historico"].lexico_nombres()
    list(fuentes["historico"].radicados(date(2026, 1, 1), date(2026, 1, 31), excluir=[HOSTIL]))
    fuentes["historial"].correos_de("900123456")
    fuentes["historial"].contacto_de("900123456")
    fuentes["historial"].entidades_del_correo("alguien@entidad.co")
    momento = datetime(2026, 12, 1, tzinfo=timezone.utc)
    fuentes["formulario_web"].recientes(momento, momento)
    fuentes["formulario_web"].mismo_afectado(["1012345678"], momento, momento)
    fuentes["formulario_web"].del_afectado(HOSTIL, momento)
    fuentes["verificacion"].radicados_con_marca(HOSTIL, 7701, momento, momento)
    reclasificaciones = fuentes["reclasificaciones"]
    list(reclasificaciones.pendientes())
    reclasificaciones.decididas(date(2026, 1, 1), date(2026, 1, 2))
    for sql in (reclasificaciones.sql_detalle(), reclasificaciones.sql_documentos(),
                reclasificaciones.sql_radicados_previos()):
        reclasificaciones._bq.consultar(sql, [], "prueba")
    assert len(cliente.consultas) == 14
    for sql, config in cliente.consultas:
        assert re.match(r"(SELECT|WITH)\b", sql) and ";" not in sql and not _ESCRITURA.search(sql), sql[:80]
        assert f"`{REPLICA}.{DATASET}.public_" in sql and HOSTIL not in sql
        assert config.maximum_bytes_billed == 1024**3 and int(config.job_timeout_ms) == TIEMPO_MAXIMO_CONSULTA_S * 1000


def test_la_carga_consulta_la_replica_desde_el_proyecto_de_la_aplicacion():
    assert HistoricoSGDEA(REPLICA, DATASET, Cliente(), proyecto_consultas=APLICACION)._bq.proyecto == APLICACION
    assert HistoricoSGDEA(REPLICA, DATASET, Cliente())._bq.proyecto == REPLICA
    assert {f._bq.proyecto for n, f in _fuentes_replica(Cliente()).items() if n != "historico"} == {APLICACION}


def test_cada_trabajo_lleva_tope_de_bytes_y_tiempo_maximo_tambien_el_dml():
    cliente = Cliente()
    ejecutor = EjecutorBigQuery(APLICACION, "p1", cliente, max_bytes_facturados=5_000_000, tiempo_maximo_s=42)
    ejecutor.consultar("SELECT 1", [], "prueba")
    ejecutor.modificar("UPDATE `p.d.t` SET a = 1 WHERE TRUE", [], "prueba")
    assert [(c.maximum_bytes_billed, int(c.job_timeout_ms)) for _, c in cliente.consultas] == [(5_000_000, 42_000)] * 2
    assert cliente.consultas[1][1].to_api_repr()["jobTimeoutMs"] == "42000"
    for invalido in ({"max_bytes_facturados": 0}, {"tiempo_maximo_s": 0}):
        with pytest.raises(ValueError):
            EjecutorBigQuery(APLICACION, "p1", cliente, **invalido)


def test_solo_el_ejecutor_habla_con_bigquery():
    directas = []
    for ruta in [*RAIZ.glob("radicacion/**/*.py"), *RAIZ.glob("demo/*.py")]:
        if ruta.name == "consultas_bigquery.py":
            continue
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Attribute) and nodo.attr in {
                    "QueryJobConfig", "LoadJobConfig", "insert_rows_json", "insert_rows", "load_table_from_file",
                    "load_table_from_json", "load_table_from_uri", "copy_table", "extract_table", "query_and_wait"}:
                directas.append(f"{ruta.relative_to(RAIZ)}:{nodo.lineno}")
            if isinstance(nodo, (ast.Import, ast.ImportFrom)) and "bigquery" in ast.unparse(nodo) \
                    and "google" in ast.unparse(nodo):
                directas.append(f"{ruta.relative_to(RAIZ)}:{nodo.lineno}")
    assert directas == []


@pytest.mark.parametrize("valor", IDENTIFICADORES_HOSTILES)
def test_un_identificador_configurable_invalido_no_llega_al_sql(valor):
    cliente = Cliente()
    constructores = [
        lambda: HistoricoSGDEA(REPLICA, valor, cliente),
        lambda: HistoricoSGDEA(valor, DATASET, cliente),
        lambda: HistorialCorreosSGDEA(REPLICA, valor, APLICACION, cliente),
        lambda: HistorialCorreosSGDEA(valor, DATASET, APLICACION, cliente),
        lambda: FuenteReclasificacionesSGDEA(REPLICA, valor, None, APLICACION, cliente),
        lambda: FuenteFormularioWebSGDEA(valor, DATASET, APLICACION, cliente),
        lambda: VerificacionReplicaSGDEA(REPLICA, valor, APLICACION, cliente),
        lambda: BaseConocimientoBigQuery(APLICACION, valor, None, cliente, job="p1"),
        lambda: BaseConocimientoBigQuery(valor, "datos", None, cliente, job="p1"),
        lambda: AuditoriaBigQuery(APLICACION, valor, b"k" * 32, cliente, job="p2"),
        lambda: ParametrosBigQuery(APLICACION, valor, cliente, job="p2"),
        lambda: EjemplosBigQuery(APLICACION, valor, cliente),
        lambda: EjemplosBigQuery(APLICACION, "datos", cliente, tabla=valor).ids(),
        lambda: TablasBigQuery(APLICACION, "datos").sql(valor),
        lambda: AuditoriaBigQuery(APLICACION, "datos", b"k" * 32, cliente, job="p2").verificar_contra_resguardo(
            valor, date(2026, 12, 1), date(2026, 12, 1), date(2026, 12, 1)),
    ]
    for construir in constructores:
        with pytest.raises(IdentificadorInvalido):
            construir()
    assert not cliente.consultas


def test_los_valores_externos_viajan_como_parametros():
    cliente = Cliente()
    HistorialCorreosSGDEA(REPLICA, DATASET, APLICACION, cliente).entidades_del_correo(f"{HOSTIL}@x.co")
    AuditoriaBigQuery(APLICACION, "datos", b"k" * 32, cliente, job="p2").eventos(HOSTIL)
    kb = BaseConocimientoBigQuery(APLICACION, "datos", None, cliente, job="p2", llave_seudonimo=b"s" * 32)
    kb.obtener_solicitud(HOSTIL)
    kb.solicitudes_por_radicado([HOSTIL])
    kb.conciliaciones_pendientes_por_documento("1012345678", date(2026, 1, 1), date(2026, 1, 2))
    kb.liberar_candado(HOSTIL, HOSTIL)
    assert len(cliente.consultas) == 6
    for sql, config in cliente.consultas:
        assert "DROP" not in sql and "1=1" not in sql and "1012345678" not in sql
    assert _parametros(cliente.consultas[0][1])["correo"].startswith("x' or 1=1; drop table")
    assert _parametros(cliente.consultas[1][1])["solicitud"] == HOSTIL
    assert _parametros(cliente.consultas[2][1])["solicitud_id"] == HOSTIL
    assert _parametros(cliente.consultas[3][1])["numeros"] == [HOSTIL]


def test_el_dataset_de_la_aplicacion_no_puede_ser_el_de_la_replica(tmp_path):
    from radicacion.app import contenedor

    cfg = Config(_env_file=None, dir_datos=tmp_path, ambiente="dev", proyecto_gcp=REPLICA, dataset_bigquery=DATASET,
                 replica_sgdea_proyecto=REPLICA, replica_sgdea_dataset=DATASET, bucket_documentos="b",
                 llave_auditoria="k" * 32, llave_seudonimo="s" * 32)
    with pytest.raises(contenedor.ConfiguracionIncompleta, match="réplica"):
        contenedor._gcp(cfg, "p1")


def test_sqlite_trata_los_operadores_de_busqueda_como_texto(tmp_path):
    from radicacion.adaptadores.embeddings_local import EmbeddingsLocal

    kb = BaseConocimientoSQLite(tmp_path / "kb.db", EmbeddingsLocal())
    assert expresion_fts(['a" OR "b', "NEAR(x", "largas*"]) == '"a"" OR ""b"* OR "NEAR(x"* OR "largas*"*'
    for consulta in ['" OR 1=1 --', "NEAR(a b) AND NOT c*", "texto:^x", "'; DROP TABLE fragmentos; --"]:
        assert kb.buscar(HOSTIL, consulta) == []
    assert kb.obtener_solicitud(HOSTIL) is None and kb.fragmentos("' OR '1'='1") == []
