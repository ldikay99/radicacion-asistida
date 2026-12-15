"""Cada regla que deduce un dato tiene su explicación en español en la demostración."""
import re
from pathlib import Path

from demo.vista import REGLAS

RAIZ = Path(__file__).resolve().parents[2]


def test_toda_regla_del_codigo_tiene_su_explicacion():
    codigo = (RAIZ / "radicacion" / "p2_analisis" / "capas.py").read_text(encoding="utf-8")
    usadas = set(re.findall(r'self\._derivar\((?:[^()]|\([^()]*\))*?,\s*"([a-z_]+)"\)', codigo, re.S))
    assert len(usadas) >= 14 and usadas <= set(REGLAS), usadas - set(REGLAS)
