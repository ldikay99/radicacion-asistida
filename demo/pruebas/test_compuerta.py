from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from demo.llaves import RADICAR, Llaves
from demo.radicacion_real import RADICADO, NoSeRadica, RadicacionReal, Registro
from radicacion.dominio.modelos import TipoGestion
from tests.unit import sgdea_apoyo as apoyo
from tests.unit.p2_apoyo import CATALOGO, MOTOR, TEXTO_PQRD, entorno, registrar

CORREGIDOS = {k: v for k, v in apoyo.VALORES.items() if k not in ("tipo_tramite", "tipo_solicitud")}


def _real(tmp_path, transporte):
    llaves = Llaves(tmp_path / "interruptores.jsonl")
    llaves.poner(RADICAR, True)
    return RadicacionReal(llaves, Registro(tmp_path / "radicaciones.json"), apoyo.config(), 77, transporte=transporte)


def _no_corresponde(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_PQRD])
    assert e.p2.analizar(sid).sugerencia.tipo_gestion == TipoGestion.PQRD
    return e, sid, SimpleNamespace(kb=e.kb, originales=apoyo.almacen(tmp_path), catalogo=CATALOGO, auditoria=e.auditoria)


def test_la_radicacion_manual_pide_el_tipo_de_solicitud_si_la_ia_dijo_que_no_corresponde(tmp_path):
    e, sid, ensamblado = _no_corresponde(tmp_path)
    pedidos = []
    real = _real(tmp_path, httpx.MockTransport(lambda r: pedidos.append(r)))
    with pytest.raises(NoSeRadica, match="Elija el tipo de solicitud"):
        real.radicar("caso-1", ensamblado, sid, MOTOR.asignar)
    with pytest.raises(NoSeRadica, match="no existe"):
        real.radicar("caso-1", ensamblado, sid, MOTOR.asignar, tipo_solicitud="inventado")
    assert pedidos == [] and real.registro.de("caso-1") is None


def test_la_persona_radica_lo_que_la_ia_dijo_que_no_corresponde_una_sola_vez(tmp_path):
    e, sid, ensamblado = _no_corresponde(tmp_path)
    gestor = apoyo.SGDEAFalso()
    real = _real(tmp_path, httpx.MockTransport(gestor))
    hecho = real.radicar("caso-1", ensamblado, sid, MOTOR.asignar, ediciones=CORREGIDOS,
                         tipo_solicitud="determinacion_origen")
    assert hecho["estado"] == RADICADO and len(gestor.a("POST", apoyo.RUTA_RADICAR)) == 1
    assert hecho["decision"] == {"persona": "radicador", "decision": "radicar", "tipo_gestion": "medicina_laboral",
                                 "subtipo": "determinacion_origen", "ia_tipo_gestion": "pqrd",
                                 "ia_subtipo": e.kb.obtener_caso(sid).sugerencia.subtipo, "ia_no_corresponde": True}
    with pytest.raises(NoSeRadica, match="ya se radicó"):
        real.radicar("caso-1", ensamblado, sid, MOTOR.asignar, ediciones=CORREGIDOS,
                     tipo_solicitud="determinacion_origen")
    assert len(gestor.a("POST", apoyo.RUTA_RADICAR)) == 1
