from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from bq_falso import instalar_modulo

from radicacion.adaptadores.parametros_bigquery import ParametrosBigQuery
from radicacion.parametros import FuenteParametros, Parametros, ParametrosFijos


class Reloj:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_defectos_sin_fuente():
    p = Parametros(ParametrosFijos())
    assert p.umbral_confianza == 0.90 and p.asignacion_automatica_activa is True


def test_cambio_se_aplica_al_vencer_el_ttl():
    fuente, reloj = ParametrosFijos({"umbral_confianza": 0.85}), Reloj()
    p = Parametros(fuente, ttl_s=300, reloj=reloj)
    assert p.umbral_confianza == 0.85
    fuente.valores["umbral_confianza"] = 0.95
    reloj.t = 299
    assert p.umbral_confianza == 0.85
    reloj.t = 300
    assert p.umbral_confianza == 0.95


@pytest.mark.parametrize("valor", [0.2, 1.5, "alto", None, True])
def test_valor_invalido_se_descarta_y_se_conserva_el_vigente(valor):
    fuente, reloj = ParametrosFijos({"umbral_confianza": 0.8}), Reloj()
    p = Parametros(fuente, ttl_s=1, reloj=reloj)
    assert p.umbral_confianza == 0.8
    fuente.valores["umbral_confianza"] = valor
    reloj.t = 2
    assert p.umbral_confianza == 0.8


def test_interruptor_solo_acepta_booleano():
    p = Parametros(ParametrosFijos({"asignacion_automatica_activa": "no"}))
    assert p.asignacion_automatica_activa is True
    p = Parametros(ParametrosFijos({"asignacion_automatica_activa": False}))
    assert p.asignacion_automatica_activa is False


def test_fuente_caida_conserva_valores():
    class Caida:
        def leer(self):
            raise ConnectionError
    assert Parametros(Caida()).umbral_confianza == 0.90


def test_parametros_desconocidos_se_ignoran():
    assert Parametros(ParametrosFijos({"otro": 1})).umbral_confianza == 0.90


def test_bigquery_devuelve_el_vigente_mas_reciente(monkeypatch):
    instalar_modulo(monkeypatch)
    filas = [{"nombre": "umbral_confianza", "valor": json.dumps(0.87)},
             {"nombre": "asignacion_automatica_activa", "valor": json.dumps(False)}]
    consultas: list[str] = []
    configuraciones = []

    def query(sql, job_config):
        consultas.append(sql)
        configuraciones.append(job_config)
        return SimpleNamespace(result=lambda: filas)

    fuente = ParametrosBigQuery("proyecto", "dataset", SimpleNamespace(query=query), job="p2",
                                max_bytes_facturados=10 * 1024**2)
    assert isinstance(fuente, FuenteParametros)
    p = Parametros(fuente)
    assert p.umbral_confianza == 0.87 and p.asignacion_automatica_activa is False
    assert "QUALIFY ROW_NUMBER()" in consultas[0] and "vigente_desde <= CURRENT_TIMESTAMP()" in consultas[0]
    assert configuraciones[0].maximum_bytes_billed == 10 * 1024**2
    assert configuraciones[0].labels == {"job": "p2", "fase": "general", "consulta": "parametros"}
