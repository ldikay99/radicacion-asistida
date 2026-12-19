from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from radicacion.adaptadores.auditoria_bigquery import AuditoriaBigQuery, sellar
from radicacion.base_conocimiento.identificadores import IdentificadorInvalido
from radicacion.config import Config
from radicacion.dominio.modelos import EventoAuditoria
from radicacion.transversal.auditoria import AuditoriaJSONL

LLAVE, ANTERIOR = b"k" * 32, b"v" * 40
HOY = datetime.now(timezone.utc).date()
RANGO = (HOY - timedelta(days=2), HOY + timedelta(days=1))


class Tabla:

    def __init__(self) -> None:
        self.filas: list[dict] = []
        self.consultas: list[tuple[str, object]] = []
        self.respuesta: list[dict] | None = None

    def insert_rows_json(self, tabla: str, filas: list[dict], row_ids: list[str]) -> list:
        self.filas.extend(filas)
        return []

    def query(self, sql: str, job_config):
        self.consultas.append((sql, job_config))
        if self.respuesta is not None:
            return SimpleNamespace(result=lambda: self.respuesta)
        valores = {p.name: p.value for p in job_config.query_parameters}
        filas = [{**f, "momento": datetime.fromisoformat(f["momento"]).astimezone(timezone.utc),
                  "fecha_evento": date.fromisoformat(f["fecha_evento"]),
                  "detalle": json.dumps(json.loads(f["detalle"]), sort_keys=True)}
                 for f in self.filas if "solicitud" not in valores or f["solicitud_id"] == valores["solicitud"]]
        return SimpleNamespace(result=lambda: filas)


def _auditoria(tabla: Tabla, llave: bytes = LLAVE, **opciones) -> AuditoriaBigQuery:
    return AuditoriaBigQuery("proyecto-dev", "radicacion", llave, tabla, job="p2", **opciones)


def _evento(**cambios) -> EventoAuditoria:
    return EventoAuditoria(**{"solicitud_id": "sol_1", "etapa": "p2.radicador", "accion": "decision_aplicada",
                              "actor": "radicador.uno", "detalle": {"motivo": "conforme", "n": 0.6}, **cambios})


def _evento_sellado(fila: dict) -> dict:
    return {"id": fila["evento_id"], "solicitud_id": fila["solicitud_id"], "etapa": fila["etapa"],
            "accion": fila["accion"], "actor": fila["actor"], "momento": fila["momento"],
            "detalle": json.loads(fila["detalle"])}


@pytest.mark.parametrize("campo, valor", [
    ("evento_id", "evt_otro"), ("solicitud_id", "sol_2"), ("etapa", "p2.confianza"), ("accion", "automatica"),
    ("actor", "sistema"), ("momento", "2020-01-01T00:00:00.000000+00:00"), ("detalle", '{"motivo": "otro", "n": 0.6}'),
    ("detalle", '{"motivo": "conforme", "n": 0.6, "extra": 1}'), ("detalle", "{}"), ("sello", "0" * 64),
])
def test_el_sello_cubre_todos_los_campos_del_evento(campo, valor):
    tabla = Tabla()
    auditoria = _auditoria(tabla)
    auditoria.registrar(_evento())
    assert auditoria.verificar_rango(*RANGO)["integra"]
    tabla.filas[0][campo] = valor
    informe = auditoria.verificar_rango(*RANGO)
    assert not informe["integra"] and len(informe["alterados"]) == 1


