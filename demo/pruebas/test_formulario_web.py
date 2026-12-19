import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from demo.formulario_web import FormularioWeb
from radicacion.adaptadores.fuente_formulario_web import RadicadoWeb

AHORA = datetime(2026, 12, 3, 12, tzinfo=UTC)


class _Replica:
    def __init__(self, falla=False):
        self.falla, self.pedidos = falla, []

    def recientes(self, desde, hasta, usuario_web=None):
        self.pedidos.append((desde, hasta, usuario_web))
        if self.falla:
            raise RuntimeError("sin red")
        return [RadicadoWeb(numero="ENT-ML-1", fecha=AHORA, tipo_solicitud="Aporte de pruebas",
                            correo_remitente="ana@ficticio.example", faltantes=["Tipo de evento"])]


class _Motor:
    def __init__(self, escritos):
        self._e = escritos

    def escritos(self):
        return self._e


def _escrito(correo, llegada):
    return SimpleNamespace(original=SimpleNamespace(remitente=correo, asunto="Pruebas", fecha=llegada), llegada=llegada)


def test_cruza_con_correos_del_buzon_en_72_horas_y_no_escribe():
    motor = _Motor({"c1": _escrito("ANA@ficticio.example", AHORA - timedelta(hours=5)),
                    "c2": _escrito("ana@ficticio.example", AHORA - timedelta(hours=80)),
                    "c3": _escrito("otra@ficticio.example", AHORA)})
    replica = _Replica()
    web = FormularioWeb(motor, replica, dias=3, usuario_web=7, reloj=lambda: AHORA)
    web.refrescar()
    estado = web.estado()
    assert replica.pedidos == [(AHORA - timedelta(days=3), AHORA, 7)]
    assert estado["total"] == 1 and estado["error"] is None and estado["al_dia"]
    item = estado["lista"][0]
    assert item["numero"] == "ENT-ML-1" and item["fecha"] == AHORA.isoformat()
    assert [c["caso"] for c in item["correos"]] == ["c1"] and item["correos"][0]["horas"] == 5.0


def test_falla_de_consulta_deja_aviso_sencillo():
    web = FormularioWeb(_Motor({}), _Replica(falla=True), reloj=lambda: AHORA)
    web.refrescar()
    estado = web.estado()
    assert estado["lista"] == [] and "gestor documental" in estado["error"] and not estado["cargando"]


class _Colgada(_Replica):
    def __init__(self):
        super().__init__()
        self.suelta = threading.Event()

    def recientes(self, desde, hasta, usuario_web=None):
        if not self.pedidos:
            self.pedidos.append(None)
            self.suelta.wait(10)
            return []
        return super().recientes(desde, hasta, usuario_web)


def test_consulta_que_no_responde_termina_en_aviso_y_el_reintento_trae_la_lista():
    replica = _Colgada()
    web = FormularioWeb(_Motor({}), replica, reloj=lambda: AHORA, cada_s=60)
    web._limite = 0.2
    web.iniciar()
    _hasta(lambda: web.estado()["error"] is not None)
    estado = web.estado()
    assert "tardando" in estado["error"] and not estado["cargando"] and estado["lista"] == []
    web.reintentar()
    _hasta(lambda: web.estado()["total"] == 1)
    replica.suelta.set()
    time.sleep(0.1)
    estado = web.estado()
    assert estado["error"] is None and estado["al_dia"] and [m["numero"] for m in estado["lista"]] == ["ENT-ML-1"]


def _hasta(condicion, limite: float = 5) -> None:
    fin = time.monotonic() + limite
    while not condicion():
        assert time.monotonic() < fin
        time.sleep(0.01)
