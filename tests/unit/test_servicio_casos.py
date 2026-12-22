from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from p2_apoyo import TEXTO_ML_CONTROVERSIA, TEXTO_PQRD, registrar

from radicacion.dominio.modelos import Anexo, Canal, EstadoSolicitud, Solicitud, TipoGestion
from radicacion.servicio.api import PERMISOS, Servicio, ServicioMalConfigurado, crear_api
from radicacion.servicio.flujo import Flujo
from tests.unit.test_servicio_api import TODOS_LOS_FLUJOS, _Falso
from tests.unit.test_servicio_flujo import _cfg, _correo, _hasta

LECTURA, OPERACION = {"Authorization": "Bearer clave-lector"}, {"Authorization": "Bearer clave-operador"}
PERSONA = {"X-Persona": "radicador.uno@entidad.example"}
SOLO_SOLICITUDES = {"Authorization": "Bearer clave-sistema"}


def _claves(*nombres: str) -> dict[str, str]:
    return {n: hashlib.sha256(f"clave-{n}".encode()).hexdigest() for n in nombres}


@pytest.fixture()
def operacion(tmp_path, monkeypatch):
    monkeypatch.setattr(Flujo, "iniciar", lambda self: None)
    cfg = _cfg(tmp_path, servicio_claves=_claves("lector", "operador", "sistema"),
               servicio_permisos={"lector": ("casos.leer",), "operador": PERMISOS})
    cfg.dir_datos.mkdir(parents=True)
    (cfg.dir_datos / "parametros.json").write_text(json.dumps({"umbral_confianza": 0.99, "radicar_activo": True}),
                                                   encoding="utf-8")
    servicio = Servicio(cfg, procesador=_Falso())
    with TestClient(crear_api(cfg, servicio)) as cliente:
        yield cliente, servicio


def _en_revision(servicio) -> str:
    c = servicio.flujo.p2
    sid = registrar(c.kb, [TEXTO_ML_CONTROVERSIA])
    assert c.p2.analizar(sid).estado == EstadoSolicitud.ENVIADA_FORMULARIO
    return sid


def _acciones(servicio, sid: str) -> list[tuple[str, str]]:
    return [(e.accion, e.actor) for e in servicio.flujo.p2.auditoria.eventos(sid)]


def test_cada_clave_solo_hace_lo_que_su_permiso_deja(operacion):
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    assert cliente.get("/v1/casos", headers=SOLO_SOLICITUDES).status_code == 403
    assert cliente.get(f"/v1/casos/{sid}", headers=LECTURA).json()["estado"] == "enviada_formulario"
    assert cliente.post("/v1/solicitudes", headers=LECTURA, files={"mensaje": ("m.eml", b"x")}).status_code == 403
    for metodo, ruta, cuerpo in (("post", f"/v1/casos/{sid}/radicar", {}),
                                 ("post", f"/v1/casos/{sid}/cerrar-sin-radicar", {"motivo": "no es de ML"}),
                                 ("post", f"/v1/casos/{sid}/reprocesar", {}),
                                 ("put", "/v1/interruptores/radicar", {"activo": False, "motivo": "prueba"})):
        assert getattr(cliente, metodo)(ruta, json=cuerpo, headers={**LECTURA, **PERSONA}).status_code == 403
        assert getattr(cliente, metodo)(ruta, json=cuerpo, headers=OPERACION).status_code == 422
    assert servicio.flujo.p2.kb.obtener_caso(sid).estado == EstadoSolicitud.ENVIADA_FORMULARIO
    assert cliente.get("/v1/casos", headers={"Authorization": "Bearer otra"}).status_code == 401


@pytest.mark.parametrize("permisos", [{"nadie": ("casos.leer",)}, {"lector": ("casos.todo",)}])
def test_un_permiso_mal_escrito_no_arranca(tmp_path, permisos):
    cfg = _cfg(tmp_path, flujo=False, servicio_claves=_claves("lector"), servicio_permisos=permisos)
    with pytest.raises(ServicioMalConfigurado, match="RAD_SERVICIO_PERMISOS"):
        Servicio(cfg, procesador=_Falso())


