from __future__ import annotations

import threading
import time
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta
from radicacion.p1_recepcion.pipeline import ProyectoRecepcion
from radicacion.servicio.api import Servicio, crear_api
from radicacion.servicio.flujo import Ciclo, Flujo
from tests.unit.test_servicio_api import _Falso
from tests.unit.test_servicio_flujo import _analizados, _cfg, _correo, _hasta

pytestmark = pytest.mark.seguridad


def _anidado(niveles: int) -> bytes:
    interior = EmailMessage()
    interior.set_content("Solicito la calificación de pérdida de capacidad laboral.")
    for _ in range(niveles):
        exterior = EmailMessage()
        exterior.make_mixed()
        exterior.attach(interior)
        interior = exterior
    interior["From"], interior["Subject"] = "atacante@correo-ajeno.example", "Anidado"
    return bytes(interior)


def test_un_turno_que_no_avanza_deja_de_reportarse_disponible_y_la_espera_no_cuenta(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, recepcion_intervalo_s=3.0)
    atascar, soltar = threading.Event(), threading.Event()
    recibir = Flujo.recibir

    def vuelta(flujo, presupuesto):
        if atascar.is_set():
            soltar.wait(60)
            return False
        return recibir(flujo, presupuesto)

    monkeypatch.setattr(Flujo, "recibir", vuelta)
    servicio = Servicio(cfg, procesador=_Falso())
    for ciclo in servicio.flujo.ciclos:
        monkeypatch.setattr(ciclo, "_atasco_s", 1.5)
    with TestClient(crear_api(cfg, servicio)) as cliente:
        try:
            _hasta(lambda: servicio.flujo.recepcion.vueltas > 0 and servicio.flujo.analisis.vueltas > 0)
            time.sleep(2.0)
            assert cliente.get("/salud").status_code == 200
            atascar.set()
            _hasta(lambda: cliente.get("/salud").status_code == 503, 20)
            listo = cliente.get("/listo")
            tareas = listo.json()["tareas"]
            assert listo.status_code == 503 and tareas["recepcion"]["estado"] == "atascada"
            assert tareas["analisis"]["estado"] != "atascada"
            atascar.clear()
            soltar.set()
            _hasta(lambda: cliente.get("/salud").status_code == 200, 20)
        finally:
            soltar.set()


def test_una_vuelta_larga_que_va_atendiendo_no_es_un_atasco():
    class Candado:
        def adquirir_candado(self, job, corrida, ttl):
            return True

        def renovar_candado(self, job, corrida, ttl):
            return True

        def liberar_candado(self, job, corrida):
            return None

    fin = threading.Event()

    def vuelta(presupuesto) -> bool:
        limite = time.monotonic() + 1.5
        while time.monotonic() < limite and presupuesto.alcanza(0.0):
            time.sleep(0.05)
        fin.set()
        return False

    ciclo = Ciclo("recepcion", "p1", Candado(), vuelta, 60.0, 30.0, atasco_s=0.4)
    ciclo.iniciar()
    try:
        vistos = []
        while not fin.wait(0.05):
            vistos.append(ciclo.atascado)
        assert vistos and not any(vistos) and not ciclo.atascado
    finally:
        ciclo.interrumpir()
        ciclo.esperar(5)


def test_un_correo_que_hace_fallar_la_lectura_va_a_revision_una_vez_y_el_buzon_sigue(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    (cfg.dir_entrada / "a_profundo.eml").write_bytes(_anidado(80))
    venenos = {"Memoria": MemoryError("bomba"), "Recursion": RecursionError("bucle"), "Valor": ValueError("x" * 50)}
    for nombre in venenos:
        m = EmailMessage()
        m["From"], m["Subject"] = "atacante@correo-ajeno.example", f"Veneno {nombre}"
        m.set_content("Solicito la calificación de pérdida de capacidad laboral.")
        (cfg.dir_entrada / f"b_{nombre.lower()}.eml").write_bytes(bytes(m))
    _correo(cfg, 9)
    leer, intentos = ProyectoRecepcion.leer, []

    def envenenada(p1, solicitud_id, *a, **k):
        asunto = p1.kb.obtener_solicitud(solicitud_id).asunto or ""
        for nombre, error in venenos.items():
            if asunto == f"Veneno {nombre}":
                intentos.append(nombre)
                raise error
        return leer(p1, solicitud_id, *a, **k)

    monkeypatch.setattr(ProyectoRecepcion, "leer", envenenada)
    servicio = Servicio(cfg, procesador=_Falso())
    with TestClient(crear_api(cfg, servicio)) as cliente:
        _hasta(lambda: _analizados(servicio.flujo.p2.kb))
        vueltas = servicio.flujo.recepcion.vueltas
        _hasta(lambda: servicio.flujo.recepcion.vueltas >= vueltas + 2)
        assert cliente.get("/salud").status_code == 200
        tarea = cliente.get("/listo").json()["tareas"]["recepcion"]
        assert tarea["estado"] in ("con_turno", "en_espera") and not tarea["fallando"]
    desenlaces = FuenteCarpeta(cfg.dir_entrada).desenlaces()
    revision = {k.removeprefix("archivo:"): v["revision"] for k, v in desenlaces.items() if v.get("revision")}
    assert revision == {"a_profundo.eml": "mime_demasiado_profundo", "b_memoria.eml": "MemoryError",
                        "b_recursion.eml": "RecursionError", "b_valor.eml": "ValueError"}
    assert sorted(intentos) == ["Memoria", "Recursion", "Valor"]
    assert not desenlaces["archivo:correo9.eml"].get("revision")
    assert not list(FuenteCarpeta(cfg.dir_entrada).pendientes())
