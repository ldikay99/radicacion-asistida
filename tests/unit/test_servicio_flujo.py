from __future__ import annotations

import json
import threading
import time
from email.message import EmailMessage
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from graph_falso import BuzonGraph, mime
from p2_apoyo import TEXTO_ML_CONTROVERSIA, registrar

from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta
from radicacion.adaptadores.fuente_graph import ConfigGraph, FuenteGraph
from radicacion.config import Config
from radicacion.dominio.modelos import EstadoSolicitud
from radicacion.puertos import Cierre, TipoIngreso
from radicacion.servicio.api import Servicio, crear_api
from radicacion.servicio.casos import Casos
from radicacion.servicio.flujo import Flujo
from radicacion.servicio.pantalla import Pantalla
from tests.unit.test_servicio_api import _Falso

ESPERA_S = 90


def _cfg(tmp_path, **cambios) -> Config:
    (tmp_path / "entrada").mkdir(exist_ok=True)
    valores = {"dir_datos": tmp_path / "datos", "dir_entrada": tmp_path / "entrada", "proveedor_ocr": "simulado",
               "proveedor_ia": "simulado", "flujo": True, "recepcion_intervalo_s": 1.0, "pendientes_intervalo_s": 10.0,
               "candado_corrida_s": 30.0, **cambios}
    return Config(**valores)


def _correo(cfg: Config, n: int) -> str:
    m = EmailMessage()
    m["From"], m["Subject"], m["Message-ID"] = f"persona{n}@empresa.example", f"Calificación {n}", f"<m{n}@empresa.example>"
    m.set_content(f"Solicito la calificación de pérdida de capacidad laboral. Cédula 10000000{n}.")
    (cfg.dir_entrada / f"correo{n}.eml").write_bytes(bytes(m))
    return f"archivo:correo{n}.eml"


def _hasta(condicion, limite_s: float = ESPERA_S):
    fin = time.monotonic() + limite_s
    while time.monotonic() < fin:
        if (valor := condicion()):
            return valor
        time.sleep(0.1)
    raise AssertionError("no ocurrió a tiempo")


def _analizados(kb) -> list:
    return [c for c in kb.casos_por_estado(list(EstadoSolicitud), 100)
            if c.estado not in (EstadoSolicitud.RECIBIDA, EstadoSolicitud.EN_ANALISIS) and c.reclamado_por is None]


def test_el_servicio_recibe_lee_y_analiza_el_buzon_solo(tmp_path):
    cfg = _cfg(tmp_path)
    _correo(cfg, 1)
    servicio = Servicio(cfg, procesador=_Falso())
    with TestClient(crear_api(cfg, servicio)) as cliente:
        _hasta(lambda: _analizados(servicio.flujo.p2.kb))
        respuesta = cliente.get("/v1/casos")
    lista = respuesta.json()
    assert respuesta.status_code == 200, lista
    assert len(lista) == 1 and lista[0]["estado"] in {"radicada", "enviada_formulario", "esperando_documento"}
    assert (cfg.dir_entrada / ".procesadas").read_text(encoding="utf-8").split() == ["archivo:correo1.eml"]


def test_dos_instancias_no_toman_el_mismo_correo_ni_el_mismo_caso(tmp_path):
    cfg = _cfg(tmp_path)
    for n in range(1, 5):
        _correo(cfg, n)
    instancias = [Flujo(cfg), Flujo(cfg)]
    a_la_vez, fin = [], threading.Event()

    def vigilar() -> None:
        while not fin.is_set():
            for etapa in ("recepcion", "analisis"):
                if sum(getattr(f, etapa).con_turno for f in instancias) > 1:
                    a_la_vez.append(etapa)
            time.sleep(0.005)

    vigia = threading.Thread(target=vigilar, daemon=True)
    vigia.start()
    for flujo in instancias:
        flujo.iniciar()
    try:
        kb = instancias[0].p2.kb
        casos = _hasta(lambda: c if len(c := _analizados(kb)) == 4 else None)
    finally:
        fin.set()
        for flujo in instancias:
            flujo.detener()
    assert not a_la_vez
    solicitudes = [kb.obtener_solicitud(c.solicitud_id) for c in casos]
    assert sorted(s.id_externo for s in solicitudes) == [f"archivo:correo{n}.eml" for n in range(1, 5)]
    assert not any(s.duplicado_de for s in solicitudes)
    auditoria = instancias[0].p2.auditoria
    for caso in casos:
        acciones = [(e.etapa, e.accion) for e in auditoria.eventos(caso.solicitud_id)]
        assert acciones.count(("p2.recuperacion", "contexto_armado")) == 1
        assert acciones.count(("p2.radicacion", "radicado_recibido")) <= 1


