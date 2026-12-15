"""Campos críticos: ubicación por anclas y forma, normalización, validación y votación entre variantes."""
from __future__ import annotations

import pytest

from radicacion.p1_recepcion.ocr.campos import CampoLeido, necesita_relectura, normalizar, ubicar, valido, votar
from radicacion.puertos import LineaOCR, PalabraOCR, ResultadoOCR


def _resultado(*lineas: str, confianza: float = 0.97) -> ResultadoOCR:
    palabras, salida = [], []
    for n, linea in enumerate(lineas):
        y = n / len(lineas)
        caja = (0.05, y, 0.95, y + 0.5 / len(lineas))
        salida.append(LineaOCR(linea, confianza, caja))
        palabras += [PalabraOCR(p, confianza, (0.05 + 0.1 * i, caja[1], 0.14 + 0.1 * i, caja[3]))
                     for i, p in enumerate(linea.split())]
    return ResultadoOCR("\n".join(lineas), "m", palabras=tuple(palabras), lineas=tuple(salida))


def test_ubica_campos_por_ancla_y_por_forma():
    resultado = _resultado("Yo, identificado con C.C. 1.012.345.678, con NIT 860.069.804-2 solicito",
                           "la calificación del siniestro No. 501234563 radicado ENT20260001234567",
                           "El evento ocurrió el 15/03/2026 Registro 1234567 y pagina 2")
    assert [(u.campo, u.texto) for u in ubicar(resultado)] == [
        ("cedula", "1.012.345.678,"), ("nit", "860.069.804-2"), ("siniestro", "501234563"),
        ("radicado", "ENT20260001234567"), ("fecha", "15/03/2026"), ("numero", "1234567")]


def test_numero_de_cedula_en_documento_fotografiado():
    assert [(u.campo, u.texto) for u in ubicar(_resultado("CEDULA DE CIUDADANIA", "NUMERO 1.372.912.484"))] == [
        ("cedula", "1.372.912.484")]


def test_sin_palabras_alineadas_con_las_lineas_no_ubica():
    resultado = ResultadoOCR("C.C. 1012345678", "m", palabras=(PalabraOCR("C.C.", 0.9, (0, 0, 1, 1)),),
                             lineas=(LineaOCR("C.C. 1012345678", 0.9, (0, 0, 1, 1)),))
    assert ubicar(resultado) == []


@pytest.mark.parametrize("campo,texto,esperado", [
    ("cedula", "1.O12.345.678", None), ("cedula", "1.012.345.678,", "1012345678"),
    ("nit", "860.069.804-2", "860069804-2"), ("nit", "860069804", "860069804"),
    ("fecha", "15/03/2026.", "2026-03-15"), ("fecha", "31/02/2026", None), ("fecha", "29,06,2026", "2026-06-29"),
    ("radicado", "ENT-2026-0001234567", "ENT20260001234567"), ("siniestro", "50", None),
])
def test_normalizar(campo, texto, esperado):
    assert normalizar(campo, texto) == esperado


@pytest.mark.parametrize("campo,valor,esperado", [
    ("nit", "860069804-2", True), ("nit", "860069804-3", False), ("nit", "860069804", False),
    ("cedula", "1012345678", True), ("cedula", "123456789", False), ("siniestro", "501234563", True),
    ("siniestro", "5012", False), ("radicado", "ENT20260001234567", True), ("fecha", "2026-03-15", True),
    ("fecha", "2096-03-15", False), ("numero", "123456", True),
])
def test_valido(campo, valor, esperado):
    assert valido(campo, valor) is esperado


def test_votacion_confirma_corrige_o_deja_dudoso():
    confirmado = CampoLeido("cedula", "1.012.345.678", (0, 0, 1, 1), ("1.012.345.6", "1012345678"))
    votar(confirmado)
    assert (confirmado.estado, confirmado.valor) == ("confirmado", "1012345678")

    corregido = CampoLeido("nit", "860.069.804-3", (0, 0, 1, 1), ("860.069.804-2", "860.069.804-2", "860.069.804-8"))
    votar(corregido)
    assert (corregido.estado, corregido.texto_final) == ("corregido", "860.069.804-2")

    valida_no_se_reemplaza = CampoLeido("siniestro", "1207887179", (0, 0, 1, 1), ("207887179", "207887179"))
    votar(valida_no_se_reemplaza)
    assert valida_no_se_reemplaza.estado == "dudoso" and valida_no_se_reemplaza.texto_final is None

    sin_consenso = CampoLeido("nit", "860.069.804-3", (0, 0, 1, 1), ("860.069.804-2", "860.069.804-5", ""))
    votar(sin_consenso)
    assert sin_consenso.estado == "dudoso" and sin_consenso.valor is None

    empate = CampoLeido("fecha", "31/02/2026", (0, 0, 1, 1), ("28/02/2026", "28/02/2026", "21/02/2026", "21/02/2026"))
    votar(empate)
    assert empate.estado == "dudoso"


def test_relectura_solo_si_la_pagina_es_dudosa_o_el_campo_inseguro():
    seguro, inseguro = ubicar(_resultado("C.C. 1012345678")), ubicar(_resultado("C.C. 1012345678", confianza=0.7))
    assert not necesita_relectura(seguro[0], pagina_dudosa=False)
    assert necesita_relectura(seguro[0], pagina_dudosa=True) and necesita_relectura(inseguro[0], False)
    assert necesita_relectura(ubicar(_resultado("NIT 860069804-3"))[0], pagina_dudosa=False)


@pytest.mark.parametrize("campo,pagina,variantes,propuesta", [
    ("cedula", "10123456789", ("1012345678", "1012345678"), "1012345678"),
    ("fecha", "31/02/2026", ("21/02/2026", "21/02/2026"), "21/02/2026"),
    ("siniestro", "50123456", ("501234563", "501234563"), "501234563"),
])
def test_sin_digito_de_verificacion_la_correccion_es_solo_propuesta(campo, pagina, variantes, propuesta):
    leido = CampoLeido(campo, pagina, (0, 0, 1, 1), variantes)
    votar(leido)
    assert (leido.estado, leido.propuesta, leido.texto_final) == ("propuesto", propuesta, None)


def test_punto_de_fecha_solo_si_forma_una_fecha_valida():
    from radicacion.p1_recepcion.ocr.campos import punto_de_fecha

    assert punto_de_fecha("29,06,2026,") == "29.06.2026,"
    assert punto_de_fecha("3,10,15") == "3,10,15" and punto_de_fecha("31,02,2026") == "31,02,2026"
