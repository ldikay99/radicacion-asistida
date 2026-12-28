from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
from radicacion.dominio.modelos import Caso, EstadoSolicitud, ahora
from radicacion.puertos import MensajeEntrada
from radicacion.servicio import tablero as modulo
from tests.unit.test_servicio_casos import LECTURA, _en_revision, operacion  # noqa: F401

LECTURAS = ("obtener_solicitud", "obtener_caso", "fragmentos", "paginas_leidas", "casos_por_estado", "filas_de_casos",
            "filas_por_id", "fragmentos_de")


def _bandeja(cliente) -> dict:
    return {i["id"]: i for i in cliente.get("/v1/pantalla/bandeja?cantidad=1", headers=LECTURA).json()["bandeja"]}


def _otro_servicio(kb) -> BaseConocimientoSQLite:
    ruta = next(f[2] for f in kb._con.execute("PRAGMA database_list") if f[1] == "main")
    return BaseConocimientoSQLite(ruta, kb._embeddings)


def test_la_bandeja_no_lee_la_base_al_pedirla(operacion, monkeypatch):  # noqa: F811
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    assert _bandeja(cliente)[sid]["resultado"]["listos"] is not None
    # Con la vuelta del hilo tomada, cualquier lectura sería del pedido.
    with servicio.tablero._vuelta_unica, monkeypatch.context() as m:
        for nombre in LECTURAS:
            m.setattr(servicio.flujo.p2.kb, nombre, lambda *a, **k: pytest.fail("la bandeja leyó la base"))
        assert sid in _bandeja(cliente)


def test_la_bandeja_trae_todos_los_casos_sin_recortar(operacion):  # noqa: F811
    cliente, servicio = operacion
    sid, kb = _en_revision(servicio), servicio.flujo.p2.kb
    solicitud, caso = kb.obtener_solicitud(sid), kb.obtener_caso(sid)
    for n in range(620):
        kb.guardar_solicitud(solicitud.model_copy(update={"id": f"sol_{n}", "id_externo": f"ext_{n}"}))
        kb.guardar_caso(caso.model_copy(update={"solicitud_id": f"sol_{n}"}))
    datos = cliente.get("/v1/pantalla/bandeja?cantidad=50", headers=LECTURA).json()
    assert len(datos["bandeja"]) == datos["coinciden"] == datos["resumen"]["total"] == 621
    ids = []
    for n in range(1, 8):
        parte = cliente.get(f"/v1/pantalla/bandeja?pagina={n}&cantidad=100", headers=LECTURA).json()
        assert parte["paginas"] == 7 and parte["grupos"]["procesados"] == parte["coinciden"] == 621
        ids += [i["id"] for i in parte["bandeja"]]
    assert ids == [i["id"] for i in datos["bandeja"]] and len(parte["bandeja"]) == 21
    assert cliente.get("/v1/pantalla/bandeja?pagina=8&cantidad=100", headers=LECTURA).json()["bandeja"] == []


def test_la_bandeja_solo_trae_lo_que_se_procesa_se_reprocesa_y_lo_procesado(operacion, monkeypatch):  # noqa: F811
    cliente, servicio = operacion
    sid, kb = _en_revision(servicio), servicio.flujo.p2.kb
    solicitud, caso = kb.obtener_solicitud(sid), kb.obtener_caso(sid)
    sin_analizar = Caso(solicitud_id="", estado=EstadoSolicitud.EN_ANALISIS)
    for nombre, base in {"otro": caso, "analizando": sin_analizar.model_copy(update={
            "reclamado_por": "p2", "reclamado_hasta": ahora() + timedelta(minutes=5)}), "espera": sin_analizar}.items():
        kb.guardar_solicitud(solicitud.model_copy(update={"id": nombre, "id_externo": f"ext_{nombre}"}))
        kb.guardar_caso(base.model_copy(update={"solicitud_id": nombre}))
    leyendo = MensajeEntrada(id_externo="graph:nuevo", remitente="Ana <ana@ficticio.example>", asunto="Nuevo",
                             recibido_en=ahora())
    monkeypatch.setattr(servicio.flujo, "leyendo", lambda: [leyendo])
    monkeypatch.setattr(servicio.casos, "correos", lambda *a: pytest.fail("la bandeja leyó el buzón"))
    activo = SimpleNamespace(id="t1", activo=True, estado=SimpleNamespace(value="en_proceso"))
    monkeypatch.setattr(servicio.registro, "ultimos", lambda claves: {f"caso:{sid}": activo})
    datos = cliente.get("/v1/pantalla/bandeja", headers=LECTURA).json()
    grupos = {i["id"]: i["grupo"] for i in datos["bandeja"]}
    assert grupos == {"correo:graph:nuevo": "procesando", "analizando": "procesando", sid: "reprocesando",
                      "otro": "procesados"}
    assert datos["grupos"] == {"procesando": 2, "reprocesando": 1, "procesados": 1}
    segunda = cliente.get("/v1/pantalla/bandeja?pagina=2&cantidad=1", headers=LECTURA).json()
    assert [i["grupo"] for i in segunda["bandeja"]] == ["procesando", "procesando", "reprocesando"]
    assert datos["resumen"]["procesados"] == 1 and datos["resumen"]["en_curso"] == 3
    assert [i["grupo"] for i in datos["bandeja"]] == ["procesando", "procesando", "reprocesando", "procesados"]


