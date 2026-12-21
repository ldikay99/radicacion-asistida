from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
import time

import pytest
from fastapi.testclient import TestClient
from p2_apoyo import TEXTO_ML_CONTROVERSIA, TEXTO_PQRD, registrar

from radicacion.dominio.modelos import Anexo, Canal, EstadoSolicitud, Solicitud
from radicacion.servicio import api as modulo
from radicacion.servicio.api import PERMISOS, Intentos, Seguimientos, Servicio, ServicioMalConfigurado, crear_api, origen_de
from radicacion.servicio.flujo import Flujo
from radicacion.servicio.pantalla import ESTATICOS
from tests.unit.test_servicio_api import _Falso
from tests.unit.test_servicio_flujo import _cfg

pytestmark = pytest.mark.seguridad

UNO, OTRA = "radicador.uno@entidad.example", "radicador.dos@entidad.example"
SIN_RADICAR = tuple(p for p in PERMISOS if p != "casos.radicar")


def _clave(nombre: str) -> dict[str, str]:
    return {"Authorization": f"Bearer clave-{nombre}"}


LECTOR, OPERADOR, CASI, SISTEMA = _clave("lector"), _clave("operador"), _clave("casi"), _clave("sistema")


@pytest.fixture()
def operacion(tmp_path, monkeypatch):
    monkeypatch.setattr(Flujo, "iniciar", lambda self: None)
    nombres = ("lector", "operador", "casi", "sistema")
    cfg = _cfg(tmp_path, servicio_claves={n: hashlib.sha256(f"clave-{n}".encode()).hexdigest() for n in nombres},
               servicio_permisos={"lector": ("casos.leer",), "operador": PERMISOS, "casi": SIN_RADICAR},
               servicio_personas={"operador": (UNO,)})
    cfg.dir_datos.mkdir(parents=True)
    (cfg.dir_datos / "parametros.json").write_text(json.dumps({"umbral_confianza": 0.99, "radicar_activo": True}),
                                                   encoding="utf-8")
    servicio = Servicio(cfg, procesador=_Falso())
    with TestClient(crear_api(cfg, servicio)) as cliente:
        yield cliente, servicio


def _en_revision(servicio, texto: str = TEXTO_ML_CONTROVERSIA) -> str:
    c = servicio.flujo.p2
    sid = registrar(c.kb, [texto])
    assert c.p2.analizar(sid).estado == EstadoSolicitud.ENVIADA_FORMULARIO
    return sid


def _acciones(servicio, sid: str) -> list[str]:
    return [e.accion for e in servicio.flujo.p2.auditoria.eventos(sid) if "/" in (e.actor or "")]


def _scope(metodo: str, ruta: str, encabezados: dict[str, str]) -> dict:
    return {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": metodo, "path": ruta,
            "raw_path": ruta.encode(), "query_string": b"", "root_path": "", "scheme": "http",
            "headers": [(k.lower().encode(), v.encode()) for k, v in encabezados.items()],
            "client": ("192.0.2.10", 40000), "server": ("servicio.example", 80)}


async def _abrir(app, scope: dict, estados: list[int], recibidos: list[int]) -> None:
    async def receive():
        recibidos.append(1)
        await asyncio.sleep(3600)

    async def send(mensaje):
        if mensaje["type"] == "http.response.start":
            estados.append(mensaje["status"])
    await app(scope, receive, send)


async def _a_la_vez(app, scopes: list[dict], espera_s: float = 20.0) -> tuple[list[int], list[int]]:
    estados: list[int] = []
    recibidos: list[int] = []
    tareas = [asyncio.create_task(_abrir(app, s, estados, recibidos)) for s in scopes]
    fin = time.monotonic() + espera_s
    while len(estados) < len(scopes) and time.monotonic() < fin:
        await asyncio.sleep(0.05)
    for tarea in tareas:
        tarea.cancel()
    await asyncio.gather(*tareas, return_exceptions=True)
    return estados, recibidos


def test_los_seguimientos_pedidos_a_la_vez_no_superan_el_tope_y_se_devuelven(operacion, monkeypatch):
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    soltar = threading.Event()
    monkeypatch.setattr(servicio.casos, "atender", lambda trabajo: soltar.wait(60))
    trabajo, _ = servicio.pedir_flujo(f"caso:{sid}")
    try:
        ruta = f"/v1/casos/{sid}/avance"
        scopes = [_scope("GET", ruta, {**LECTOR, "host": "servicio.example"}) for _ in range(modulo.SEGUIMIENTOS_A_LA_VEZ + 8)]
        estados, _ = asyncio.run(_a_la_vez(cliente.app, scopes))
        assert sorted(estados) == [200] * modulo.SEGUIMIENTOS_A_LA_VEZ + [429] * 8
        assert servicio.seguimientos.abiertos() == 0
    finally:
        soltar.set()
        servicio.gestor.esperar(trabajo.id, 30)


