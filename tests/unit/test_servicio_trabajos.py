"""Toma de casos, turnos y avance del microservicio."""
from __future__ import annotations

import threading
import time
from collections import Counter

import pytest

from radicacion.config import Config
from radicacion.servicio.gestor import Gestor
from radicacion.servicio.trabajos import Estado, Prioridad
from radicacion.transversal import avance


@pytest.fixture()
def abrir(servicio_en, tmp_path):
    """Cada llamada abre el mismo registro como lo haría otro servidor."""
    cfg = Config(dir_datos=tmp_path)

    def nuevo(**opciones):
        if servicio_en == "sqlite":
            from radicacion.adaptadores.registro_sqlite import TrabajosSQLite
            return TrabajosSQLite(tmp_path / "t.db", **opciones)
        from google.cloud import firestore

        from radicacion.adaptadores.registro_firestore import TrabajosFirestore
        return TrabajosFirestore(firestore.Client(project=cfg.proyecto_gcp), **opciones)
    return nuevo


def _a_la_vez(n: int, funcion) -> list:
    salida, barrera = [None] * n, threading.Barrier(n)

    def uno(k: int) -> None:
        barrera.wait()
        salida[k] = funcion()
    hilos = [threading.Thread(target=uno, args=(k,)) for k in range(n)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    return salida


def test_cien_clics_a_la_vez_crean_un_solo_trabajo(abrir):
    registro = abrir()
    pedidos = _a_la_vez(100, lambda: registro.solicitar("caso", "h", Prioridad.PERSONA))
    assert len({t.id for t, _ in pedidos}) == 1 and sum(nuevo for _, nuevo in pedidos) == 1


def test_cien_clics_desde_dos_servidores_procesan_una_sola_vez(abrir):
    veces = Counter()

    def atender(trabajo):
        veces[trabajo.clave] += 1
        time.sleep(0.2)
    gestores = [Gestor(abrir(), atender, personas=4) for _ in range(2)]
    turno = iter(range(1000))
    pedidos = _a_la_vez(100, lambda: gestores[next(turno) % 2].solicitar("caso", "h"))
    hecho = gestores[0].esperar(pedidos[0][0].id, 10)
    assert veces == {"caso": 1} and {t.id for t, _ in pedidos} == {hecho.id}
    otra_vez = _a_la_vez(100, lambda: gestores[next(turno) % 2].solicitar("caso", "h", despues_de=hecho.id))
    gestores[0].esperar(otra_vez[0][0].id, 10)
    assert veces == {"caso": 2} and len({t.id for t, _ in otra_vez}) == 1
    for g in gestores:
        g.detener()


def test_contenido_nuevo_reemplaza_y_el_anterior_ya_no_puede_escribir(abrir):
    registro = abrir()
    viejo, _ = registro.solicitar("caso", "h1", Prioridad.PERSONA)
    toma = registro.tomar(Prioridad.PERSONA)
    nuevo, creado = registro.solicitar("caso", "h2", Prioridad.PERSONA)
    assert creado and registro.trabajo(viejo.id).estado == Estado.REEMPLAZADO
    assert not registro.anotar(toma, [("x", 0.0, {})]) and not registro.terminar(toma, Estado.TERMINADO)
    assert registro.activo("caso").id == nuevo.id


def test_un_proceso_caido_devuelve_el_caso_y_no_puede_terminarlo_despues(abrir):
    hora = [1000.0]
    registro = abrir(vencimiento_s=60, max_intentos=2, reloj=lambda: hora[0])
    trabajo, _ = registro.solicitar("caso", "h", Prioridad.PERSONA)
    caida = registro.tomar(Prioridad.PERSONA)
    assert registro.tomar(Prioridad.PERSONA) is None
    hora[0] += 61
    relevo = registro.tomar(Prioridad.PERSONA)
    assert relevo.trabajo.id == trabajo.id and relevo.trabajo.intentos == 2
    assert not registro.latir(caida) and not registro.terminar(caida, Estado.TERMINADO) and registro.latir(relevo)
    hora[0] += 61
    assert registro.tomar(Prioridad.PERSONA) is None
    assert (registro.trabajo(trabajo.id).estado, registro.trabajo(trabajo.id).error) == (Estado.FALLIDO, "intentos_agotados")


def test_quien_lo_pide_en_persona_lo_saca_del_turno_de_fondo(abrir):
    registro = abrir()
    a, _ = registro.solicitar("a", "h", Prioridad.FONDO)
    b, _ = registro.solicitar("b", "h", Prioridad.FONDO)
    assert (registro.antes(a.id), registro.antes(b.id)) == (0, 1)
    mismo, nuevo = registro.solicitar("b", "h", Prioridad.PERSONA)
    assert mismo.id == b.id and not nuevo and registro.antes(b.id) == 0
    assert registro.tomar(Prioridad.PERSONA).trabajo.id == b.id


def test_los_casos_avanzan_a_la_vez_y_cada_avance_queda_en_el_suyo(abrir):
    juntos = threading.Barrier(3, timeout=10)

    def atender(trabajo):
        juntos.wait()
        for k in range(20):
            avance.emitir("paso", caso=trabajo.clave, k=k)
    gestor = Gestor(abrir(), atender, personas=3)
    trabajos = [gestor.solicitar(c, "h")[0] for c in "abc"]
    for t in trabajos:
        assert gestor.esperar(t.id, 10).estado == Estado.TERMINADO
        pasos = [e.datos for e in gestor.registro.eventos(t.id) if e.tipo == "paso"]
        assert pasos == [{"caso": t.clave, "k": k} for k in range(20)]
    gestor.detener()


def test_el_avance_llega_mientras_ocurre_y_desde_otro_hilo(abrir):
    seguir = threading.Event()

    def atender(_):
        hilo = threading.Thread(target=avance.enlazar(avance.emitir), args=("pagina",), kwargs={"n": 1})
        hilo.start()
        hilo.join()
        assert seguir.wait(10)
        avance.emitir("pagina", n=2)
    gestor = Gestor(abrir(), atender)
    trabajo, _ = gestor.solicitar("caso", "h")
    vistos = []
    for novedad in gestor.seguir(trabajo.id):
        if isinstance(novedad, list):
            vistos += [(e.tipo, e.datos.get("n")) for e in novedad]
            if ("pagina", 1) in vistos and not seguir.is_set():
                assert ("pagina", 2) not in vistos
                seguir.set()
    assert vistos == [("inicio", None), ("pagina", 1), ("pagina", 2)] and novedad.estado == Estado.TERMINADO
    assert [e.n for e in gestor.registro.eventos(trabajo.id, desde=1)] == [2, 3]
    gestor.detener()


def test_cancelar_detiene_el_trabajo_y_no_publica(abrir):
    publicados, empezo = [], threading.Event()

    def atender(_):
        while True:
            try:
                avance.emitir("paso")
            except Exception:
                pytest.fail("una cancelación no es una falla")
            empezo.set()
            time.sleep(0.01)
    gestor = Gestor(abrir(), atender, publicar=publicados.append)
    trabajo, _ = gestor.solicitar("caso", "h")
    assert empezo.wait(10) and gestor.cancelar(trabajo.id) and not gestor.cancelar(trabajo.id)
    assert gestor.esperar(trabajo.id, 10).estado == Estado.CANCELADO
    assert gestor.solicitar("caso", "h") == (gestor.registro.trabajo(trabajo.id), False)
    otro, nuevo = gestor.solicitar("caso", "h", despues_de=trabajo.id)
    assert nuevo and otro.id != trabajo.id and publicados == []
    gestor.detener()


def test_una_falla_queda_en_su_trabajo_y_los_demas_siguen(abrir):
    def atender(trabajo):
        if trabajo.clave == "malo":
            raise ValueError("x")
    gestor = Gestor(abrir(), atender, personas=1)
    malo, _ = gestor.solicitar("malo", "h")
    bueno, _ = gestor.solicitar("bueno", "h")
    assert gestor.esperar(bueno.id, 10).estado == Estado.TERMINADO
    assert (gestor.registro.trabajo(malo.id).estado, gestor.registro.trabajo(malo.id).error) == (Estado.FALLIDO, "ValueError")
    gestor.detener()


def test_apagar_devuelve_lo_que_estaba_en_curso_y_el_siguiente_arranque_lo_termina(abrir):
    publicados, empezo = [], threading.Event()

    def sin_fin(_):
        while True:
            avance.emitir("paso")
            empezo.set()
            time.sleep(0.01)
    gestor = Gestor(abrir(), sin_fin, publicar=publicados.append)
    trabajo, _ = gestor.solicitar("caso", "h")
    assert empezo.wait(10)
    gestor.detener()
    guardado = gestor.registro.trabajo(trabajo.id)
    assert (guardado.estado, guardado.intentos, publicados) == (Estado.EN_TURNO, 0, [])
    otro = Gestor(abrir(), lambda _: None, publicar=publicados.append)
    assert otro.esperar(trabajo.id, 10).estado == Estado.TERMINADO and [p.id for p in publicados] == [trabajo.id]
    otro.detener()


@pytest.mark.parametrize("falla", [False, True])
def test_lo_que_termina_durante_un_apagado_no_se_publica_y_se_rehace(abrir, falla):
    publicados, empezo, apagado = [], threading.Event(), threading.Event()

    def incompleto(_):
        empezo.set()
        apagado.wait(10)
        if falla:
            raise OSError("proceso auxiliar caído")
    gestor = Gestor(abrir(), incompleto, publicar=publicados.append)
    trabajo, _ = gestor.solicitar("caso", "h")
    assert empezo.wait(10)
    gestor.interrumpir()
    apagado.set()
    gestor.detener()
    assert gestor.registro.trabajo(trabajo.id).estado == Estado.EN_TURNO and publicados == []


def test_dos_servidores_se_reparten_los_casos_sin_repetir_ninguno(abrir):
    veces = Counter()

    def atender(trabajo):
        veces[trabajo.clave] += 1
        time.sleep(0.02)
    gestores = [Gestor(abrir(), atender, personas=3, revisar_s=0.2) for _ in range(2)]
    trabajos = [gestores[k % 2].solicitar(f"caso-{k}", "h")[0] for k in range(30)]
    assert {gestores[0].esperar(t.id, 30).estado for t in trabajos} == {Estado.TERMINADO}
    assert veces == {f"caso-{k}": 1 for k in range(30)}
    for g in gestores:
        g.detener()


def test_el_avance_se_lee_completo_y_en_orden_desde_otro_servidor(abrir):
    registro, otro = abrir(), abrir()
    trabajo, _ = registro.solicitar("caso", "h", Prioridad.PERSONA)
    toma = registro.tomar(Prioridad.PERSONA)
    ruido = "".join(chr(0x4E00 + (k * 7919) % 20000) for k in range(400_000))
    for k in range(0, 1200, 400):
        assert registro.anotar(toma, [("paso", float(n), {"n": n}) for n in range(k, k + 400)])
    assert registro.anotar(toma, [("pagina", 1.0, {"texto": ruido}), ("pagina", 2.0, {"texto": "fin"})])
    vistos, desde = [], 0
    while lote := otro.eventos(trabajo.id, desde):
        vistos += lote
        desde = lote[-1].n
    assert [e.n for e in vistos] == list(range(1, 1203)) and [e.datos["n"] for e in vistos[:1200]] == list(range(1200))
    assert vistos[-2].datos["texto"] == ruido and vistos[-1].datos["texto"] == "fin"
    assert [e.n for e in otro.eventos(trabajo.id, 1200, limite=1)] == [1201]


def test_purgar_borra_el_trabajo_y_su_avance_pero_no_lo_que_sigue_activo(abrir):
    registro = abrir()
    viejo, _ = registro.solicitar("a", "h", Prioridad.PERSONA)
    toma = registro.tomar(Prioridad.PERSONA)
    registro.anotar(toma, [("paso", 0.0, {})])
    registro.terminar(toma, Estado.TERMINADO)
    activo, _ = registro.solicitar("b", "h", Prioridad.PERSONA)
    assert registro.purgar(time.time() + 1) == [viejo.id]
    assert registro.trabajo(viejo.id) is None and registro.eventos(viejo.id) == [] and registro.ultimo("a") is None
    assert registro.ultimo("b").id == activo.id and registro.solicitar("a", "h", Prioridad.PERSONA)[1]


def test_el_ultimo_terminado_sigue_disponible_mientras_se_reprocesa(abrir):
    registro = abrir()
    uno, _ = registro.solicitar("a", "h", Prioridad.PERSONA)
    registro.terminar(registro.tomar(Prioridad.PERSONA), Estado.TERMINADO)
    dos, _ = registro.solicitar("a", "h", Prioridad.PERSONA, despues_de=uno.id)
    assert registro.ultimo("a", Estado.TERMINADO).id == uno.id and registro.ultimo("a").id == registro.activo("a").id == dos.id
    assert registro.ultimos(["a", "b", "sin"]) == {"a": registro.ultimo("a")} and registro.ultimos([]) == {}
