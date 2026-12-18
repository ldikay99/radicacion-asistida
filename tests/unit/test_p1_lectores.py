"""P1 · Un solo grupo de lectores para las páginas de todos los anexos y solicitudes."""
from __future__ import annotations

import threading
import time

import pytest

from muestras import generar_muestras as gm
from radicacion.adaptadores.almacen_local import AlmacenDocumentosLocal
from radicacion.adaptadores.ocr_simulado import resultado_sintetico
from radicacion.config import Config
from radicacion.dominio.modelos import Canal
from radicacion.p1_recepcion.lectores import Lectores
from radicacion.p1_recepcion.lectura import DOC_CUERPO, Lector, Prioridad, decidir_lectura
from radicacion.p1_recepcion.registro import crear_solicitud, registrar
from radicacion.transversal import avance


class OCRQueCuenta:
    """Cuántas páginas hay a la vez con el motor."""

    def __init__(self, segundos: float = 0.2) -> None:
        self.segundos, self.ahora, self.maximo, self.llamadas = segundos, 0, 0, 0
        self._candado = threading.Lock()

    def leer_imagen(self, contenido, mime, opciones=None):
        with self._candado:
            self.ahora += 1
            self.llamadas += 1
            self.maximo = max(self.maximo, self.ahora)
        time.sleep(self.segundos)
        with self._candado:
            self.ahora -= 1
        return resultado_sintetico("Texto reconocido por el motor de OCR en la página.", 0.95)


def _solicitud(tmp_path, anexos):
    almacen = AlmacenDocumentosLocal(tmp_path)
    s, contenidos = crear_solicitud(Canal.CORREO, asunto="Asunto", cuerpo="Cuerpo", anexos=anexos)
    return registrar(s, contenidos, almacen)[0], almacen


def _fotos(cuantas: int):
    return [(f"foto{i}.png", gm.png_con_texto([f"Folio {i}"]), None) for i in range(cuantas)]


def test_las_paginas_de_varios_anexos_se_leen_a_la_vez_y_quedan_en_orden(tmp_path):
    cfg, ocr = Config(aislar_lectura=False), OCRQueCuenta()
    s, almacen = _solicitud(tmp_path, _fotos(8))
    r = Lector(cfg, almacen, ocr, lectores=Lectores(4)).ejecutar(s, decidir_lectura(s, cfg))
    assert ocr.maximo == 4 and r.errores == []
    assert [t.documento_id for t in r.textos] == ["cuerpo", *(a.id for a in s.anexos)]


def test_las_solicitudes_se_turnan_y_una_grande_no_frena_a_las_demas():
    lectores, ocupado, libre, orden = Lectores(1), threading.Event(), threading.Event(), []
    lectores.enviar("grande", lambda: (ocupado.set(), libre.wait(5)))
    assert ocupado.wait(5)
    grandes = [lectores.enviar("grande", orden.append, f"g{i}") for i in range(4)]
    pequena = [lectores.enviar("pequena", orden.append, f"p{i}") for i in range(2)]
    libre.set()
    for futuro in grandes + pequena:
        futuro.result(5)
    assert orden == ["g0", "p0", "g1", "p1", "g2", "g3"]


def test_lo_de_fondo_deja_lectores_libres_y_cede_el_turno():
    lectores, libre, entraron = Lectores(4), threading.Event(), []

    def fondo(n):
        entraron.append(n)
        libre.wait(5)
    tareas = [lectores.enviar("fondo", fondo, n, de_fondo=True) for n in range(6)]
    assert lectores.enviar("persona", lambda: "leída").result(2) == "leída"
    assert len(entraron) <= 2
    libre.set()
    for tarea in tareas:
        tarea.result(5)
    assert sorted(entraron) == list(range(6))


def test_lo_que_no_alcanzo_a_empezar_no_gasta_intentos(tmp_path):
    cfg, ocr = Config(tiempo_maximo_solicitud_s=1.0, aislar_lectura=False), OCRQueCuenta(0.4)
    s, almacen = _solicitud(tmp_path, _fotos(12))
    r = Lector(cfg, almacen, ocr, lectores=Lectores(1)).ejecutar(s, decidir_lectura(s, cfg))
    cortes = {e.documento_id: e.intentada for e in r.errores if e.corte}
    assert ocr.llamadas < 6 and cortes
    assert not cortes[s.anexos[-1].id] and sum(cortes.values()) <= 1
    assert len({t.documento_id for t in r.textos} | set(cortes)) == 13