def test_los_seguimientos_tienen_tope_entre_todos_los_sistemas_y_un_cupo_sin_abrir_caduca(monkeypatch):
    monkeypatch.setattr(modulo, "SEGUIMIENTOS_A_LA_VEZ", 2)
    monkeypatch.setattr(modulo, "SEGUIMIENTOS_EN_TOTAL", 3)
    ahora = [100.0]
    seguimientos = Seguimientos(reloj=lambda: ahora[0])
    a1, a2 = seguimientos.tomar("a"), seguimientos.tomar("a")
    assert a1 and a2 and seguimientos.tomar("a") is None
    b1 = seguimientos.tomar("b")
    assert b1 and seguimientos.tomar("b") is None and seguimientos.tomar("c") is None
    seguimientos.abrir(a1)
    ahora[0] += modulo.SEGUIMIENTO_SIN_ABRIR_S
    assert seguimientos.tomar("c") and seguimientos.abiertos("a") == 1 and seguimientos.abiertos("b") == 0
    seguimientos.soltar(a1)
    assert seguimientos.abiertos("a") == 0


def test_probar_claves_detiene_al_origen_un_minuto(operacion):
    cliente, _ = operacion
    estados = [cliente.get("/v1/sesion", headers=_clave(f"intento-{k}")).status_code
               for k in range(modulo.CLAVES_INVALIDAS_POR_MINUTO + 2)]
    assert estados == [401] * modulo.CLAVES_INVALIDAS_POR_MINUTO + [429] * 2
    detenido = cliente.get("/v1/sesion", headers=LECTOR)
    assert detenido.status_code == 429 and detenido.headers["retry-after"] == "60"
    assert cliente.post("/v1/correos/procesar", json={"correo": "x"}, headers=_clave("otra")).status_code == 429


def test_los_intentos_se_cuentan_por_origen_y_se_olvidan_al_minuto():
    ahora = [500.0]
    intentos = Intentos(3, reloj=lambda: ahora[0])
    assert [intentos.fallo("198.51.100.7") for _ in range(3)] == [False, False, True]
    assert not intentos.admite("198.51.100.7") and intentos.admite("198.51.100.8")
    ahora[0] += 60
    assert intentos.admite("198.51.100.7")


@pytest.mark.parametrize("reenviado, saltos, esperado", [
    ("203.0.113.9", 1, "203.0.113.9"),
    ("10.9.9.9, 203.0.113.9", 1, "203.0.113.9"),
    ("1.1.1.1, 2.2.2.2, 203.0.113.9, 35.191.0.1", 2, "203.0.113.9"),
    ("203.0.113.9", 0, "192.0.2.10"),
    ("", 1, "192.0.2.10"),
    ("203.0.113.9", 2, "192.0.2.10"),
])
def test_el_origen_es_la_direccion_que_agrego_el_proxy_no_la_que_escribe_el_cliente(reenviado, saltos, esperado):
    encabezados = {"x-forwarded-for": reenviado} if reenviado else {}
    assert origen_de(_scope("GET", "/v1/sesion", encabezados), saltos) == esperado


def test_sin_clave_valida_no_se_recibe_el_cuerpo(operacion):
    cliente, _ = operacion
    encabezados = {"host": "servicio.example", "content-type": "multipart/form-data; boundary=x",
                   "content-length": str(50 * 1024 * 1024)}
    sin_clave = _scope("POST", "/v1/solicitudes", encabezados)
    con_otra = _scope("POST", "/v1/casos/sol_x/radicar", {**encabezados, **_clave("adivinada")})
    estados, recibidos = asyncio.run(_a_la_vez(cliente.app, [sin_clave, con_otra]))
    assert estados == [401, 401] and recibidos == []


