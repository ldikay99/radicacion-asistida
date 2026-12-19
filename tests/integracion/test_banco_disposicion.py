from __future__ import annotations

import shutil

import pytest

from radicacion.config import Config
from radicacion.evaluacion import banco_disposicion, banco_ocr
from radicacion.evaluacion.banco_paginas import fuentes_disponibles

_CFG = Config()
pytestmark = pytest.mark.skipif(
    shutil.which("tesseract") is None or not fuentes_disponibles()
    or _CFG.idioma_tesseract not in banco_ocr.idiomas_tesseract(_CFG)[1],
    reason="requiere Tesseract con el idioma configurado y las fuentes DejaVu")


def test_pares_de_cedulas_formularios_y_tablas_sinteticos():
    lista = banco_disposicion.muestras(1, tarjeta=("limpio", "jpeg_1", "desenfoque_1"), hoja=("fotocopia_1",),
                                       otros=("limpio",))
    informe = banco_disposicion.ejecutar(_CFG, lista=lista)
    cedula = informe["resumen"]["cedula"]
    assert cedula["pares_recuperados"] >= 0.95 * cedula["pares"], banco_disposicion.texto(informe)
    assert cedula["sexo_recuperado"] >= 0.95 * cedula["sexo"], banco_disposicion.texto(informe)
    formulario = informe["resumen"]["formulario"]
    assert formulario["pares_recuperados"] >= 0.9 * formulario["pares"], banco_disposicion.texto(informe)
    assert informe["resumen"]["tabla"]["filas_recuperadas"] >= 1, banco_disposicion.texto(informe)
    paginas = informe["resumen"]["paginas"]
    assert paginas["pares_recuperados"] >= 0.9 * paginas["pares"], banco_disposicion.texto(informe)
    assert not any(t["citas_fuera_de_pagina"] for t in informe["resumen"].values()), banco_disposicion.texto(informe)