def test_radicar_lo_confirmado_una_sola_vez_con_lo_corregido(operacion):
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    ruta, encabezados = f"/v1/casos/{sid}/radicar", {**OPERACION, **PERSONA}
    malo = cliente.post(ruta, json={"correcciones": {"fecha_dictamen": "2999-01-01"}}, headers=encabezados)
    assert malo.status_code == 422 and malo.json()["detail"][0]["campo"] == "fecha_dictamen"
    assert cliente.post(ruta, json={"correcciones": {"tipo_tramite": "x"}}, headers=encabezados).status_code == 422
    with ThreadPoolExecutor(4) as hilos:
        respuestas = list(hilos.map(lambda _: cliente.post(
            ruta, json={"correcciones": {"telefono_afectado": "3001234567"}}, headers=encabezados), range(4)))
    hechas = [r.json() for r in respuestas if r.status_code == 200]
    assert hechas and {r.status_code for r in respuestas} <= {200, 409}
    assert {h["numero_radicado"] for h in hechas} == {"ENT-LOCAL-000001"} and servicio.flujo.p2.sgdea.llamadas == 1
    caso = servicio.flujo.p2.kb.obtener_caso(sid)
    telefono = next(c for c in caso.validacion.campos if c.campo == "telefono_afectado")
    assert caso.estado == EstadoSolicitud.RADICADA and (telefono.valor, telefono.fuente) == ("3001234567", "persona")
    otra = cliente.post(ruta, json={}, headers=encabezados)
    assert otra.json()["numero_radicado"] == "ENT-LOCAL-000001" and servicio.flujo.p2.sgdea.llamadas == 1
    actor = "operador/radicador.uno@entidad.example"
    assert ("radicacion_confirmada", actor) in _acciones(servicio, sid)


def test_la_pantalla_corrige_datos_con_permiso_y_solo_se_guardan_al_radicar(operacion):
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    base, escribe = f"/v1/casos/{sid}/correcciones", {**OPERACION, **PERSONA}
    antes = servicio.flujo.p2.kb.obtener_caso(sid).model_dump_json()
    assert "direccion_afectado" in cliente.get(f"/v1/casos/{sid}/vista", headers=LECTURA).json()["editables"]
    pedido = {"campo": "telefono_afectado", "valor": "300 123 4567"}
    assert cliente.post(f"{base}/validar", json=pedido, headers={**LECTURA, **PERSONA}).status_code == 403
    bien = cliente.post(f"{base}/validar", json=pedido, headers=escribe).json()
    assert (bien["valor"], bien["igual_al_sugerido"]) == ("3001234567", False)
    for campo, valor in (("fecha_dictamen", "2999-01-01"), ("tipo_tramite", "x"), ("no_existe", "x")):
        malo = cliente.post(f"{base}/validar", json={"campo": campo, "valor": valor}, headers=escribe)
        assert malo.status_code == 422 and "_" not in malo.json()["detail"][0]["texto"], campo
    lista = cliente.post(f"{base}/opciones", json={"campo": "tipo_evento"}, headers=escribe).json()["opciones"]
    assert {v for v, _ in lista} == {"accidente", "enfermedad"}
    municipios = cliente.post(f"{base}/opciones", json={"campo": "municipio_afectado", "correcciones": {
        "departamento_afectado": "11"}}, headers=escribe).json()["opciones"]
    assert [v for v, _ in municipios] == ["11001"]
    assert servicio.flujo.p2.kb.obtener_caso(sid).model_dump_json() == antes
    assert cliente.post("/v1/casos/sol_nada/correcciones/validar", json=pedido, headers=escribe).status_code == 404
    assert cliente.post(f"/v1/casos/{sid}/radicar", json={"correcciones": {"telefono_afectado": bien["valor"]}},
                        headers=escribe).status_code == 200
    assert cliente.post(f"{base}/validar", json=pedido, headers=escribe).status_code == 409


