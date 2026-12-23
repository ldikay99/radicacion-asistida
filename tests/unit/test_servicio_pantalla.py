from __future__ import annotations

from fastapi.testclient import TestClient

from radicacion.servicio.api import PERMISOS, Servicio, crear_api
from radicacion.servicio.flujo import Flujo
from tests.unit.test_servicio_api import _Falso
from tests.unit.test_servicio_casos import _claves
from tests.unit.test_servicio_flujo import _cfg
from tests.unit.test_servicio_casos import LECTURA, OPERACION, PERSONA, _en_revision, operacion  # noqa: F401


def test_el_servicio_no_tiene_pantalla_propia(operacion):  # noqa: F811
    cliente, _ = operacion
    assert cliente.get("/").status_code == cliente.get("/operacion").status_code == 404
    assert cliente.get("/static/app.js").status_code == 200
    for ruta in ("/static/operacion.html", "/static/../pantalla.py", "/static/..%2Fvista.py", "/static/marca/.."):
        assert cliente.get(ruta).status_code == 404, ruta


def test_la_sesion_dice_solo_lo_que_la_clave_permite(operacion):  # noqa: F811
    cliente, _ = operacion
    assert cliente.get("/v1/sesion", headers=LECTURA).json()["permisos"] == ["casos.leer"]
    assert cliente.get("/v1/sesion", headers=LECTURA).json()["consultas"] == []
    assert "casos.radicar" in cliente.get("/v1/sesion", headers=OPERACION).json()["permisos"]
    assert cliente.get("/v1/sesion", headers={"Authorization": "Bearer otra"}).status_code == 401


def test_sin_claves_configuradas_no_se_pide_ninguna(tmp_path):
    cfg = _cfg(tmp_path, servicio_permisos={"operador": PERMISOS}, servicio_personas={"operador": (PERSONA["X-Persona"],)})
    servicio = Servicio(cfg, procesador=_Falso(), flujo=Flujo(cfg))
    with TestClient(crear_api(cfg, servicio)) as cliente:
        for cabeceras in ({}, {"Authorization": "Bearer cualquiera", **PERSONA}):
            sesion = cliente.get("/v1/sesion", headers=cabeceras)
            assert sesion.status_code == 200 and sesion.json()["permisos"] == sorted(PERMISOS)
        assert cliente.get("/v1/pantalla/bandeja").status_code == 200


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
    assert cliente.get(f"/v1/casos/{sid}/vista", headers={"Authorization": "Bearer clave-sistema"}).status_code == 403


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
    cfg = _cfg(tmp_path, servicio_claves=_claves("operador"), servicio_permisos={"operador": PERMISOS},
               replica_sgdea_proyecto="replica-sintetica")
    with TestClient(crear_api(cfg, Servicio(cfg, procesador=_Falso()))) as cliente:
        assert cliente.get("/v1/sesion", headers=OPERACION).json()["consultas"] == ["formulario_web"]
        assert cliente.get("/v1/replica/reclasificaciones", headers=OPERACION).status_code == 404