@pytest.mark.parametrize("uno, otro", [
    ({"accion": "a", "actor": "b|c"}, {"accion": "a|b", "actor": "c"}),
    ({"accion": 'a","actor":"x'}, {"accion": "a", "actor": "x"}),
    ({"detalle": {"a": {"b": 1}}}, {"detalle": {"a.b": 1}}),
    ({"detalle": {"a": "1"}}, {"detalle": {"a": 1}}),
    ({"detalle": {"a": 1}}, {"detalle": {"a": 1.5}}),
    ({"detalle": {"a": True}}, {"detalle": {"a": 1}}),
    ({"detalle": {"a": None}}, {"detalle": {}}),
    ({"detalle": {"a": "é"}}, {"detalle": {"a": "\\u00e9"}}),
    ({"detalle": {"a": ["x", "y"]}}, {"detalle": {"a": ["y", "x"]}}),
    ({"detalle": {"a": "x", "b": "y"}}, {"detalle": {"a": "x,b:y"}}),
    ({"etapa": "p2", "accion": ".x"}, {"etapa": "p2.", "accion": "x"}),
])
def test_dos_eventos_distintos_no_comparten_sello(uno, otro):
    fijo = {"id": "evt_1", "momento": datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)}
    tabla = Tabla()
    auditoria = _auditoria(tabla)
    auditoria.registrar(_evento(**fijo, **uno))
    auditoria.registrar(_evento(**fijo, **otro))
    assert tabla.filas[0]["sello"] != tabla.filas[1]["sello"]


def test_el_orden_de_las_claves_del_detalle_no_cambia_el_sello():
    fijo = {"id": "evt_1", "momento": datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)}
    tabla = Tabla()
    auditoria = _auditoria(tabla)
    auditoria.registrar(_evento(**fijo, detalle={"a": 1, "b": {"c": 2, "d": 3}}))
    auditoria.registrar(_evento(**fijo, detalle={"b": {"d": 3, "c": 2}, "a": 1}))
    assert tabla.filas[0]["sello"] == tabla.filas[1]["sello"]


@pytest.mark.parametrize("momento", [
    datetime(2026, 12, 1, 22, 30, 15, 123456, tzinfo=timezone(timedelta(hours=-5))),
    datetime(2026, 12, 1, 22, 30, 15),
    datetime(2026, 12, 1, 22, 30, 15, tzinfo=timezone.utc),
])
def test_un_momento_con_otra_zona_horaria_se_verifica_al_volver_en_utc(momento):
    tabla = Tabla()
    auditoria = _auditoria(tabla)
    auditoria.registrar(_evento(momento=momento))
    fila = tabla.filas[0]
    assert fila["momento"].endswith("+00:00") and fila["fecha_evento"] == fila["momento"][:10]
    assert auditoria.verificar_integridad("sol_1")
    assert auditoria.verificar_rango(date(2026, 12, 1), date(2026, 12, 2))["integra"]


@pytest.mark.parametrize("sello", ["ñ" * 64, None, 12345, ""])
def test_un_sello_ilegible_cuenta_como_alterado_y_no_detiene_la_verificacion(sello):
    tabla = Tabla()
    auditoria = _auditoria(tabla)
    for _ in range(3):
        auditoria.registrar(_evento())
    tabla.filas[1]["sello"] = sello
    informe = auditoria.verificar_rango(*RANGO)
    assert informe["eventos"] == 3 and informe["alterados"] == [tabla.filas[1]["evento_id"]]
    assert not auditoria.verificar_integridad("sol_1")


def test_la_copia_de_un_evento_valido_se_detecta_y_no_cuenta_dos_veces():
    tabla = Tabla()
    auditoria = _auditoria(tabla)
    auditoria.registrar(_evento())
    auditoria.registrar(_evento(accion="formulario_enviado"))
    tabla.filas.append(dict(tabla.filas[0]))
    informe = auditoria.verificar_rango(*RANGO)
    assert informe["eventos"] == 3 and informe["repetidos"] == [tabla.filas[0]["evento_id"]]
    assert informe["alterados"] == []
    assert [e.accion for e in auditoria.eventos("sol_1")] == ["decision_aplicada", "formulario_enviado"]
    copia_cambiada = {**tabla.filas[0], "accion": "radicado"}
    tabla.filas.append(copia_cambiada)
    assert auditoria.verificar_rango(*RANGO)["alterados"] == [tabla.filas[0]["evento_id"]]


def test_un_evento_movido_de_fecha_se_detecta():
    tabla = Tabla()
    auditoria = _auditoria(tabla)
    auditoria.registrar(_evento())
    tabla.filas[0]["fecha_evento"] = (HOY - timedelta(days=1)).isoformat()
    informe = auditoria.verificar_rango(*RANGO)
    assert not informe["integra"] and informe["fuera_de_fecha"] == [tabla.filas[0]["evento_id"]]
    assert informe["alterados"] == []