def test_con_radicar_apagado_no_sale_nada_y_el_cambio_queda_auditado(operacion):
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    assert cliente.get("/v1/interruptores", headers=LECTURA).json() == {
        "automatico": False, "radicar": True, "mover": False}
    apagar = {"activo": False, "motivo": "ventana de mantenimiento del gestor"}
    for _ in range(2):
        r = cliente.put("/v1/interruptores/radicar", json=apagar, headers={**OPERACION, **PERSONA})
        assert r.status_code == 200 and r.json()["radicar"] is False
    cambios = [e for e in servicio.flujo.p2.auditoria.eventos("") if e.accion == "interruptor_cambiado"]
    assert len(cambios) == 1 and cambios[0].actor == "operador/radicador.uno@entidad.example"
    rechazo = cliente.post(f"/v1/casos/{sid}/radicar", json={}, headers={**OPERACION, **PERSONA})
    assert (rechazo.status_code, rechazo.json()["detail"]) == (409, "radicacion_apagada")
    assert servicio.flujo.p2.sgdea.llamadas == 0
    assert cliente.put("/v1/interruptores/otro", json=apagar, headers={**OPERACION, **PERSONA}).status_code == 404


def test_los_ajustes_se_cambian_con_permiso_y_quedan_auditados(operacion):
    cliente, servicio = operacion
    ruta, pedido = "/v1/ajustes", {"dato": 0.8, "motivo": "prueba"}
    assert cliente.get(ruta, headers=LECTURA).json() == {"automatico": 0.99, "dato": 0.9}
    assert cliente.put(ruta, json=pedido, headers={**LECTURA, **PERSONA}).status_code == 403
    for _ in range(2):
        r = cliente.put(ruta, json=pedido, headers={**OPERACION, **PERSONA})
        assert r.status_code == 200 and r.json() == {"automatico": 0.99, "dato": 0.8}
    cambios = [e for e in servicio.flujo.p2.auditoria.eventos("") if e.accion == "ajuste_cambiado"]
    assert [(e.detalle["ajuste"], e.detalle["antes"], e.detalle["valor"]) for e in cambios] == [("dato", 0.9, 0.8)]
    assert cliente.put(ruta, json={"automatico": 0.2, "motivo": "x"}, headers={**OPERACION, **PERSONA}).status_code == 422


def test_cerrar_sin_radicar_dice_quien_y_por_que_y_no_se_repite(operacion):
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    ruta = f"/v1/casos/{sid}/cerrar-sin-radicar"
    pedido = {"motivo": "Es una consulta de otra área", "categoria": "reporte_desplazamiento"}
    primera = cliente.post(ruta, json=pedido, headers={**OPERACION, **PERSONA})
    segunda = cliente.post(ruta, json=pedido, headers={**OPERACION, **PERSONA})
    assert primera.json()["estado"] == segunda.json()["estado"] == "cerrada_sin_radicar"
    eventos = [e for e in servicio.flujo.p2.auditoria.eventos(sid) if e.accion == "cerrada_sin_radicar"]
    assert len(eventos) == 1 and eventos[0].actor == "operador/radicador.uno@entidad.example"
    assert eventos[0].detalle["motivo"] == "Es una consulta de otra área"
    rechazo = cliente.post(f"/v1/casos/{sid}/radicar", json={}, headers={**OPERACION, **PERSONA})
    assert (rechazo.status_code, rechazo.json()["detail"]) == (409, "estado_cerrada_sin_radicar")
    assert cliente.post("/v1/casos/sol_no_existe/cerrar-sin-radicar", json=pedido,
                        headers={**OPERACION, **PERSONA}).status_code == 404


def test_procesar_ya_un_correo_con_avance_en_vivo_y_un_solo_proceso(operacion):
    cliente, servicio = operacion
    correo = _correo(servicio.cfg, 7)
    pendientes = cliente.get("/v1/correos", headers=LECTURA).json()
    assert [(c["id"], c["remitente"]) for c in pendientes] == [(correo, None)]
    pedidos = [cliente.post("/v1/correos/procesar", json={"correo": correo}, headers={**OPERACION, **PERSONA}).json()
               for _ in range(3)]
    assert len({p["trabajo"] for p in pedidos}) == 1 and [p["nuevo"] for p in pedidos] == [True, False, False]
    eventos = cliente.get(f"/v1/trabajos/{pedidos[0]['trabajo']}/eventos", headers=LECTURA).text
    assert "event: paso" in eventos and "event: fin" in eventos
    fin = cliente.get(f"/v1/trabajos/{pedidos[0]['trabajo']}", headers=LECTURA).json()
    assert fin["estado"] == "terminado"
    solicitud = servicio.resultado(servicio.registro.trabajo(pedidos[0]["trabajo"]))["solicitud"]
    detalle = cliente.get(f"/v1/casos/{solicitud}", headers=LECTURA).json()
    assert detalle["estado"] in ("enviada_formulario", "esperando_documento", "radicada")
    assert set(detalle["porcentajes"]) == {"datos", "tramite", "lectura", "caso", "umbral", "minimo"}
    assert detalle["historial"] and detalle["documentos"] == [] and detalle["referencia"] == f"[RAD-IA:{solicitud}]"
    assert cliente.get(f"/v1/casos/{solicitud}/documentos/cuerpo", headers=LECTURA).json()[0]["texto"]
    assert cliente.get("/v1/correos", headers=LECTURA).json() == []
    assert cliente.get(f"/v1/trabajos/{pedidos[0]['trabajo']}", headers=SOLO_SOLICITUDES).status_code == 404
    assert ("proceso_pedido", "operador/radicador.uno@entidad.example") in _acciones(servicio, "")


