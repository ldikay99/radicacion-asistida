from __future__ import annotations

import threading
import time

import pytest

from radicacion.p1_recepcion.lectores import Lectores
from radicacion.transversal.cupos import MEMORIA_POR_CASO_MB, Cupos, Turno, lanzar, memoria_libre_mb


def _cupos(maximo=5, libre=100_000, llena=False, reloj=None):
    estado = {"libre": libre, "llena": llena, "ahora": 0.0}
    c = Cupos(maximo, memoria_libre=lambda: estado["libre"], lectura_llena=lambda: estado["llena"],
              reloj=lambda: estado["ahora"])
    return c, estado


def _no_cabe(c, turno):
    return c.tomar(turno, lambda: False) is None


def test_no_pasa_del_maximo_y_al_soltar_entra_otro():
    c, _ = _cupos(2)
    uno, _dos = c.tomar(Turno.LECTURA), c.tomar(Turno.ANALISIS)
    assert _no_cabe(c, Turno.PERSONA) and c.en_uso == 2
    uno()
    uno()
    assert c.en_uso == 1 and c.tomar(Turno.PERSONA) and c.en_uso == 2


def test_sin_memoria_solo_trabaja_uno_y_al_liberarse_entran_mas():
    c, e = _cupos(5, libre=10)
    assert c.tomar(Turno.LECTURA) and _no_cabe(c, Turno.LECTURA) and _no_cabe(c, Turno.PERSONA)
    e["libre"], e["ahora"] = MEMORIA_POR_CASO_MB, 60.0
    assert c.tomar(Turno.ANALISIS) and _no_cabe(c, Turno.ANALISIS)


def test_reserva_la_memoria_de_los_recien_tomados():
    c, e = _cupos(5, libre=MEMORIA_POR_CASO_MB * 3)
    tomados = [c.tomar(Turno.LECTURA) for _ in range(3)]
    assert all(tomados) and _no_cabe(c, Turno.LECTURA)
    e["ahora"] = 60.0
    assert c.tomar(Turno.LECTURA)


def test_con_la_lectura_llena_no_lee_otro_pero_si_analiza():
    c, e = _cupos(5)
    c.tomar(Turno.LECTURA)
    e["llena"] = True
    assert _no_cabe(c, Turno.LECTURA) and c.tomar(Turno.ANALISIS) and c.tomar(Turno.PERSONA)


def test_pasa_primero_la_persona_luego_el_analisis_y_luego_la_lectura():
    c, _ = _cupos(1)
    soltar, orden, hilos = c.tomar(Turno.LECTURA), [], []

    def esperar(turno):
        with c.ocupar(turno):
            orden.append(turno)
    for turno in (Turno.LECTURA, Turno.ANALISIS, Turno.PERSONA):
        hilos.append(threading.Thread(target=esperar, args=(turno,)))
        hilos[-1].start()
        time.sleep(0.05)
    soltar()
    for h in hilos:
        h.join(10)
    assert orden == [Turno.PERSONA, Turno.ANALISIS, Turno.LECTURA] and c.en_uso == 0


def test_la_memoria_libre_es_la_del_contenedor_sin_la_cache(tmp_path):
    mb = 1024 * 1024
    for nombre, valor in (("memory.max", 4096 * mb), ("memory.current", 3000 * mb)):
        (tmp_path / nombre).write_text(f"{valor}\n")
    (tmp_path / "memory.stat").write_text(f"anon 5\ninactive_file {1000 * mb}\n")
    equipo = tmp_path / "meminfo"
    equipo.write_text("MemTotal: 99 kB\nMemAvailable: 8388608 kB\n")
    assert memoria_libre_mb(tmp_path, equipo) == 2096
    (tmp_path / "memory.max").write_text("max\n")
    assert memoria_libre_mb(tmp_path, equipo) == 8192
    assert memoria_libre_mb(tmp_path / "no", tmp_path / "no") is None


def test_la_lectura_esta_llena_con_dos_solicitudes_en_fila_por_lector():
    lectores, libre = Lectores(1), threading.Event()
    lectores.enviar("a", libre.wait, 5)
    time.sleep(0.1)
    ultimos = [lectores.enviar("b", libre.wait, 5)]
    assert not lectores.lleno
    ultimos.append(lectores.enviar("c", libre.wait, 5))
    assert lectores.lleno
    libre.set()
    for f in ultimos:
        f.result(5)
    assert not lectores.lleno


def test_lanzar_suelta_el_cupo_tambien_si_falla():
    c, _ = _cupos(1)

    def fallar():
        raise ValueError("x")
    futuro = lanzar("prueba", fallar, al_terminar=c.tomar(Turno.LECTURA))
    with pytest.raises(ValueError):
        futuro.result(5)
    assert c.en_uso == 0


def test_la_bandeja_va_en_proceso_procesados_y_por_procesar():
    from radicacion.pantalla.presentacion import por_grupos
    hecho = {"ruta": "automatica"}
    items = [{"id": "nuevo"}, {"id": "viejo", "resultado": hecho, "procesado_en": "2026-01-01T10:00"},
             {"id": "ahora", "en_curso": True, "resultado": hecho}, {"id": "antiguo"},
             {"id": "reciente", "resultado": hecho, "procesado_en": "2026-01-01T11:00"}]
    visibles, grupos = por_grupos(items, 50)
    assert [i["id"] for i in visibles] == ["ahora", "reciente", "viejo", "nuevo", "antiguo"]
    assert grupos == {"en_curso": 1, "procesados": 2, "pendientes": 2}
    assert [i["id"] for i in por_grupos(items, 1)[0]] == ["ahora", "reciente", "nuevo"]


def test_las_escrituras_de_una_tabla_van_en_fila_y_un_choque_se_repite(monkeypatch):
    pytest.importorskip("google.cloud.bigquery")
    from radicacion.base_conocimiento.consultas_bigquery import EjecutorBigQuery
    monkeypatch.setattr("radicacion.transversal.resiliencia.time.sleep", lambda s: None)
    dentro, maximo, fallas = [0], [0], [2]

    class Trabajo:
        num_dml_affected_rows = 1

        def result(self):
            dentro[0] += 1
            maximo[0] = max(maximo[0], dentro[0])
            threading.Event().wait(0.02)
            dentro[0] -= 1
            if fallas[0]:
                fallas[0] -= 1
                raise RuntimeError("Could not serialize access to table p:d.t due to concurrent update")

    class Cliente:
        def query(self, sql, job_config=None):
            return Trabajo()
    bq = EjecutorBigQuery("p", "p2", Cliente())
    futuros = [lanzar("dml", bq.modificar, "UPDATE `p.d.t` SET a = 1 WHERE TRUE", [], "prueba") for _ in range(6)]
    assert [f.result(20) for f in futuros] == [1] * 6 and maximo[0] == 1
    fallas[0] = 1
    with pytest.raises(RuntimeError):
        bq.modificar("UPDATE `p.d.t` SET a = 1 WHERE TRUE", [], "candado", reintentar_conflicto=False)