def test_una_operacion_sobre_un_caso_no_admite_un_cuerpo_del_tamano_de_un_correo(operacion):
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    encabezados = {**OPERADOR, "X-Persona": UNO}
    relleno = "x" * (modulo.MAXIMO_OPERACION + 1)
    for metodo, ruta, cuerpo in (("post", f"/v1/casos/{sid}/radicar", {"correcciones": {"observaciones": relleno}}),
                                 ("post", f"/v1/casos/{sid}/cerrar-sin-radicar", {"motivo": relleno}),
                                 ("put", "/v1/interruptores/radicar", {"activo": False, "motivo": relleno})):
        assert getattr(cliente, metodo)(ruta, json=cuerpo, headers=encabezados).status_code == 413, ruta
    assert servicio.flujo.p2.kb.obtener_caso(sid).estado == EstadoSolicitud.ENVIADA_FORMULARIO
    assert cliente.get("/v1/interruptores", headers=LECTOR).json()["radicar"] is True


def test_la_persona_va_ligada_a_la_clave_y_nadie_firma_por_otra(operacion):
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    ajena = {**OPERADOR, "X-Persona": OTRA}
    for metodo, ruta, cuerpo in (("post", f"/v1/casos/{sid}/radicar", {}),
                                 ("post", f"/v1/casos/{sid}/cerrar-sin-radicar", {"motivo": "no es de ML"}),
                                 ("post", f"/v1/casos/{sid}/reprocesar", {}),
                                 ("put", "/v1/interruptores/radicar", {"activo": False, "motivo": "prueba"})):
        rechazo = getattr(cliente, metodo)(ruta, json=cuerpo, headers=ajena)
        assert (rechazo.status_code, rechazo.json()["detail"]) == (403, "la persona no está autorizada para esta clave")
    assert servicio.flujo.p2.kb.obtener_caso(sid).estado == EstadoSolicitud.ENVIADA_FORMULARIO
    assert _acciones(servicio, sid) == [] and servicio.flujo.p2.sgdea.llamadas == 0
    assert cliente.get("/v1/sesion", headers=ajena).status_code == 403
    assert cliente.get("/v1/sesion", headers={**OPERADOR, "X-Persona": UNO.upper()}).status_code == 200
    hecho = cliente.post(f"/v1/casos/{sid}/radicar", json={}, headers={**OPERADOR, "X-Persona": UNO})
    assert hecho.status_code == 200 and hecho.json()["numero_radicado"]
    evento = next(e for e in servicio.flujo.p2.auditoria.eventos(sid) if e.accion == "radicacion_confirmada")
    assert evento.actor == f"operador/{UNO}"


@pytest.mark.parametrize("personas", [{"nadie": (UNO,)}, {"operador": ()}, {"operador": ("con espacio",)}])
def test_una_lista_de_personas_mal_escrita_no_arranca(tmp_path, personas):
    cfg = _cfg(tmp_path, flujo=False, servicio_claves={"operador": hashlib.sha256(b"clave-operador").hexdigest()},
               servicio_personas=personas)
    with pytest.raises(ServicioMalConfigurado, match="RAD_SERVICIO_PERSONAS"):
        Servicio(cfg, procesador=_Falso())


def test_la_decision_de_una_persona_solo_la_deja_quien_puede_radicar(operacion):
    cliente, servicio = operacion
    c = servicio.flujo.p2
    sid = registrar(c.kb, [TEXTO_PQRD])
    assert c.p2.analizar(sid).motivos_revision[0] == "no_corresponde_al_area"
    ruta, elegido = f"/v1/casos/{sid}/radicar", {"tipo_solicitud": "determinacion_origen"}
    for encabezados in (LECTOR, CASI, SISTEMA):
        assert cliente.post(ruta, json=elegido, headers={**encabezados, "X-Persona": UNO}).status_code == 403
    assert cliente.post(ruta, json=elegido, headers={"X-Persona": UNO}).status_code == 401
    marca = {"actor": f"operador/{UNO}", "tipo_gestion": "medicina_laboral", "subtipo": "determinacion_origen"}
    con_todo = {**OPERADOR, "X-Persona": UNO}
    for cuerpo in ({"decision_persona": marca}, {**elegido, "decision_persona": marca}, {**elegido, "actor": "otro"}):
        assert cliente.post(ruta, json=cuerpo, headers=con_todo).status_code == 422
    for otra_ruta, cuerpo in ((f"/v1/casos/{sid}/reprocesar", {"decision_persona": marca}),
                              (f"/v1/casos/{sid}/cerrar-sin-radicar", {"motivo": "x", "decision_persona": marca})):
        assert cliente.post(otra_ruta, json=cuerpo, headers={**CASI, "X-Persona": UNO}).status_code == 422
    caso = c.kb.obtener_caso(sid)
    assert caso.decision_persona is None and caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO and c.sgdea.llamadas == 0
    assert "radicacion_confirmada" not in _acciones(servicio, sid)