def test_reprocesar_un_caso_y_no_lo_ya_decidido(operacion):
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    ruta, encabezados = f"/v1/casos/{sid}/reprocesar", {**OPERACION, **PERSONA}
    primero = cliente.post(ruta, json={}, headers=encabezados).json()
    _hasta(lambda: not servicio.registro.trabajo(primero["trabajo"]).activo)
    assert cliente.post(ruta, json={}, headers=encabezados).json()["trabajo"] == primero["trabajo"]
    otro = cliente.post(ruta, json={"despues_de": primero["trabajo"]}, headers=encabezados).json()
    assert otro["nuevo"] and otro["trabajo"] != primero["trabajo"]
    _hasta(lambda: not servicio.registro.trabajo(otro["trabajo"]).activo)
    analisis = [a for a, _ in _acciones(servicio, sid) if a == "reanalisis_pedido"]
    assert len(analisis) == 2 and servicio.registro.trabajo(otro["trabajo"]).estado.value == "terminado"
    cliente.post(f"/v1/casos/{sid}/radicar", json={}, headers=encabezados)
    rechazo = cliente.post(ruta, json={"despues_de": otro["trabajo"]}, headers=encabezados)
    assert (rechazo.status_code, rechazo.json()["detail"]) == (409, "estado_radicada")


def test_un_original_en_cuarentena_no_se_entrega(operacion):
    cliente, servicio = operacion
    c = servicio.flujo.p2
    solicitud = Solicitud(canal=Canal.CORREO, asunto="Soportes", cuerpo="Adjunto soportes.",
                          anexos=[Anexo(nombre="dictamen.pdf", tipo_mime_real="application/pdf"),
                                  Anexo(nombre="macro.docm", tipo_mime_real="application/pdf", bloqueado=True)])
    for anexo, contenido in zip(solicitud.anexos, (b"%PDF-1.4 dictamen", b"%PDF-1.4 hostil"), strict=True):
        anexo.sha256 = hashlib.sha256(contenido).hexdigest()
        c.originales.retener(solicitud.id, [contenido])
    c.kb.guardar_solicitud(solicitud)
    sano, hostil = solicitud.anexos
    ruta = f"/v1/casos/{solicitud.id}/documentos"
    assert cliente.get(f"{ruta}/{sano.id}/original", headers=LECTURA).status_code == 422
    entregado = cliente.get(f"{ruta}/{sano.id}/original", headers={**LECTURA, **PERSONA})
    assert entregado.content == b"%PDF-1.4 dictamen" and entregado.headers["content-type"] == "application/octet-stream"
    assert entregado.headers["content-disposition"].startswith("attachment;")
    assert cliente.get(f"{ruta}/{hostil.id}/original", headers={**LECTURA, **PERSONA}).status_code == 404
    assert cliente.get(f"{ruta}/otro/original", headers={**LECTURA, **PERSONA}).status_code == 404
    detalle = {d["id"]: d["original"] for d in cliente.get(f"/v1/casos/{solicitud.id}", headers=LECTURA).json()["documentos"]}
    assert detalle == {sano.id: True, hostil.id: False}
    assert [(e.accion, e.actor) for e in c.auditoria.eventos(solicitud.id)] == [("original_entregado", f"lector/{PERSONA['X-Persona']}")]