def test_al_apagarse_suelta_el_turno_y_devuelve_el_correo_en_curso(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    correo = _correo(cfg, 1)
    flujo = Flujo(cfg)
    leyendo, seguir = threading.Event(), threading.Event()
    descargar = FuenteCarpeta.descargar

    def lento(fuente, mensaje):
        leyendo.set()
        seguir.wait(ESPERA_S)
        return descargar(fuente, mensaje)

    monkeypatch.setattr(FuenteCarpeta, "descargar", lento)
    flujo.iniciar()
    try:
        assert leyendo.wait(ESPERA_S) and flujo.recepcion.con_turno
        inicio = time.monotonic()
        flujo.detener(espera_s=0.5)
        assert time.monotonic() - inicio < 5
        assert not flujo.recepcion.con_turno and not flujo.analisis.con_turno
        assert flujo.p1.kb.adquirir_candado("p1", "otra-instancia", 30)
        assert flujo.p2.kb.adquirir_candado("p2", "otra-instancia", 30)
        reintentos = json.loads((cfg.dir_entrada / ".reintentos.json").read_text(encoding="utf-8"))
        assert reintentos == {correo: 1} and correo in {m.id_externo for m in FuenteCarpeta(cfg.dir_entrada).pendientes()}
    finally:
        seguir.set()
    _hasta(lambda: not flujo.recepcion.vivo, 10)
    vueltas = flujo.recepcion.vueltas
    time.sleep(cfg.recepcion_intervalo_s * 2)
    assert flujo.recepcion.vueltas == vueltas and not flujo.recepcion.con_turno


def test_salud_y_listo_reflejan_el_buzon_y_el_apagado(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    servicio = Servicio(cfg, procesador=_Falso())
    caido = threading.Event()
    caido.set()
    pendientes = FuenteCarpeta.pendientes

    def listar(fuente, limite=20):
        if caido.is_set():
            raise ConnectionError("buzón sin respuesta")
        yield from pendientes(fuente, limite)

    def comprobar(_fuente):
        if caido.is_set():
            raise ConnectionError("buzón sin respuesta")

    monkeypatch.setattr(FuenteCarpeta, "pendientes", listar)
    monkeypatch.setattr(FuenteCarpeta, "comprobar", comprobar)
    with TestClient(crear_api(cfg, servicio)) as cliente:
        _hasta(lambda: servicio.flujo.recepcion.vueltas > 0)
        caida = cliente.get("/listo")
        assert caida.status_code == 503 and caida.json()["componentes"]["buzon"] == "falla"
        assert cliente.get("/salud").status_code == 200
        caido.clear()
        _hasta(lambda: cliente.get("/listo").status_code == 200)
        listo = cliente.get("/listo").json()
        assert listo["componentes"] == {"registro": "ok", "buzon": "ok", "base_conocimiento": "ok", "ia": "ok"}
        assert {n: (t["estado"], t["fallando"]) for n, t in listo["tareas"].items()} == {
            "recepcion": ("con_turno", False), "analisis": ("con_turno", False)}
        servicio.interrumpir()
        assert cliente.get("/salud").status_code == 503 and cliente.get("/listo").status_code == 503


@pytest.mark.parametrize("ms_auth", [None, "http://ms-auth.example:8080"])
def test_sin_flujo_el_servicio_no_lee_el_buzon(tmp_path, ms_auth, monkeypatch):
    monkeypatch.setattr("radicacion.app.contenedor.exigir_servicio", lambda cfg: None)
    cfg = _cfg(tmp_path, flujo=False, ms_auth_url=ms_auth)
    _correo(cfg, 1)
    servicio = Servicio(cfg, procesador=_Falso())
    assert servicio.flujo is None and servicio.casos is None
    with TestClient(crear_api(cfg, servicio)) as cliente:
        assert cliente.get("/listo").json() == {"estado": "listo", "componentes": {"registro": "ok"}, "tareas": {}}
        assert cliente.get("/v1/casos").status_code == 404


def test_una_vuelta_que_falla_queda_anotada_y_la_tarea_sigue_sola(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _correo(cfg, 1)
    recibir, fallas = Flujo.recibir, []

    def a_veces(flujo, presupuesto):
        if not fallas:
            fallas.append(1)
            raise RuntimeError("falla de prueba")
        return recibir(flujo, presupuesto)

    monkeypatch.setattr(Flujo, "recibir", a_veces)
    servicio = Servicio(cfg, procesador=_Falso())
    with TestClient(crear_api(cfg, servicio)) as cliente:
        _hasta(lambda: _analizados(servicio.flujo.p2.kb))
        tarea = cliente.get("/listo").json()["tareas"]["recepcion"]
    assert fallas and tarea["ultima_falla"] and not tarea["fallando"] and tarea["estado"] == "con_turno"
    anotadas = [(e.etapa, e.accion, e.detalle) for e in servicio.flujo.p2.auditoria.eventos("")]
    assert ("servicio.flujo", "tarea_interrumpida", {"tarea": "recepcion", "error": "RuntimeError"}) in anotadas


def test_recien_desplegado_analiza_todo_pero_no_radica_ni_mueve(tmp_path):
    cfg = _cfg(tmp_path)
    servicio = Servicio(cfg, procesador=_Falso())
    c = servicio.flujo.p2
    with TestClient(crear_api(cfg, servicio)) as cliente:
        sid = registrar(c.kb, [TEXTO_ML_CONTROVERSIA])
        caso = _hasta(lambda: next((k for k in _analizados(c.kb) if k.solicitud_id == sid), None))
        interruptores = cliente.get("/v1/interruptores").json()
    assert interruptores == {"automatico": False, "radicar": False, "mover": False}
    assert caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO and c.sgdea.llamadas == 0
    assert "asignacion_automatica_desactivada" in caso.motivos_revision

    buzon = BuzonGraph()
    buzon.agregar("m1", mime("Calificación"))
    fuente = FuenteGraph(ConfigGraph(tenant_id="t", client_id="c", client_secret="s", buzon="buzon@ejemplo.co",
                                     carpeta_entrada="entrada", carpeta_procesadas="procesadas"),
                         buzon.cliente(), dormir=lambda _s: None, reloj=lambda: buzon.ahora,
                         mover=lambda: servicio.flujo.parametros.obtener("mover_correos"))
    mensaje = fuente.reclamar(next(fuente.pendientes()))
    assert fuente.cerrar(mensaje, Cierre(TipoIngreso.NUEVA, solicitud_id=sid)) == mensaje.id_externo
    assert not buzon.movidos and buzon.mensajes["m1"].carpeta == "entrada"


def test_con_automatico_y_radicar_encendidos_radica_lo_que_alcanza_el_umbral(tmp_path):
    cfg = _cfg(tmp_path)
    cfg.dir_datos.mkdir(parents=True)
    (cfg.dir_datos / "parametros.json").write_text(
        json.dumps({"proceso_automatico": True, "radicar_activo": True}), encoding="utf-8")
    servicio = Servicio(cfg, procesador=_Falso())
    c = servicio.flujo.p2
    with TestClient(crear_api(cfg, servicio)):
        sid = registrar(c.kb, [TEXTO_ML_CONTROVERSIA])
        caso = _hasta(lambda: next((k for k in _analizados(c.kb) if k.solicitud_id == sid), None))
    assert caso.estado == EstadoSolicitud.RADICADA and c.sgdea.llamadas == 1


def test_varios_correos_a_la_vez_y_uno_pesado_no_frena_a_los_que_llegan(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, casos_a_la_vez=3)
    pesado = _correo(cfg, 1)
    seguir, a_la_vez, dentro, candado = threading.Event(), [0], [0], threading.Lock()
    descargar = FuenteCarpeta.descargar

    def lento(fuente, mensaje):
        with candado:
            dentro[0] += 1
            a_la_vez[0] = max(a_la_vez[0], dentro[0])
        try:
            if mensaje.id_externo == pesado:
                seguir.wait(ESPERA_S)
            else:
                time.sleep(0.3)
            return descargar(fuente, mensaje)
        finally:
            with candado:
                dentro[0] -= 1

    monkeypatch.setattr(FuenteCarpeta, "descargar", lento)
    flujo = Flujo(cfg)
    flujo.iniciar()
    try:
        _hasta(lambda: [m.id_externo for m in flujo.leyendo()] == [pesado])
        for n in range(2, 6):
            _correo(cfg, n)
        _hasta(lambda: len(_analizados(flujo.p2.kb)) == 4)
        assert pesado in {m.id_externo for m in flujo.leyendo()} and a_la_vez[0] == 3
        grupos = {}
        for i in Pantalla(SimpleNamespace(casos=Casos(flujo, None), flujo=flujo,
                                                  registro=SimpleNamespace(ultimo=lambda clave: None))).bandeja(50, "")["bandeja"]:
            grupos.setdefault("en_curso" if i["en_curso"] else "hecho" if i["resultado"] else "falta", []).append(i["id"])
        assert grupos["en_curso"] == [f"correo:{pesado}"] and len(grupos["hecho"]) == 4 and "falta" not in grupos
        seguir.set()
        _hasta(lambda: len(_analizados(flujo.p2.kb)) == 5)
        _hasta(lambda: flujo.cupos.en_uso == 0)
    finally:
        seguir.set()
        flujo.detener()


def test_los_analisis_van_a_la_vez_y_cada_caso_una_sola_vez(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, casos_a_la_vez=4)
    for n in range(1, 7):
        _correo(cfg, n)
    flujo = Flujo(cfg)
    analizar, vistos, dentro, maximo, candado = flujo.p2.p2.analizar, [], [0], [0], threading.Lock()

    def contado(sid, version=None):
        with candado:
            vistos.append(sid)
            dentro[0] += 1
            maximo[0] = max(maximo[0], dentro[0])
        try:
            time.sleep(0.5)
            return analizar(sid, version)
        finally:
            with candado:
                dentro[0] -= 1

    monkeypatch.setattr(flujo.p2.p2, "analizar", contado)
    flujo.iniciar()
    try:
        _hasta(lambda: len(_analizados(flujo.p2.kb)) == 6)
    finally:
        flujo.detener()
    assert len(vistos) == len(set(vistos)) == 6 and 1 < maximo[0] <= 4
