from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from radicacion.adaptadores.ia_gemini import IAGemini
from radicacion.adaptadores.vision_gemini import VisionGemini
from radicacion.transversal.observabilidad import ALERTA_IA_MODELO, CATALOGO


class _Falla(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(f"falla sintética {code}")
        self.code = code


def _cliente(codigo: int):
    def generar(**_):
        raise _Falla(codigo)
    return SimpleNamespace(models=SimpleNamespace(generate_content=generar))


def _alertas(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if getattr(r, "alerta", None) == ALERTA_IA_MODELO]


def test_modelo_no_encontrado_alerta_y_no_reintenta(caplog):
    ia = IAGemini("gemini-retirado", "proyecto-sintetico", "us-east1", intentos=4)
    llamadas = []
    cliente = _cliente(404)
    original = cliente.models.generate_content
    cliente.models.generate_content = lambda **p: (llamadas.append(1), original(**p))
    with caplog.at_level(logging.WARNING), pytest.raises(_Falla):
        ia._pedir(cliente, model="gemini-retirado", contents="x")
    alerta, = _alertas(caplog)
    assert alerta.levelno == logging.ERROR and "RAD_MODELO_IA" in alerta.getMessage()
    assert "gemini-retirado" in alerta.getMessage() and "us-east1" in alerta.getMessage()
    assert len(llamadas) == 1
    assert CATALOGO[ALERTA_IA_MODELO].severidad == "CRITICAL"


def test_otra_falla_no_es_modelo_no_encontrado(caplog):
    ia = IAGemini("gemini-2.5-flash", "proyecto-sintetico", "us-east1", intentos=1)
    with caplog.at_level(logging.WARNING), pytest.raises(_Falla):
        ia._pedir(_cliente(403), model="gemini-2.5-flash", contents="x")
    assert _alertas(caplog) == []


def test_la_segunda_lectura_tambien_alerta(caplog):
    from google.genai import types

    vision = VisionGemini("gemini-retirado", "proyecto-sintetico", "us-east1", cliente=_cliente(404), tipos=types)
    with caplog.at_level(logging.WARNING), pytest.raises(_Falla):
        vision.leer_region(b"\x89PNG sintetico", "image/png")
    assert len(_alertas(caplog)) == 1