def test_la_persona_radica_lo_que_la_ia_dijo_que_no_corresponde_eligiendo_el_tipo(operacion):
    cliente, servicio = operacion
    c = servicio.flujo.p2
    sid = registrar(c.kb, [TEXTO_PQRD])
    assert c.p2.analizar(sid).motivos_revision[0] == "no_corresponde_al_area"
    detalle = cliente.get(f"/v1/casos/{sid}", headers=LECTURA).json()
    assert detalle["tipo_gestion"]["valor"] == "pqrd" and detalle["porcentajes"]["tramite"] >= 0.9
    assert any(campo["valor"] for campo in detalle["campos"])
    ruta, encabezados = f"/v1/casos/{sid}/radicar", {**OPERACION, **PERSONA}
    for cuerpo, motivo in (({}, "falta_tipo_solicitud"), ({"tipo_solicitud": "inventado"}, "tipo_solicitud_desconocido"),
                           ({"tipo_gestion": "pqrd", "tipo_solicitud": "peticion"}, "tramite_sin_radicacion_sgdea")):
        rechazo = cliente.post(ruta, json=cuerpo, headers=encabezados)
        assert (rechazo.status_code, rechazo.json()["detail"]) == (409, motivo)
    assert c.sgdea.llamadas == 0 and c.kb.obtener_caso(sid).estado == EstadoSolicitud.ENVIADA_FORMULARIO
    hecho = cliente.post(ruta, json={"tipo_solicitud": "determinacion_origen"}, headers=encabezados)
    assert hecho.status_code == 200 and hecho.json()["numero_radicado"] and c.sgdea.llamadas == 1
    caso = c.kb.obtener_caso(sid)
    actor = "operador/radicador.uno@entidad.example"
    assert caso.estado == EstadoSolicitud.RADICADA and caso.sugerencia.tipo_gestion == TipoGestion.PQRD
    assert (caso.decision_persona.actor, caso.decision_persona.subtipo) == (actor, "determinacion_origen")
    evento = next(e for e in c.auditoria.eventos(sid) if e.accion == "radicacion_confirmada")
    assert evento.actor == actor and evento.detalle["ia_no_corresponde"] is True
    assert (evento.detalle["decision"], evento.detalle["ia_tipo_gestion"], evento.detalle["tipo_gestion"],
            evento.detalle["subtipo"]) == ("radicar", "pqrd", "medicina_laboral", "determinacion_origen")
    otra = cliente.post(ruta, json={"tipo_solicitud": "determinacion_origen"}, headers=encabezados)
    assert otra.json()["numero_radicado"] == hecho.json()["numero_radicado"] and c.sgdea.llamadas == 1


def test_con_solo_medicina_laboral_las_reclasificaciones_se_apagan_y_la_revision_web_sigue(tmp_path, monkeypatch):
    consulta = "reclasificaciones"
    import radicacion.adaptadores.fuente_formulario_web as web
    import radicacion.adaptadores.fuente_reclasificaciones as reclasificaciones

    monkeypatch.setattr(Flujo, "iniciar", lambda self: None)
    monkeypatch.setattr(web, "FuenteFormularioWebSGDEA", lambda *a, **k: object())
    monkeypatch.setattr(reclasificaciones, "FuenteReclasificacionesSGDEA", lambda *a, **k: object())

    def servir(carpeta, **cambios):
        carpeta.mkdir()
        cfg = _cfg(carpeta, servicio_claves=_claves("operador"), servicio_permisos={"operador": PERMISOS},
                   replica_sgdea_proyecto="replica-sintetica", **cambios)
        return cfg, Servicio(cfg, procesador=_Falso())
    cfg, servicio = servir(tmp_path / "solo_ml")
    with TestClient(crear_api(cfg, servicio)) as cliente:
        for metodo, ruta in (("get", f"/v1/replica/{consulta}"), ("post", f"/v1/replica/{consulta}/reintentar")):
            r = getattr(cliente, metodo)(ruta, headers={**OPERACION, **PERSONA})
            assert r.status_code == 404 and r.json()["detail"].startswith("flujo no activo")
    assert servicio.casos.consultas == ("formulario_web",)
    cfg, servicio = servir(tmp_path / "todos", flujos_activos=TODOS_LOS_FLUJOS)
    assert consulta in servicio.casos.consultas
