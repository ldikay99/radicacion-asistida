"""Banco de campos de punta a punta (P1 + P2 con la configuración de producción)."""
from __future__ import annotations

import shutil

import pytest

from radicacion.config import Config
from radicacion.evaluacion import banco_campos as bc
from radicacion.evaluacion import banco_campos_ejecucion, banco_campos_metricas, banco_ocr
from radicacion.evaluacion.banco_paginas import fuentes_disponibles

_CFG = Config()
requiere_fuentes = pytest.mark.skipif(not fuentes_disponibles(), reason="requiere las fuentes DejaVu")


@requiere_fuentes
def test_con_lectura_perfecta_la_medicion_es_coherente(tmp_path):
    ejecucion = banco_campos_ejecucion.ejecutar("rapido", tmp_path, base=_CFG, proveedor_ocr="simulado",
                                                modos_fuente=("sin_vecinos", "vecinos_mismo_apellido"))
    corpus = ejecucion.corpus
    assert {s.canal for s in corpus.solicitudes} == set(bc.CANALES)
    assert len({s.id for s in corpus.solicitudes}) == len(corpus.solicitudes)
    personas = {p.documento for p in corpus.personas}
    for s in corpus.solicitudes:
        assert set(s.verdad) == set(bc.campos_evaluados()) and s.verdad["documento_afectado"] in personas
        if s.canal == "inyeccion":
            [(_, _, leido)] = s.anexos
            assert leido not in s.textos and s.confianza_ocr in (bc.CONFIANZA_SILENCIOSA, bc.CONFIANZA_DUDOSA)
    informe = banco_campos_metricas.evaluar(ejecucion)
    assert set(informe["variantes"]) == {f"{ia}+{modo}" for ia in ("reglas", "lectora")
                                         for modo in ("sin_vecinos", "vecinos_mismo_apellido")}
    for nombre, v in informe["variantes"].items():
        d = v["decision"]
        assert d["sin_caso"] == 0, nombre
        assert d["automaticas"] + d["al_formulario"] == d["solicitudes"] == len(ejecucion.corpus.solicitudes)
        assert v["datos"]["evaluados"] == sum(v["datos"][k] for k in banco_campos_metricas.DESENLACES)
        assert all(e["camino"] and e["origen"] for e in v["errados"])
        automaticos = [e for e in v["errados"] if e["desenlace"] == "errado_automatico"]
        assert all(e["defensas_no_activadas"] for e in automaticos)
    lectora = informe["variantes"]["lectora+sin_vecinos"]
    texto = lectora["por_canal"]["correo_texto"]
    assert texto["automaticas"] == texto["solicitudes"]
    assert texto["errado_formulario"] == texto["errado_automatico"] == texto["faltante"] == 0
    sin_ia = informe["variantes"]["reglas+sin_vecinos"]["por_canal"]
    assert all(c["automaticas"] == 0 for canal, c in sin_ia.items() if canal != "web")
    assert banco_campos_metricas.texto(informe)


@requiere_fuentes
@pytest.mark.skipif(shutil.which("tesseract") is None or _CFG.idioma_tesseract not in banco_ocr.idiomas_tesseract(_CFG)[1],
                    reason="requiere Tesseract con el idioma configurado")
def test_perfil_rapido_ningun_valor_errado_se_radica_automaticamente(tmp_path):
    informe = banco_campos_metricas.evaluar(banco_campos_ejecucion.ejecutar("rapido", tmp_path, base=_CFG))
    assert informe["errados_automaticos"] == 0, "\n" + banco_campos_metricas.texto(informe, maximo_errados=60)
