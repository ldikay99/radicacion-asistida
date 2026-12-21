from __future__ import annotations

from types import SimpleNamespace

import pytest

from radicacion.adaptadores.ia_fabrica import proveedor
from radicacion.adaptadores.ia_gemini import IAGemini, nivel_de_razonamiento, usa_nivel_de_razonamiento
from radicacion.adaptadores.ocr_fabrica import construir_vision
from radicacion.adaptadores.vision_gemini import VisionGemini
from radicacion.config import Config

types = pytest.importorskip("google.genai.types")


class _Modelos:
    def __init__(self) -> None:
        self.configs: list = []

    def generate_content(self, model, contents, config):
        self.configs.append(config)
        if len(self.configs) == 1 and config.tools:
            llamada = SimpleNamespace(name="leer", args={"id": "f1"})
            return SimpleNamespace(function_calls=[llamada], candidates=[SimpleNamespace(content=types.Content(
                role="model", parts=[types.Part(text="consulto")]))])
        return SimpleNamespace(function_calls=None, text='{"tipo_gestion": "medicina_laboral"}', candidates=[],
                               usage_metadata=None)


def _ia(modelo: str) -> tuple[IAGemini, _Modelos]:
    modelos = _Modelos()
    ia = IAGemini(modelo, "proyecto-sintetico", "us-east1")
    ia._cliente = SimpleNamespace(models=modelos)
    return ia, modelos


_HERRAMIENTAS = SimpleNamespace(razonamiento=(0, None), ejecutar=lambda nombre, argumentos: "texto sintético")


@pytest.mark.parametrize("modelo, esperado", [
    ("gemini-2.5-flash", False), ("gemini-2.0-flash", False), ("gemini-3.8-flash", True),
    ("gemini-3.5-flash-lite", True), ("gemini-4-hydrogen", True), ("", False), ("modelo", False)])
def test_familia_que_pide_nivel_de_razonamiento(modelo, esperado):
    assert usa_nivel_de_razonamiento(modelo) is esperado


def test_equivalencia_de_presupuesto_a_nivel():
    assert [nivel_de_razonamiento(p) for p in (0, 256, 1024, 4096, 8192)] == ["LOW", "LOW", "MEDIUM", "MEDIUM", "HIGH"]


def test_gemini_3_recibe_el_nivel_de_cada_ronda_y_nunca_el_presupuesto():
    ia, modelos = _ia("gemini-3.8-flash")
    ia.generar_con_herramientas("sistema", "usuario", _HERRAMIENTAS)
    ia.generar("sistema", "usuario")
    niveles = [c.thinking_config.thinking_level for c in modelos.configs]
    assert niveles == [types.ThinkingLevel.LOW, types.ThinkingLevel.MEDIUM, types.ThinkingLevel.MEDIUM]
    assert all(c.thinking_config.thinking_budget is None for c in modelos.configs)


def test_gemini_2_5_conserva_el_presupuesto_en_tokens():
    ia, modelos = _ia("gemini-2.5-flash")
    ia.generar_con_herramientas("sistema", "usuario", _HERRAMIENTAS)
    assert [c.thinking_config.thinking_budget for c in modelos.configs] == [0, 1024]
    assert all(c.thinking_config.thinking_level is None for c in modelos.configs)


def test_la_vision_con_gemini_3_usa_el_nivel_mas_bajo():
    modelos = SimpleNamespace(configs=[])
    modelos.generate_content = lambda model, contents, config: (
        modelos.configs.append(config), SimpleNamespace(text='{"texto": "123", "legible": true}'))[1]
    VisionGemini("gemini-3.8-flash", "p", "global", cliente=SimpleNamespace(models=modelos),
                 tipos=types).leer_region(b"\x89PNG", "image/png")
    config = modelos.configs[0].thinking_config
    assert config.thinking_level == types.ThinkingLevel.LOW and config.thinking_budget is None


def test_la_ubicacion_de_la_ia_es_aparte_de_la_region_de_los_vectores():
    base = dict(proveedor_ia="gemini", proyecto_gcp="proyecto-sintetico", proveedor_ocr="tesseract",
                vision_regiones=True)
    por_defecto = Config(**base)
    assert por_defecto.ubicacion_de_ia == por_defecto.region_gcp == "us-east1"
    cfg = Config(**base, ubicacion_ia="global")
    assert (cfg.ubicacion_de_ia, cfg.region_gcp) == ("global", "us-east1")
    assert proveedor(cfg)._region == "global" and construir_vision(cfg)._region == "global"
    with pytest.raises(ValueError):
        Config(**base, ubicacion_ia="global/../x")