def test_la_llave_se_puede_rotar_sin_perder_la_verificacion_de_lo_ya_escrito():
    tabla = Tabla()
    _auditoria(tabla, ANTERIOR).registrar(_evento(accion="antes_de_rotar"))
    rotada = _auditoria(tabla, LLAVE, llaves_anteriores=[ANTERIOR])
    rotada.registrar(_evento(accion="despues_de_rotar"))
    assert rotada.verificar_rango(*RANGO)["integra"] and rotada.verificar_integridad("sol_1")
    assert tabla.filas[1]["sello"] == sellar(LLAVE, _evento_sellado(tabla.filas[1]))
    assert tabla.filas[0]["sello"] == sellar(ANTERIOR, _evento_sellado(tabla.filas[0]))
    sin_la_anterior = _auditoria(tabla, LLAVE)
    assert sin_la_anterior.verificar_rango(*RANGO)["alterados"] == [tabla.filas[0]["evento_id"]]
    with pytest.raises(ValueError):
        _auditoria(tabla, LLAVE, llaves_anteriores=[b"corta"])


def test_las_llaves_anteriores_llegan_como_secretos(monkeypatch):
    monkeypatch.setenv("RAD_LLAVES_AUDITORIA_ANTERIORES", json.dumps(["a" * 32, "b" * 32]))
    cfg = Config(_env_file=None)
    assert [k.get_secret_value() for k in cfg.llaves_auditoria_anteriores] == ["a" * 32, "b" * 32]
    assert "aaaa" not in repr(cfg) and "aaaa" not in cfg.model_dump_json()


def test_la_llave_no_aparece_en_errores_ni_registros(caplog):
    llave = b"llave-secreta-de-auditoria-0123456789"
    tabla = Tabla()
    with caplog.at_level(logging.DEBUG):
        auditoria = _auditoria(tabla, llave)
        auditoria.registrar(_evento())
        tabla.filas[0]["accion"] = "otra"
        auditoria.verificar_rango(*RANGO)
        with pytest.raises(ValueError) as corta:
            _auditoria(tabla, b"llave-corta-secreta")
    visible = caplog.text + str(corta.value) + repr(auditoria) + json.dumps(tabla.filas)
    assert "llave-secreta" not in visible and "llave-corta-secreta" not in visible
    assert sellar(llave, {"a": 1}) != sellar(LLAVE, {"a": 1})


def test_la_comparacion_con_el_resguardo_encuentra_lo_que_ya_no_esta():
    tabla = Tabla()
    auditoria = _auditoria(tabla)
    tabla.respuesta = [{"comparados": 40, "faltantes": 2, "ids": ["evt_a", "evt_b"]}]
    informe = auditoria.verificar_contra_resguardo("radicacion_resguardo", date(2026, 12, 18), date(2026, 12, 1),
                                                   date(2026, 12, 17))
    assert informe == {"integra": False, "instantanea": "eventos_auditoria_20261218", "comparados": 40,
                       "faltantes": 2, "eventos_faltantes": ["evt_a", "evt_b"]}
    sql, config = tabla.consultas[0]
    assert sql.startswith("SELECT ") and ";" not in sql
    assert "FROM `proyecto-dev.radicacion_resguardo.eventos_auditoria_20261218` AS r" in sql
    assert "FROM `proyecto-dev.radicacion.eventos_auditoria` WHERE fecha_evento BETWEEN @desde AND @hasta" in sql
    assert "a.sello = r.sello" in sql and "r.fecha_evento BETWEEN @desde AND @hasta" in sql
    assert {p.name: p.value for p in config.query_parameters} == {"desde": date(2026, 12, 1),
                                                                 "hasta": date(2026, 12, 17)}
    assert config.maximum_bytes_billed > 0 and config.labels["consulta"] == "auditoria_resguardo"
    tabla.respuesta = [{"comparados": 40, "faltantes": 0, "ids": []}]
    assert auditoria.verificar_contra_resguardo("radicacion_resguardo", date(2026, 12, 18), date(2026, 12, 1),
                                                date(2026, 12, 17))["integra"]
    for invalido in ("otro`; DROP TABLE x; --", "otro.dataset", ""):
        with pytest.raises(IdentificadorInvalido):
            auditoria.verificar_contra_resguardo(invalido, date(2026, 12, 18), date(2026, 12, 1), date(2026, 12, 2))
    with pytest.raises(ValueError):
        auditoria.verificar_contra_resguardo("radicacion_resguardo", date(2026, 12, 18), date(2026, 12, 2),
                                             date(2026, 12, 1))
    with pytest.raises(ValueError):
        auditoria.verificar_contra_resguardo("radicacion_resguardo", date(2026, 12, 18), date(2026, 12, 1),
                                             date(2026, 12, 2), max_faltantes=10**6)