def test_lo_que_escribe_el_servicio_se_ve_enseguida(operacion):  # noqa: F811
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    assert _bandeja(cliente)[sid]["cerrado"] is None
    kb = servicio.flujo.p2.kb
    with servicio.tablero._vuelta_unica:
        servicio.casos.cerrar(sid, "persona", None, "no corresponde")
        assert _bandeja(cliente)[sid]["cerrado"]
        vista = cliente.get(f"/v1/casos/{sid}/vista", headers=LECTURA).json()
        assert vista["radicacion"]["estado"] == "cerrado"
        kb.guardar_solicitud(kb.obtener_solicitud(sid).model_copy(update={"id": "sol_nueva", "id_externo": "ext_nueva"}))
        kb.guardar_caso(kb.obtener_caso(sid).model_copy(update={"solicitud_id": "sol_nueva"}))
        assert "sol_nueva" in _bandeja(cliente)


def test_lo_que_cambia_otro_servicio_llega_en_la_siguiente_vuelta(operacion):  # noqa: F811
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    _bandeja(cliente)
    antes = cliente.get(f"/v1/casos/{sid}/vista", headers=LECTURA).json()
    otra = _otro_servicio(servicio.flujo.p2.kb)
    caso = otra.obtener_caso(sid)
    version, caso.version, caso.estado = caso.version, caso.version + 1, EstadoSolicitud.CERRADA_SIN_RADICAR
    assert otra.actualizar_caso(caso, version)
    servicio.tablero.actualizar()
    assert servicio.tablero._fichas[sid].version == caso.version
    despues = cliente.get(f"/v1/casos/{sid}/vista", headers=LECTURA).json()
    assert despues["radicacion"] != antes["radicacion"]
    otra.cerrar()


def test_una_lectura_vieja_no_pisa_lo_que_ya_se_escribio(operacion, monkeypatch):  # noqa: F811
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    _bandeja(cliente)
    kb, tablero = servicio.flujo.p2.kb, servicio.tablero
    viejas = kb.filas_de_casos(None)
    servicio.casos.cerrar(sid, "persona", None, "no corresponde")
    monkeypatch.setattr(kb, "filas_de_casos", lambda desde: viejas)
    tablero._corte = None
    tablero.actualizar()
    assert _bandeja(cliente)[sid]["cerrado"]


def test_si_la_base_falla_se_conserva_lo_ultimo_leido(operacion, monkeypatch):  # noqa: F811
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    _bandeja(cliente)
    monkeypatch.setattr(servicio.flujo.p2.kb, "filas_de_casos", lambda *a: (_ for _ in ()).throw(TimeoutError()))
    with pytest.raises(TimeoutError):
        servicio.tablero.actualizar()
    assert sid in _bandeja(cliente)


def test_sin_primera_lectura_responde_que_se_esta_preparando(operacion, monkeypatch):  # noqa: F811
    cliente, servicio = operacion
    monkeypatch.setattr(modulo, "ESPERA_PRIMERA_S", 0.01)
    with servicio.tablero._vuelta_unica:
        servicio.tablero._listo.clear()
        assert cliente.get("/v1/pantalla/bandeja", headers=LECTURA).status_code == 503


def test_un_umbral_nuevo_rehace_las_razones(operacion):  # noqa: F811
    cliente, servicio = operacion
    _en_revision(servicio)
    _bandeja(cliente)
    antes = {i: f.item for i, f in servicio.tablero._fichas.items()}
    assert servicio.casos.cambiar_ajustes({"automatico": 0.97}, "persona", "prueba") == servicio.casos.ajustes()
    servicio.tablero.actualizar()
    assert servicio.tablero._metas == servicio.tablero._metas_vigentes() and servicio.tablero._metas[0] == 0.97
    assert all(servicio.tablero._fichas[i].item is not item for i, item in antes.items())
