"""Banco de OCR: el perfil rápido con Tesseract real no empeora frente a la línea base versionada."""
from __future__ import annotations

import shutil

import pytest

from radicacion.config import Config
from radicacion.evaluacion import banco_ocr
from radicacion.evaluacion.banco_paginas import fuentes_disponibles

_CFG = Config()
pytestmark = pytest.mark.skipif(
    shutil.which("tesseract") is None or not fuentes_disponibles()
    or _CFG.idioma_tesseract not in banco_ocr.idiomas_tesseract(_CFG)[1],
    reason="requiere Tesseract con el idioma configurado y las fuentes DejaVu")


def test_perfil_rapido_sin_regresiones_globales_frente_a_la_linea_base():
    informe = banco_ocr.ejecutar("rapido", _CFG)
    comparacion = banco_ocr.comparar_con_linea_base(informe, estricta=False)
    assert comparacion is not None, "la línea base no tiene el perfil rápido"
    assert comparacion["modo"] == "global"
    assert informe["paginas"] == len(banco_ocr.tareas("rapido"))
    assert informe["global"]["memoria_trabajador_pico_mb"], "no se midió el trabajador aislado"
    assert not comparacion["regresiones"], "\n" + banco_ocr.texto(informe, comparacion)
