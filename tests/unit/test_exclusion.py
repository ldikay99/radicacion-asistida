import logging
import threading
import time

from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
from radicacion.app.exclusion import PresupuestoExclusivo, corrida_exclusiva
from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
from radicacion.transversal.resiliencia import Presupuesto


class Reloj:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class CandadoFalso:
    def __init__(self, respuestas=None) -> None:
        self.respuestas, self.renovaciones = list(respuestas or []), 0
        self.renovado = threading.Event()

    def renovar_candado(self, job, corrida_id, ttl_s):
        self.renovaciones += 1
        self.renovado.set()
        r = self.respuestas.pop(0) if self.respuestas else True
        if isinstance(r, Exception):
            raise r
        return r


def _kb():
    return BaseConocimientoSQLite(":memory:", EmbeddingsLocal())


def _presupuesto(candado, job="p2", ttl=300, reloj=None, **opciones):
    reloj = reloj or Reloj()
    return PresupuestoExclusivo(Presupuesto(1000, reloj), candado, job, "a", ttl, reloj, iniciar=False, **opciones)


def test_segunda_ejecucion_no_trabaja_y_la_primera_libera_al_salir(caplog):
    kb = _kb()
    with corrida_exclusiva(kb, "p2", "a", 600) as propia_a:
        assert propia_a
        with caplog.at_level(logging.INFO), corrida_exclusiva(kb, "p2", "b", 600) as propia_b:
            assert not propia_b
        assert any(getattr(r, "evento", None) == "RAD-P2-OMITIDA" for r in caplog.records)
        with corrida_exclusiva(kb, "p1", "b", 600) as otro_job:
            assert otro_job
    with corrida_exclusiva(kb, "p2", "c", 600) as propia_c:
        assert propia_c


def test_libera_el_candado_aunque_la_corrida_falle():
    kb = _kb()
    try:
        with corrida_exclusiva(kb, "p1", "a", 600):
            raise RuntimeError("falla")
    except RuntimeError:
        pass
    assert kb.adquirir_candado("p1", "b", 600)


def test_consultar_el_presupuesto_no_renueva_el_candado():
    reloj, candado = Reloj(), CandadoFalso()
    p = _presupuesto(candado, reloj=reloj)
    reloj.t = 200
    assert p.alcanza(10) and candado.renovaciones == 0


def test_al_perder_el_candado_se_agota_el_presupuesto_y_alerta(caplog):
    reloj, candado = Reloj(), CandadoFalso([False])
    p = _presupuesto(candado, job="p1", reloj=reloj)
    reloj.t = 100
    with caplog.at_level(logging.WARNING):
        assert p.renovar() is False
    assert p.perdido and p.restante() == 0.0 and not p.alcanza(1) and candado.renovaciones == 1
    assert any(getattr(r, "alerta", None) == "RAD-P1-CANDADO-PERDIDO" for r in caplog.records)
    assert p.renovar() is False and candado.renovaciones == 1


def test_falla_al_renovar_se_tolera_hasta_la_vigencia_menos_el_margen(caplog):
    reloj = Reloj()
    candado = CandadoFalso([ConnectionError("503"), ConnectionError("503"), ConnectionError("503")])
    p = _presupuesto(candado, reloj=reloj, margen_s=50)
    reloj.t = 100
    assert p.renovar() is False and not p.perdido and p.alcanza(10)
    reloj.t = 200
    assert p.renovar() is False and not p.perdido
    reloj.t = 250
    with caplog.at_level(logging.WARNING):
        assert p.renovar() is False
    assert p.perdido and p.restante() == 0.0
    assert any(getattr(r, "alerta", None) == "RAD-P2-CANDADO-PERDIDO" for r in caplog.records)


def test_sin_renovacion_exitosa_el_presupuesto_se_agota_aunque_nadie_renueve():
    reloj, candado = Reloj(), CandadoFalso()
    p = _presupuesto(candado, reloj=reloj, margen_s=50)
    reloj.t = 249
    assert p.alcanza(10)
    reloj.t = 250
    assert p.restante() == 0.0 and p.perdido and candado.renovaciones == 0


def test_renovacion_exitosa_reinicia_el_plazo():
    reloj, candado = Reloj(), CandadoFalso([ConnectionError("503"), True])
    p = _presupuesto(candado, reloj=reloj, margen_s=50)
    reloj.t = 200
    p.renovar()
    reloj.t = 240
    assert p.renovar() is True
    reloj.t = 480
    assert p.alcanza(10) and not p.perdido


def test_el_temporizador_renueva_aunque_el_hilo_principal_este_bloqueado():
    candado = CandadoFalso()
    p = PresupuestoExclusivo(Presupuesto(1000), candado, "p2", "a", 0.3)
    try:
        assert candado.renovado.wait(2)
        assert p.activo and not p.perdido
    finally:
        p.detener()
    assert not p.activo


def test_al_salir_de_la_corrida_se_detiene_el_temporizador_antes_de_liberar():
    kb = _kb()
    with corrida_exclusiva(kb, "p2", "a", 0.3) as propia:
        assert propia
        p = PresupuestoExclusivo(Presupuesto(1000), kb, "p2", "a", 0.3)
        assert p.activo
    assert not p.activo
    time.sleep(0.25)
    assert kb.adquirir_candado("p2", "b", 600)


def test_candado_real_vencido_lo_toma_otra_y_la_primera_lo_pierde():
    kb = _kb()
    assert kb.adquirir_candado("p2", "a", 0.05)
    time.sleep(0.1)
    assert kb.adquirir_candado("p2", "b", 600)
    p = _presupuesto(kb, ttl=0.05)
    assert p.renovar() is False and p.restante() == 0.0 and p.perdido