def test_al_cancelar_una_solicitud_sus_paginas_salen_del_turno(tmp_path):
    cfg, ocr, lectores = Config(aislar_lectura=False), OCRQueCuenta(0.1), Lectores(1)
    s, almacen = _solicitud(tmp_path, _fotos(10))

    def receptor(tipo, datos):
        if tipo == "pagina" and datos["documento"] != "cuerpo":
            raise avance.Interrumpido
    with avance.recibir(receptor), pytest.raises(avance.Interrumpido):
        Lector(cfg, almacen, ocr, lectores=lectores).ejecutar(s, decidir_lectura(s, cfg))
    assert lectores.enviar("otra", lambda: "sigue").result(5) == "sigue"
    assert ocr.llamadas < 5


def _por_fases(tmp_path, cfg, ocr, lectores, anexos, adelantar):
    s, almacen = _solicitud(tmp_path, anexos)
    pasos, lector = decidir_lectura(s, cfg), Lector(cfg, almacen, ocr, lectores=lectores)
    iniciales = [p for p in pasos if p.prioridad != Prioridad.RESTO]
    resto = [p for p in pasos if p.prioridad == Prioridad.RESTO]
    lector.iniciar(s.id)
    fases = [lector.ejecutar(s, iniciales, resto if adelantar else ()), lector.ejecutar(s, resto)]
    lector.finalizar(s.id)
    nombres = {a.id: a.nombre for a in s.anexos}
    return [[(nombres.get(t.documento_id, DOC_CUERPO), t.pagina) for t in r.textos] for r in fases]


def test_adelantar_el_resto_no_cambia_lo_que_entrega_cada_fase(tmp_path):
    cfg = Config(paginas_prioritarias=2, aislar_lectura=False)
    anexos = [(f"doc{d}.tif", gm.tiff([[f"Folio {d}-{i}"] for i in range(5)]), None) for d in range(2)]
    adelantado = _por_fases(tmp_path / "a", cfg, OCRQueCuenta(0.02), Lectores(3), anexos, True)
    seguido = _por_fases(tmp_path / "b", cfg, OCRQueCuenta(0.02), Lectores(3), anexos, False)
    assert adelantado == seguido
    assert sum(len(f) for f in adelantado) == 11


def test_el_turno_no_acumula_imagenes_sin_medida(tmp_path, monkeypatch):
    from radicacion.p1_recepcion import lectura

    monkeypatch.setattr(lectura, "_EN_TURNO_POR_LECTOR", 2)
    cfg, ocr, lectores, pendientes = Config(aislar_lectura=False), OCRQueCuenta(0.03), Lectores(2), []
    enviar = lectores.enviar

    def contar(*a, **k):
        pendientes.append(sum(len(c) for cola in lectores._colas.values() for c in cola.values()))
        return enviar(*a, **k)
    monkeypatch.setattr(lectores, "enviar", contar)
    s, almacen = _solicitud(tmp_path, _fotos(20))
    r = Lector(cfg, almacen, ocr, lectores=lectores).ejecutar(s, decidir_lectura(s, cfg))
    assert ocr.llamadas == 20 and len(r.textos) == 21 and r.errores == []
    assert max(pendientes) <= 4


@pytest.mark.parametrize("nucleos, memoria, esperado", [
    (2, 8192, (2, 3)),
    (8, 8192, (3, 3)),
    (1, 8192, (1, 3)),
    (8, 4096, (1, 1)),
    (8, None, (4, 4)),
])
def test_lectores_y_procesos_caben_en_los_nucleos_y_la_memoria(monkeypatch, nucleos, memoria, esperado):
    from radicacion.p1_recepcion import lectores as modulo

    monkeypatch.setattr(modulo, "nucleos_disponibles", lambda: nucleos)
    monkeypatch.setattr(modulo, "memoria_disponible_mb", lambda: memoria)
    assert modulo.capacidad(4 if nucleos == 8 else 2, 3, 1536) == esperado
