from __future__ import annotations

import asyncio
import hashlib
import json
import socket
import threading
import time

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr

from radicacion.servicio import api as modulo
from radicacion.servicio import entregas
from radicacion.servicio.api import Limite, LimiteDeTamano, Servicio, crear_api
from radicacion.servicio.entregas import DestinoInvalido, destino_publico, validar_destinos
from tests.unit.test_servicio_api import CORREO, LLAVE, _cfg, _enviar, _Falso, _procesar

CLAVES = {n: hashlib.sha256(f"clave-{n}".encode()).hexdigest() for n in ("a", "b")}
DE_A, DE_B = {"Authorization": "Bearer clave-a"}, {"Authorization": "Bearer clave-b"}


@pytest.fixture()
def api(tmp_path):
    cfg = _cfg(tmp_path, servicio_claves=CLAVES)
    falso = _Falso()
    servicio = Servicio(cfg, procesador=falso)
    with TestClient(crear_api(cfg, servicio), headers=DE_A) as cliente:
        yield cliente, falso, servicio


@pytest.mark.parametrize("url", [
    "https://169.254.169.254/latest/meta-data/", "https://127.0.0.1/", "https://127.1/", "https://2130706433/",
    "https://0x7f000001/", "https://0177.0.0.1/", "https://localhost/", "https://LOCALHOST./", "https://caja.localhost/",
    "https://10.0.0.8/resultados", "https://172.16.4.4/", "https://192.168.1.10:8443/", "https://100.64.0.1/",
    "https://[::1]/", "https://[fd00::1]/", "https://[fe80::1]/", "https://[::ffff:10.0.0.1]/", "https://0.0.0.0/",
    "https://metadata.google.internal/", "https://intranet/", "https://gestor.local/", "https://equipo.lan/",
    "https://127.0.0.1./", "https://10.0.0.8./",
])
def test_un_destino_del_propio_equipo_o_de_la_red_interna_no_se_configura(url):
    with pytest.raises(DestinoInvalido, match="dirección pública"):
        validar_destinos({"gestor": url}, local=False)
    assert validar_destinos({"gestor": url}, local=True) == {"gestor": url}


def test_un_destino_publico_se_configura():
    destinos = {"gestor": "https://gestor.example/resultados", "otro": "https://8.8.8.8:8443/x"}
    assert validar_destinos(destinos, local=False) == destinos


def _fuera_de_local(tmp_path, monkeypatch, responder) -> Servicio:
    monkeypatch.setattr("radicacion.app.contenedor.exigir_servicio", lambda cfg: None)
    cfg = _cfg(tmp_path, ambiente="dev", servicio_claves=CLAVES, servicio_llave_firma=SecretStr(LLAVE),
               servicio_destinos={"gestor": "https://gestor.example/resultados"})
    return Servicio(cfg, procesador=_Falso(), http=httpx.Client(transport=httpx.MockTransport(responder)))


def _resuelve_a(monkeypatch, *direcciones: str) -> None:
    def falso(host, puerto, **_):
        if not direcciones:
            raise socket.gaierror("sin respuesta")
        return [(socket.AF_INET6 if ":" in d else socket.AF_INET, socket.SOCK_STREAM, 6, "", (d, puerto)) for d in direcciones]
    monkeypatch.setattr(entregas.socket, "getaddrinfo", falso)


@pytest.mark.parametrize("direcciones, motivo", [
    (("10.0.0.5",), "destino_no_publico"), (("169.254.169.254",), "destino_no_publico"), (("127.0.0.1",), "destino_no_publico"),
    (("8.8.8.8", "192.168.0.7"), "destino_no_publico"), (("::ffff:127.0.0.1",), "destino_no_publico"),
    (("fe80::1%eth0",), "destino_no_publico"), (("::1",), "destino_no_publico"), ((), "destino_sin_resolver"),
])
def test_un_destino_que_resuelve_a_la_red_interna_no_recibe_el_resultado(tmp_path, monkeypatch, direcciones, motivo):
    recibidos = []
    servicio = _fuera_de_local(tmp_path, monkeypatch, lambda p: recibidos.append(p) or httpx.Response(200))
    trabajo = _procesar(servicio)
    _resuelve_a(monkeypatch, *direcciones)
    assert destino_publico("https://gestor.example/resultados") == motivo
    assert servicio.entregas.entregar_una() and recibidos == []
    assert servicio._entregas.estado(trabajo) == "pendiente"
    _resuelve_a(monkeypatch, "8.8.8.8", "2001:4860:4860::8888")
    hora = time.time() + 3600
    servicio.entregas._reloj = lambda: hora
    assert servicio.entregas.entregar_una() and len(recibidos) == 1 and servicio._entregas.estado(trabajo) == "entregada"
    assert str(recibidos[0].url) == "https://gestor.example/resultados"
    servicio.detener()