def test_lo_que_pinta_la_pantalla_de_un_anexo_en_cuarentena_no_sale_del_original(operacion):
    cliente, servicio = operacion
    c = servicio.flujo.p2
    hostil = b"%PDF-1.4 hostil"
    solicitud = Solicitud(canal=Canal.CORREO, asunto="Soportes", cuerpo="Adjunto soportes.", anexos=[
        Anexo(nombre="macro.docm", tipo_mime_real="application/pdf", bloqueado=True,
              sha256=hashlib.sha256(hostil).hexdigest())])
    c.originales.retener(solicitud.id, [hostil])
    c.kb.guardar_solicitud(solicitud)
    pedidos = []
    monkeypatch_obtener = c.originales.obtener
    c.originales.obtener = lambda *a: pedidos.append(a) or monkeypatch_obtener(*a)
    anexo = solicitud.anexos[0].id
    con_persona = {**LECTOR, "X-Persona": UNO}
    assert cliente.get(f"/v1/casos/{solicitud.id}/documentos/{anexo}/original", headers=con_persona).status_code == 404
    imagen = cliente.get(f"/v1/casos/{solicitud.id}/imagenes/{anexo}-1.png", headers=LECTOR)
    assert imagen.status_code == 204 and imagen.content == b"" and pedidos == []


@pytest.mark.parametrize("ruta", [
    "/v1/casos/..%2F..%2Fetc%2Fpasswd", "/v1/casos/sol_x%00", "/v1/casos/%27%20OR%201=1--", "/v1/casos/a%0d%0aSet-Cookie:x",
    "/v1/casos/sol_x/documentos/..%2F..%2Fx/original", "/v1/casos/sol_x/imagenes/..%2F..%2Fx.png",
    "/v1/casos/" + "a" * 600, "/v1/replica/..%2Fcasos", "/v1/trabajos/..%2F..%2Fx",
])
def test_un_identificador_hostil_en_la_ruta_no_dice_nada_ni_llega_a_los_datos(operacion, ruta):
    cliente, _ = operacion
    respuesta = cliente.get(ruta, headers=OPERADOR)
    assert respuesta.status_code in (204, 404) and "Set-Cookie" not in respuesta.headers
    assert "Traceback" not in respuesta.text and "radicacion" not in respuesta.text and "passwd" not in respuesta.text


