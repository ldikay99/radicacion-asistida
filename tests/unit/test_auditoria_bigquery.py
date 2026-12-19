from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from bq_falso import instalar_modulo, parametros

from radicacion.adaptadores.auditoria_bigquery import AuditoriaBigQuery
from radicacion.dominio.modelos import EventoAuditoria
from radicacion.puertos import RegistroAuditoria

LLAVE = b"k" * 32


@pytest.fixture(autouse=True)
def bigquery_falso(monkeypatch):
    instalar_modulo(monkeypatch)


class ClienteFalso:
    def __init__(self) -> None:
        self.filas: list[dict] = []
        self.consultas: list[tuple[str, list]] = []

    def insert_rows_json(self, tabla: str, filas: list[dict], row_ids: list[str]) -> list:
        self.filas.extend(filas)
        return []

    def query(self, consulta: str, job_config):
        self.consultas.append((consulta, job_config))
        valores = parametros(job_config)
        filas = [{**f, "momento": datetime.fromisoformat(f["momento"]),
                  "detalle": json.dumps(json.loads(f["detalle"]), sort_keys=True)}
                 for f in self.filas
                 if (f["solicitud_id"] == valores["solicitud"] if "solicitud" in valores
                     else valores["desde"] <= date.fromisoformat(f["fecha_evento"]) <= valores["hasta"])]
        return SimpleNamespace(result=lambda: filas)


def _auditoria(cliente: ClienteFalso) -> AuditoriaBigQuery:
    return AuditoriaBigQuery("proyecto", "dataset", LLAVE, cliente, job="p2")


def test_registra_sellado_y_enmascarado():
    cliente = ClienteFalso()
    auditoria = _auditoria(cliente)
    assert isinstance(auditoria, RegistroAuditoria)
    auditoria.registrar(EventoAuditoria(solicitud_id="sol_1", etapa="p2.radicador", accion="decision_aplicada",
                                        actor="radicador.uno", detalle={"nota": "afectado CC 1.023.456.789", "n": 0.6}))
    fila = cliente.filas[0]
    assert "1.023.456.789" not in fila["detalle"] and len(fila["sello"]) == 64
    eventos = auditoria.eventos("sol_1")
    assert [e.accion for e in eventos] == ["decision_aplicada"] and auditoria.verificar_integridad("sol_1")
    consulta, config = cliente.consultas[0]
    assert "@solicitud" in consulta and "fecha_evento >=" in consulta and "sol_1" not in consulta
    assert config.maximum_bytes_billed > 0 and config.labels == {"job": "p2", "fase": "general", "consulta": "auditoria"}


def test_detecta_alteracion():
    cliente = ClienteFalso()
    auditoria = _auditoria(cliente)
    auditoria.registrar(EventoAuditoria(solicitud_id="sol_1", etapa="p2.confianza", accion="automatica"))
    cliente.filas[0]["accion"] = "radicador"
    assert not auditoria.verificar_integridad("sol_1")


def test_exige_llave_robusta():
    with pytest.raises(ValueError):
        AuditoriaBigQuery("p", "d", b"corta", ClienteFalso(), job="p2")


def test_verifica_el_rango_completo_de_todas_las_solicitudes():
    cliente = ClienteFalso()
    auditoria = _auditoria(cliente)
    for sid in ("sol_1", "sol_2", "sol_3"):
        auditoria.registrar(EventoAuditoria(solicitud_id=sid, etapa="p2.confianza", accion="automatica"))
    desde, hasta = date.today() - timedelta(days=1), date.today() + timedelta(days=1)
    assert auditoria.verificar_rango(desde, hasta) == {"integra": True, "eventos": 3, "alterados": [],
                                                        "repetidos": [], "fuera_de_fecha": [],
                                                        "desde": desde.isoformat(), "hasta": hasta.isoformat()}
    cliente.filas[1]["accion"] = "radicador"
    informe = auditoria.verificar_rango(desde, hasta)
    assert not informe["integra"] and informe["alterados"] == [cliente.filas[1]["evento_id"]]
    consulta, config = cliente.consultas[-1]
    assert "BETWEEN @desde AND @hasta" in consulta and config.labels["consulta"] == "auditoria_rango"


def test_rango_invertido_se_rechaza():
    with pytest.raises(ValueError):
        _auditoria(ClienteFalso()).verificar_rango(date(2026, 12, 2), date(2026, 12, 1))