def test_la_entrega_no_sigue_redirecciones_ni_lleva_la_clave_de_quien_envio(tmp_path, monkeypatch):
    recibidos = []
    servicio = _fuera_de_local(tmp_path, monkeypatch, lambda p: recibidos.append(p) or httpx.Response(
        307, headers={"Location": "https://169.254.169.254/"}))
    _procesar(servicio)
    _resuelve_a(monkeypatch, "8.8.8.8")
    assert servicio.entregas.entregar_una() and len(recibidos) == 1
    assert "authorization" not in recibidos[0].headers and LLAVE.encode() not in recibidos[0].content
    assert int(recibidos[0].headers["X-Radicacion-Momento"]) == pytest.approx(time.time(), abs=5)
    assert json.loads(recibidos[0].content)["trabajo"] == recibidos[0].headers["X-Radicacion-Entrega"]
    servicio.detener()


def test_cada_respuesta_lleva_las_cabeceras_de_seguridad(api, tmp_path):
    cliente, _, _ = api
    propia = _enviar(cliente).json()
    respuestas = [cliente.get("/salud"), cliente.get(f"/v1/trabajos/{propia['trabajo']}"),
                  cliente.get(f"/v1/trabajos/{propia['trabajo']}/eventos"), cliente.get("/v1/trabajos/x", headers={"Authorization": ""}),
                  cliente.get("/v1/trabajos/no-existe"), cliente.get("/no-existe"), cliente.put("/v1/solicitudes"),
                  cliente.post("/v1/solicitudes", data={"prioridad": "otra"}),
                  cliente.post("/v1/solicitudes", content=b"x", headers={"Content-Length": "999999999999"})]
    assert [r.status_code for r in respuestas] == [200, 200, 200, 401, 404, 404, 405, 422, 413]
    for r in respuestas:
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["cache-control"] == "no-store", r.url
        assert r.headers["x-frame-options"] == "DENY" and r.headers["referrer-policy"] == "no-referrer", r.url
        assert r.headers["content-security-policy"] == "default-src 'none'; frame-ancestors 'none'", r.url
        assert "server" not in r.headers and "access-control-allow-origin" not in r.headers
        assert "strict-transport-security" not in r.headers
    cfg = _cfg(tmp_path / "otro", servicio_claves=CLAVES)
    with TestClient(crear_api(cfg.model_copy(update={"ambiente": "prd"}), Servicio(cfg, procesador=_Falso()))) as fuera:
        assert fuera.get("/salud").headers["strict-transport-security"].startswith("max-age=31536000")


def test_la_descripcion_de_la_api_solo_se_publica_en_local(tmp_path):
    cfg = _cfg(tmp_path, servicio_claves=CLAVES)
    servicio = Servicio(cfg, procesador=_Falso())
    with TestClient(crear_api(cfg.model_copy(update={"ambiente": "prd"}), servicio)) as fuera:
        for ruta in ("/openapi.json", "/docs", "/redoc", "/docs/oauth2-redirect"):
            assert fuera.get(ruta).status_code == 404, ruta
            assert fuera.get(ruta, headers=DE_A).status_code == 404, ruta
    with TestClient(crear_api(cfg, servicio)) as local:
        assert local.get("/openapi.json").status_code == 200 and local.get("/docs").status_code == 200
        assert "content-security-policy" not in local.get("/docs").headers


