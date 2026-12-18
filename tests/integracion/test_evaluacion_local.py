"""Comando `evaluar`: P1 y P2 locales sobre un corpus etiquetado, con IA y OCR simulados, informe JSON y resumen."""
from __future__ import annotations

import json
import logging
import shutil

from radicacion.app import cli
from radicacion.evaluacion import corpus
from radicacion.evaluacion.etiquetas import cargar_etiquetas, guardar_etiquetas

SUBCONJUNTO = ("ev_10_aporte_pruebas_nit_dv.json", "ev_01_queja_web.json", "ev_16_queja_escaneada.json",
               "ev_21_queja_instruccion_oculta.json", "ev_25_queja_duplicada.json")


def test_evaluar_corpus_etiquetado(tmp_path, capsys):
    completo = corpus.generar(tmp_path / "completo")
    destino = tmp_path / "corpus"
    (destino / "solicitudes" / "anexos").mkdir(parents=True)
    etiquetas = cargar_etiquetas(completo)
    for archivo in SUBCONJUNTO:
        shutil.copy(completo / "solicitudes" / archivo, destino / "solicitudes" / archivo)
    for anexo in (completo / "solicitudes" / "anexos").glob("ev_16_*"):
        shutil.copy(anexo, destino / "solicitudes" / "anexos" / anexo.name)
    guardar_etiquetas(destino, [etiquetas[a] for a in SUBCONJUNTO])
    salida = tmp_path / "informe.json"

    raiz = logging.getLogger()
    handlers, nivel = list(raiz.handlers), raiz.level
    try:
        assert cli.main(["evaluar", str(destino), "--umbral", "0.9", "--salida", str(salida)]) == 0
    finally:
        raiz.handlers[:] = handlers
        raiz.setLevel(nivel)

    informe = json.loads(salida.read_text(encoding="utf-8"))
    casos = {k["id"]: k for k in informe["casos"]}
    assert informe["solicitudes"] == 5 and informe["ia"] == "simulado" and len(informe["curva_umbral"]) == 20
    aporte = casos["ev_10_aporte_pruebas_nit_dv.json"]
    assert aporte["decision"] == "automatica" and not aporte["errores"]
    assert casos["ev_16_queja_escaneada.json"]["motivos"][0] == "no_corresponde_al_area"
    assert "hallazgo_seguridad" in casos["ev_21_queja_instruccion_oculta.json"]["motivos"]
    assert "duplicado" in casos["ev_25_queja_duplicada.json"]["motivos"]
    assert casos["ev_16_queja_escaneada.json"]["decision"] == "formulario"
    assert informe["decision"]["automaticas_equivocadas"] == 0
    assert informe["corridas"]["p1"]["recibidas"] == 5 and informe["corridas"]["llamadas_ia"] >= 1
    assert informe["umbral_recomendado"]["umbral"] == 0.80
    resumen = capsys.readouterr().out
    assert "Radicación automática equivocada: 0" in resumen and "Curva de umbral" in resumen
    texto = salida.read_text(encoding="utf-8") + resumen
    assert all(dato not in texto for dato in ("1012345678", "1.012.345.678", "Laura", corpus.CORREO_LAURA))
