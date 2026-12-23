from __future__ import annotations

from demo import motor
from radicacion.adaptadores.ejemplos_sqlite import EjemplosSQLite
from radicacion.config import Config


def test_el_analisis_de_la_demo_usa_el_indice_de_parecidos_solo_con_la_ia_real(tmp_path, monkeypatch):
    monkeypatch.setenv("RAD_AMBIENTE", "local")
    monkeypatch.setattr(motor, "_HISTORICOS", {})
    EjemplosSQLite(tmp_path / "ejemplos.db").cerrar()
    base = Config(ambiente="local", ejemplos_clasificacion=True, ruta_ejemplos=tmp_path / "ejemplos.db")
    real = base.model_copy(update={"proveedor_ia": "gemini"})
    assert motor._historicos(real) is not None
    assert motor._historicos(real) is motor._historicos(real)
    assert motor._historicos(base.model_copy(update={"proveedor_ia": "simulado"})) is None
    assert motor._historicos(real.model_copy(update={"ejemplos_clasificacion": False})) is None