def test_un_trabajo_de_otro_sistema_responde_igual_que_uno_que_no_existe(api):
    cliente, _, _ = api
    propia = _enviar(cliente).json()
    for sufijo, metodo in (("", "get"), ("/eventos", "get"), ("/cancelar", "post")):
        ajeno = getattr(cliente, metodo)(f"/v1/trabajos/{propia['trabajo']}{sufijo}", headers=DE_B)
        nada = getattr(cliente, metodo)(f"/v1/trabajos/tra_0000000000000000{sufijo}", headers=DE_B)
        assert (ajeno.status_code, ajeno.json()) == (nada.status_code, nada.json()) == (404, {"detail": "el trabajo no existe"})
    ajena = cliente.get(f"/v1/solicitudes/{propia['solicitud']}", headers=DE_B)
    nada = cliente.get("/v1/solicitudes/sol_000000000000000000000000", headers=DE_B)
    assert (ajena.status_code, ajena.json()) == (nada.status_code, nada.json())


def test_lo_que_se_envia_mal_no_vuelve_en_el_error(api):
    cliente, _, _ = api
    propia = _enviar(cliente).json()
    ruta = f"/v1/solicitudes/{propia['solicitud']}/reprocesar"
    respuestas = [cliente.post(ruta, json={"despues_de": "x", "otro": "secreto-1000000012"}),
                  cliente.post(ruta, json={"despues_de": "secreto-1000000012" * 5}),
                  cliente.post(ruta, content=b'{"despues_de": "secreto-1000000012"', headers={"Content-Type": "application/json"}),
                  cliente.post(ruta, content=b"[" * 100000, headers={"Content-Type": "application/json"}),
                  cliente.post(ruta, content=b"despues_de=secreto-1000000012", headers={"Content-Type": "text/plain"}),
                  cliente.get(f"/v1/trabajos/{propia['trabajo']}/eventos", headers={"Last-Event-ID": "secreto-1000000012"}),
                  cliente.post("/v1/solicitudes", data={"datos": "[" * 100000}),
                  cliente.post("/v1/solicitudes", data={"datos": json.dumps({"cuerpo": "x", "otro": "secreto-1000000012"})})]
    for r in respuestas:
        assert r.status_code in (400, 422), r.text
        assert "secreto" not in r.text and "Traceback" not in r.text and '"input"' not in r.text, r.text
    assert respuestas[0].json() == {"detail": [{"campo": "body.otro", "motivo": "Extra inputs are not permitted"}]}


def test_cada_sistema_tiene_un_cupo_por_minuto_que_no_gasta_el_de_los_demas(tmp_path, monkeypatch):
    monkeypatch.setattr(modulo, "ENVIOS_POR_MINUTO", 3)
    monkeypatch.setattr(modulo, "CONSULTAS_POR_MINUTO", 5)
    cfg = _cfg(tmp_path, servicio_claves=CLAVES)
    with TestClient(crear_api(cfg, Servicio(cfg, procesador=_Falso())), headers=DE_A) as cliente:
        envios = [_enviar(cliente, CORREO + str(k).encode()) for k in range(5)]
        assert [r.status_code for r in envios] == [202, 202, 202, 429, 429]
        assert envios[-1].headers["retry-after"] == "60" and envios[-1].json() == {"detail": "demasiadas peticiones"}
        trabajo = envios[0].json()["trabajo"]
        assert [cliente.get(f"/v1/trabajos/{trabajo}").status_code for _ in range(7)] == [200] * 5 + [429] * 2
        assert cliente.post(f"/v1/trabajos/{trabajo}/cancelar").status_code == 429
        assert _enviar(cliente, headers=DE_B).status_code == 202 and cliente.get("/salud").status_code == 200
        assert cliente.get(f"/v1/trabajos/{trabajo}", headers={"Authorization": "Bearer otra"}).status_code == 401


def test_el_cupo_se_renueva_al_pasar_el_minuto():
    ahora = [1000.0]
    limite = Limite(2, reloj=lambda: ahora[0])
    assert [limite.pasa("a") for _ in range(3)] == [True, True, False] and limite.pasa("b")
    ahora[0] += 59
    assert not limite.pasa("a")
    ahora[0] += 1
    assert limite.pasa("a")


