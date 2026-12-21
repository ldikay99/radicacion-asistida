from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from demo.llaves import Llaves
from demo.radicacion_real import NoSeRadica, RadicacionReal, Registro
from radicacion.dominio.modelos import TipoGestion
from tests.unit import sgdea_apoyo as apoyo
from tests.unit.p2_apoyo import MOTOR, TEXTO_PQRD, entorno, registrar


def test_la_radicacion_manual_no_envia_un_tipo_no_activo(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_PQRD])
    assert e.p2.analizar(sid).sugerencia.tipo_gestion == TipoGestion.PQRD
    pedidos = []
    real = RadicacionReal(Llaves(tmp_path / "interruptores.jsonl"), Registro(tmp_path / "radicaciones.json"),
                          apoyo.config(), 77, transporte=httpx.MockTransport(lambda r: pedidos.append(r)))
    with pytest.raises(NoSeRadica, match="Flujo no activo"):
        real.radicar("caso-1", SimpleNamespace(kb=e.kb), sid, MOTOR.asignar)
    assert pedidos == [] and real.registro.de("caso-1") is None
