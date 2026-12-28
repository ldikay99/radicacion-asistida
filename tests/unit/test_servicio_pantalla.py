from __future__ import annotations

from fastapi.testclient import TestClient

from radicacion.servicio.api import PERMISOS, Servicio, crear_api
from radicacion.servicio.flujo import Flujo
from tests.unit.sesiones_apoyo import Sesiones, con
from tests.unit.test_servicio_api import _Falso
from tests.unit.test_servicio_flujo import _cfg
from tests.unit.test_servicio_casos import LECTURA, OPERACION, PERSONA, _en_revision, operacion  # noqa: F401


def test_el_servicio_no_tiene_pantalla_propia(operacion):  # noqa: F811
    cliente, _ = operacion
    assert cliente.get("/").status_code == cliente.get("/operacion").status_code == 404
    assert cliente.get("/static/app.js").status_code == 200
    for ruta in ("/static/operacion.html", "/static/../pantalla.py", "/static/..%2Fvista.py", "/static/marca/.."):
        assert cliente.get(ruta).status_code == 404, ruta


def test_la_sesion_dice_solo_lo_que_la_persona_puede(operacion):  # noqa: F811
    cliente, _ = operacion
    assert cliente.get("/v1/sesion", headers=LECTURA).json()["permisos"] == ["casos.leer"]
    assert cliente.get("/v1/sesion", headers=LECTURA).json()["consultas"] == []
    assert "casos.radicar" in cliente.get("/v1/sesion", headers=OPERACION).json()["permisos"]
    assert cliente.get("/v1/sesion", headers={"Authorization": "Bearer otra"}).status_code == 401


def test_en_local_sin_ms_auth_no_se_pide_sesion_pero_si_la_persona_que_decide(tmp_path):
    cfg = _cfg(tmp_path)
    servicio = Servicio(cfg, procesador=_Falso(), flujo=Flujo(cfg))
    with TestClient(crear_api(cfg, servicio)) as cliente:
        for cabeceras in ({}, {"Authorization": "Bearer cualquiera", **PERSONA}):
            sesion = cliente.get("/v1/sesion", headers=cabeceras)
            assert sesion.status_code == 200 and sesion.json()["permisos"] == sorted(PERMISOS)
        assert cliente.get("/v1/pantalla/bandeja").status_code == 200
        assert cliente.post("/v1/casos/sol_x/cerrar-sin-radicar", json={"motivo": "x"}).status_code == 422


def test_la_bandeja_y_el_caso_traen_porcentajes_y_analisis(operacion):  # noqa: F811
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    bandeja = cliente.get("/v1/pantalla/bandeja", headers=LECTURA).json()
    item = next(i for i in bandeja["bandeja"] if i["id"] == sid)
    assert item["resultado"]["listos"] is not None and item["procesado_en"] is None
    vista = cliente.get(f"/v1/casos/{sid}/vista", headers=LECTURA).json()
    assert vista["estado"] == "terminada" and vista["resultado"]["presentacion"]["porcentajes"]
    assert vista["resultado"]["analisis"] and vista["radicacion"]["estado"] is None
    assert cliente.get(f"/v1/casos/{sid}/imagenes/nada-1.png", headers=LECTURA).status_code == 204
    assert cliente.get(f"/v1/casos/{sid}/vista", headers=con("sistema")).status_code == 403


def test_la_bandeja_hace_las_mismas_lecturas_con_uno_o_con_muchos_casos(operacion, monkeypatch):  # noqa: F811
    cliente, servicio = operacion
    kb, sid = servicio.flujo.p2.kb, _en_revision(servicio)
    solicitud, caso = kb.obtener_solicitud(sid), kb.obtener_caso(sid)
    uno = next(i for i in cliente.get("/v1/pantalla/bandeja", headers=LECTURA).json()["bandeja"] if i["id"] == sid)
    for n in range(30):
        kb.guardar_solicitud(solicitud.model_copy(update={"id": f"sol_{n}", "id_externo": f"ext_{n}"}))
        kb.guardar_caso(caso.model_copy(update={"solicitud_id": f"sol_{n}"}))
    prohibido = lambda *a, **k: (_ for _ in ()).throw(AssertionError("lectura caso por caso"))  # noqa: E731
    lotes = []
    monkeypatch.setattr(kb, "solicitudes", lambda ids: lotes.append(len(ids)) or {
        i: solicitud.model_copy(update={"id": i, "id_externo": f"ext_{i}"}) for i in ids})
    monkeypatch.setattr(kb, "con_escaneos", lambda ids: lotes.append(len(ids)) or set())
    monkeypatch.setattr(servicio.registro, "ultimos", lambda claves: lotes.append(len(claves)) or {})
    for nombre in ("obtener_solicitud", "obtener_caso", "fragmentos", "paginas_leidas"):
        monkeypatch.setattr(kb, nombre, prohibido)
    monkeypatch.setattr(servicio.registro, "ultimo", prohibido)
    respuesta = cliente.get("/v1/pantalla/bandeja?cantidad=500", headers=LECTURA).json()
    assert [n for n in lotes if n] == [31, 31, 31]
    assert len({i["id"] for i in respuesta["bandeja"]}) == 31
    assert next(i for i in respuesta["bandeja"] if i["id"] == "sol_3")["resultado"] == uno["resultado"]


def test_otro_sitio_no_puede_pedir_nada(operacion):  # noqa: F811
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    ajeno = {**OPERACION, **PERSONA, "Origin": "https://otro.example", "Sec-Fetch-Site": "cross-site"}
    assert cliente.post(f"/v1/casos/{sid}/cerrar-sin-radicar", json={"motivo": "x"}, headers=ajeno).status_code == 403
    assert cliente.get("/v1/casos", headers={**LECTURA, "Sec-Fetch-Site": "cross-site"}).status_code == 403
    propio = {**OPERACION, **PERSONA, "Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    assert cliente.post(f"/v1/casos/{sid}/cerrar-sin-radicar", json={"motivo": "x"}, headers=propio).status_code == 200


def test_con_solo_medicina_laboral_la_pantalla_ve_el_formulario_web_y_no_las_reclasificaciones(tmp_path, monkeypatch):
    import radicacion.adaptadores.fuente_formulario_web as web
    import radicacion.adaptadores.fuente_reclasificaciones as reclasificaciones

    monkeypatch.setattr(Flujo, "iniciar", lambda self: None)
    monkeypatch.setattr(web, "FuenteFormularioWebSGDEA", lambda *a, **k: object())
    monkeypatch.setattr(reclasificaciones, "FuenteReclasificacionesSGDEA", lambda *a, **k: object())
    cfg = _cfg(tmp_path, replica_sgdea_proyecto="replica-sintetica")
    servicio = Servicio(cfg, procesador=_Falso())
    servicio.sgdea = Sesiones(operador=PERMISOS)
    with TestClient(crear_api(cfg, servicio)) as cliente:
        assert cliente.get("/v1/sesion", headers=OPERACION).json()["consultas"] == ["formulario_web"]
        assert cliente.get("/v1/replica/reclasificaciones", headers=OPERACION).status_code == 404