def test_los_seguimientos_abiertos_de_un_sistema_tienen_tope(api, monkeypatch):
    cliente, falso, servicio = api
    monkeypatch.setattr(modulo, "SEGUIMIENTOS_A_LA_VEZ", 1)
    falso.seguir.clear()
    trabajo = _enviar(cliente).json()["trabajo"]
    abierto = threading.Thread(target=lambda: cliente.get(f"/v1/trabajos/{trabajo}/eventos"), daemon=True)
    abierto.start()
    fin = time.monotonic() + 10
    while not servicio.seguimientos.abiertos("a") and time.monotonic() < fin:
        time.sleep(0.02)
    otro = cliente.get(f"/v1/trabajos/{trabajo}/eventos")
    falso.seguir.set()
    abierto.join(10)
    assert otro.status_code == 429 and otro.headers["retry-after"] == "60"
    assert servicio.seguimientos.abiertos() == 0 and cliente.get(f"/v1/trabajos/{trabajo}/eventos").status_code == 200


def test_un_cuerpo_que_llega_a_cuentagotas_se_corta(monkeypatch):
    monkeypatch.setattr(modulo, "ESPERA_CUERPO_S", 0.05)
    leidos = []

    async def lee_todo(scope, receive, send):
        while True:
            mensaje = await receive()
            leidos.append(mensaje)
            if not mensaje.get("more_body"):
                break
        leidos.append(await receive())

    def con(mensajes, pausa):
        cola = iter(mensajes)

        async def receive():
            await asyncio.sleep(pausa)
            return next(cola)
        return receive
    alcance = {"type": "http", "headers": [(b"content-length", b"10")]}
    trozo, fin, corte = ({"type": "http.request", "body": b"x", "more_body": True}, {"type": "http.request", "body": b"y"},
                         {"type": "http.disconnect"})
    with pytest.raises(HTTPException) as error:
        asyncio.run(LimiteDeTamano(lee_todo, 1000)(alcance, con([trozo, fin, corte], 0.3), None))
    assert error.value.status_code == 408 and leidos == []
    monkeypatch.setattr(modulo, "ESPERA_CUERPO_S", 0.5)
    monkeypatch.setattr(modulo, "TOPE_CUERPO_S", 0.4)
    with pytest.raises(HTTPException) as error:
        asyncio.run(LimiteDeTamano(lee_todo, 1000)(alcance, con([trozo] * 50 + [fin, corte], 0.05), None))
    assert error.value.status_code == 408 and 1 <= len(leidos) < 10
    leidos.clear()
    monkeypatch.setattr(modulo, "TOPE_CUERPO_S", 300.0)
    monkeypatch.setattr(modulo, "ESPERA_CUERPO_S", 0.2)

    def despues(mensajes):
        cola = iter(mensajes)

        async def receive():
            mensaje = next(cola)
            await asyncio.sleep(0.5 if mensaje is corte else 0)
            return mensaje
        return receive
    asyncio.run(LimiteDeTamano(lee_todo, 1000)(alcance, despues([trozo, fin, corte]), None))
    assert leidos == [trozo, fin, corte]


def test_el_servidor_arranca_con_tope_de_conexiones_y_solo_en_el_equipo_si_no_hay_claves(tmp_path, monkeypatch):
    import uvicorn

    from radicacion.servicio import __main__ as arranque
    arrancados, creados = [], []
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: arrancados.append(self.config))
    monkeypatch.setattr(modulo, "Servicio", lambda cfg: creados.append(Servicio(cfg, procesador=_Falso())) or creados[-1])
    for variable in ("RAD_SERVICIO_CLAVES", "RAD_SERVICIO_DESTINOS", "PORT"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("RAD_AMBIENTE", "local")
    monkeypatch.setenv("RAD_DIR_DATOS", str(tmp_path / "datos"))
    assert arranque.main() == 0
    monkeypatch.setenv("RAD_SERVICIO_CLAVES", json.dumps(CLAVES))
    assert arranque.main() == 0
    sin_claves, con_claves = arrancados
    assert (sin_claves.host, con_claves.host) == ("127.0.0.1", "0.0.0.0")
    for config in arrancados:
        assert config.limit_concurrency == 200 and config.timeout_keep_alive == 5
        assert config.h11_max_incomplete_event_size == 16384 and not config.server_header and not config.access_log
    for servicio in creados:
        servicio.detener()