def test_otro_origen_no_lee_ni_con_la_clave_y_no_hay_permiso_entre_sitios(operacion):
    cliente, _ = operacion
    ajeno = {**OPERADOR, "Origin": "https://otro.example", "Access-Control-Request-Method": "POST"}
    previa = cliente.options("/v1/casos", headers=ajeno)
    assert previa.status_code in (403, 405) and "access-control-allow-origin" not in previa.headers
    leido = cliente.get("/v1/casos", headers={**OPERADOR, "Origin": "https://otro.example"})
    assert leido.status_code == 403 and "access-control-allow-origin" not in leido.headers
    nulo = cliente.get("/v1/casos", headers={**OPERADOR, "Origin": "null"})
    assert nulo.status_code == 403
    assert cliente.get("/v1/casos", headers={**OPERADOR, "Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert cliente.get("/v1/casos", headers={**OPERADOR, "Sec-Fetch-Site": "same-site"}).status_code == 403


def test_el_trabajo_de_un_caso_solo_lo_sigue_o_lo_cancela_quien_tiene_el_permiso(operacion, monkeypatch):
    cliente, servicio = operacion
    sid = _en_revision(servicio)
    soltar = threading.Event()
    monkeypatch.setattr(servicio.casos, "atender", lambda trabajo: soltar.wait(60))
    trabajo, _ = servicio.pedir_flujo(f"caso:{sid}")
    try:
        for ruta in (f"/v1/trabajos/{trabajo.id}", f"/v1/trabajos/{trabajo.id}/eventos", f"/v1/casos/{sid}/avance",
                     f"/v1/casos/{sid}", f"/v1/casos/{sid}/vista", "/v1/pantalla/bandeja", "/v1/correos"):
            assert cliente.get(ruta, headers=SISTEMA).status_code in (403, 404), ruta
        assert cliente.post(f"/v1/trabajos/{trabajo.id}/cancelar", headers=SISTEMA).status_code == 404
        assert cliente.post(f"/v1/trabajos/{trabajo.id}/cancelar", headers=LECTOR).status_code == 404
        assert cliente.get(f"/v1/trabajos/{trabajo.id}", headers=LECTOR).json()["estado"] in ("en_turno", "en_proceso")
        assert cliente.post(f"/v1/trabajos/{trabajo.id}/cancelar", headers=CASI).status_code == 422
        assert cliente.post(f"/v1/trabajos/{trabajo.id}/cancelar", headers={**CASI, "X-Persona": OTRA}).status_code == 200
        assert [(e.accion, e.actor, e.detalle) for e in servicio.flujo.p2.auditoria.eventos(sid)
                if e.accion == "trabajo_cancelado"] == [("trabajo_cancelado", f"casi/{OTRA}", {"trabajo": trabajo.id})]
    finally:
        soltar.set()
        servicio.gestor.esperar(trabajo.id, 30)


def test_la_pantalla_de_operacion_no_escribe_datos_como_html_ni_lleva_codigo_en_linea():
    pagina = (ESTATICOS / "operacion.html").read_text(encoding="utf-8")
    codigo = (ESTATICOS / "operacion.js").read_text(encoding="utf-8")
    app = (ESTATICOS / "app.js").read_text(encoding="utf-8")
    for nombre, texto in (("operacion.html", pagina), ("operacion.js", codigo)):
        assert not re.search(r"""[\s"'`]on[a-z]+\s*=\s*["'`$\\]""", texto), nombre
        assert not re.search(r"javascript:|document\.write|\beval\(|new Function|\.outerHTML|insertAdjacentHTML|srcdoc",
                             texto), nombre
    assert re.findall(r"<script\b[^>]*>", pagina) == ['<script src="/static/operacion.js">', '<script src="/static/app.js">']
    assert "<style" not in pagina and "<iframe" not in pagina and " style=" not in pagina
    assert not re.search(r"""(?:src|href)=["'](?!/static/|/favicon\.ico)""", pagina)
    escritos = re.findall(r"innerHTML\s*=\s*`(.*?)`;", codigo, re.S)
    assert len(escritos) == 1 and re.findall(r"\$\{(.*?)\}", escritos[0]) == ['error ? "" : "hidden"']
    assert "aviso.textContent = error" in codigo and 'credentials: "omit"' in codigo
    assert "localStorage" not in codigo and "document.cookie" not in codigo + app
    assert "<b>${esc(estadoCaso[2])}</b>" in app and "<b>${estadoCaso[2]}</b>" not in app


def test_el_original_se_entrega_a_una_persona_y_queda_a_su_nombre(operacion):
    cliente, servicio = operacion
    c = servicio.flujo.p2
    contenido = b"%PDF-1.4 dictamen"
    solicitud = Solicitud(canal=Canal.CORREO, asunto="Soportes", cuerpo="Adjunto soportes.", anexos=[
        Anexo(nombre="dictamen.pdf", tipo_mime_real="application/pdf", sha256=hashlib.sha256(contenido).hexdigest())])
    c.originales.retener(solicitud.id, [contenido])
    c.kb.guardar_solicitud(solicitud)
    ruta = f"/v1/casos/{solicitud.id}/documentos/{solicitud.anexos[0].id}/original"
    assert cliente.get(ruta, headers=LECTOR).status_code == 422
    assert cliente.get(ruta, headers={**OPERADOR, "X-Persona": OTRA}).status_code == 403
    assert c.auditoria.eventos(solicitud.id) == []
    entregado = cliente.get(ruta, headers={**LECTOR, "X-Persona": OTRA})
    assert entregado.content == contenido and entregado.headers["content-disposition"].startswith("attachment")
    assert "sandbox" in entregado.headers["content-security-policy"]
    assert [(e.accion, e.actor) for e in c.auditoria.eventos(solicitud.id)] == [("original_entregado", f"lector/{OTRA}")]


def test_al_arrancar_se_avisa_de_cada_sistema_que_decide_sin_personas_ligadas(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(Flujo, "iniciar", lambda self: None)
    nombres = ("lector", "operador", "casi")
    cfg = _cfg(tmp_path, servicio_claves={n: hashlib.sha256(f"clave-{n}".encode()).hexdigest() for n in nombres},
               servicio_permisos={"lector": ("casos.leer",), "operador": PERMISOS, "casi": SIN_RADICAR},
               servicio_personas={"operador": (UNO,)})
    with caplog.at_level("WARNING", logger="radicacion.servicio.api"):
        Servicio(cfg, procesador=_Falso())
    avisos = [r.getMessage() for r in caplog.records if "RAD_SERVICIO_PERSONAS" in r.getMessage()]
    assert len(avisos) == 1 and "el sistema casi " in avisos[0]