def test_el_comando_de_auditoria_suma_la_comparacion_con_el_resguardo(monkeypatch):
    from radicacion.app import cli, contenedor

    llamadas = []

    class Auditoria:
        def verificar_rango(self, desde, hasta):
            return {"integra": True, "eventos": 5, "alterados": []}

        def verificar_contra_resguardo(self, dataset, instantanea, desde, hasta):
            llamadas.append((dataset, instantanea, desde, hasta))
            return {"integra": False, "faltantes": 1}

    monkeypatch.setattr(contenedor, "construir_p2", lambda cfg: SimpleNamespace(auditoria=Auditoria()))
    cfg = SimpleNamespace(dataset_bigquery="radicacion")
    argumentos = {"solicitud": None, "desde": date(2026, 12, 1), "hasta": date(2026, 12, 10)}
    sin_resguardo = cli._auditoria(cfg, SimpleNamespace(**argumentos, resguardo=None, instantanea=None))
    assert sin_resguardo == {"integra": True, "eventos": 5, "alterados": []} and not llamadas
    informe = cli._auditoria(cfg, SimpleNamespace(**argumentos, resguardo="", instantanea=date(2026, 12, 11)))
    assert not informe["integra"] and informe["resguardo"] == {"integra": False, "faltantes": 1}
    assert llamadas == [("radicacion_resguardo", date(2026, 12, 11), date(2026, 12, 1), date(2026, 12, 10))]
    cli._auditoria(cfg, SimpleNamespace(**argumentos, resguardo="otro_resguardo", instantanea=date(2026, 12, 11)))
    assert llamadas[-1][0] == "otro_resguardo"


def test_el_historial_local_espera_a_quien_tiene_el_archivo(tmp_path):
    fcntl = pytest.importorskip("fcntl")
    ruta = tmp_path / "auditoria.jsonl"
    auditoria = AuditoriaJSONL(ruta)
    auditoria.registrar(_evento())
    with ruta.open("a", encoding="utf-8") as otro_proceso:
        fcntl.flock(otro_proceso.fileno(), fcntl.LOCK_EX)
        hilo = threading.Thread(target=auditoria.registrar, args=(_evento(),))
        hilo.start()
        hilo.join(0.5)
        esperando, escritos = hilo.is_alive(), len(ruta.read_text(encoding="utf-8").splitlines())
        fcntl.flock(otro_proceso.fileno(), fcntl.LOCK_UN)
    hilo.join(10)
    assert esperando and escritos == 1 and not hilo.is_alive()
    assert auditoria.verificar_integridad() and len(auditoria.eventos("sol_1")) == 2


def test_el_historial_local_mantiene_la_cadena_con_varios_procesos(tmp_path):
    ruta = tmp_path / "auditoria.jsonl"
    programa = (
        "import sys\n"
        "from radicacion.dominio.modelos import EventoAuditoria\n"
        "from radicacion.transversal.auditoria import AuditoriaJSONL\n"
        "a = AuditoriaJSONL(sys.argv[1])\n"
        "for i in range(25):\n"
        "    a.registrar(EventoAuditoria(solicitud_id='sol_1', etapa='p1.registro', accion=f'{sys.argv[2]}-{i}'))\n")
    procesos = [subprocess.Popen([sys.executable, "-c", programa, str(ruta), str(n)]) for n in range(4)]
    assert [p.wait(timeout=120) for p in procesos] == [0] * 4
    auditoria = AuditoriaJSONL(ruta)
    assert auditoria.verificar_integridad() and len(auditoria.eventos("sol_1")) == 100
