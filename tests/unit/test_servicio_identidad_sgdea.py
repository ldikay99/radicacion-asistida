"""La sesión del SGDEA: ms-auth dice quién es la persona y qué puede hacer."""
from __future__ import annotations

import base64
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from radicacion.config import Config
from radicacion.servicio import api as modulo
from radicacion.servicio.api import PERMISOS, Servicio, ServicioMalConfigurado, crear_api
from radicacion.servicio.flujo import Flujo
from radicacion.servicio.identidad_sgdea import (
    CACHE_S,
    FALLAS_SEGUIDAS,
    PAUSA_S,
    RECIENTE_S,
    RUTA,
    IdentidadSgdea,
    MsAuthNoDisponible,
    TokenDescartado,
    TokenNoValido,
    es_token,
)
from tests.unit.test_servicio_api import _Falso
from tests.unit.test_servicio_casos import OPERACION, PERSONA, _acciones, _claves, _en_revision
from tests.unit.test_servicio_flujo import _cfg

URL = "http://ms-auth.example:8080"
TODOS = [f"radicacionasistida.{p}" for p in PERMISOS]


def _token(nombre: str, vence_s: float = 3600) -> str:
    def parte(datos: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(datos).encode()).decode().rstrip("=")
    return f"{parte({'alg': 'RS256'})}.{parte({'preferred_username': 'otro', 'n': nombre, 'exp': time.time() + vence_s})}.firma"


def _con(token: str, **otras: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **otras}


class _MsAuth:
    def __init__(self) -> None:
        self.personas: dict[str, tuple[str, list[str]]] = {}
        self.falla: int | Exception | None = None
        self.pedidos: list[httpx.Request] = []

    def __call__(self, pedido: httpx.Request) -> httpx.Response:
        self.pedidos.append(pedido)
        if isinstance(self.falla, Exception):
            raise self.falla
        if self.falla:
            return httpx.Response(self.falla)
        persona = self.personas.get(pedido.headers["authorization"].removeprefix("Bearer "))
        if persona is None:
            return httpx.Response(401)
        return httpx.Response(200, json={"username": persona[0], "roles": ["R"], "autoridades": ["R", *persona[1]],
                                         "version": 1}, headers={"Set-Cookie": f"JSESSIONID={len(self.pedidos)}; Path=/"})


@pytest.fixture()
def sesion(tmp_path, monkeypatch):
    monkeypatch.setattr(Flujo, "iniciar", lambda self: None)
    ms_auth = _MsAuth()
    cfg = _cfg(tmp_path, ms_auth_url=URL, servicio_claves=_claves("operador"), servicio_permisos={"operador": PERMISOS})
    servicio = Servicio(cfg, procesador=_Falso())
    servicio.sgdea = IdentidadSgdea(URL, httpx.MockTransport(ms_auth))
    with TestClient(crear_api(cfg, servicio)) as cliente:
        yield cliente, servicio, ms_auth


def test_la_persona_y_sus_permisos_salen_de_ms_auth(sesion):
    cliente, servicio, ms_auth = sesion
    sid, lee, decide = _en_revision(servicio), _token("lee"), _token("decide")
    ms_auth.personas = {lee: ("ana", TODOS[1:2]), decide: ("luis", TODOS)}
    assert cliente.get("/v1/sesion", headers=_con(lee)).json()["permisos"] == ["casos.leer"]
    assert cliente.get("/v1/pantalla/bandeja", headers=_con(lee)).status_code == 200
    cierre = {"url": f"/v1/casos/{sid}/cerrar-sin-radicar", "json": {"motivo": "no es de ML"}}
    assert cliente.post(**cierre, headers=_con(lee)).status_code == 403
    assert cliente.post("/v1/solicitudes", headers=_con(decide), files={"mensaje": ("m.eml", b"x")}).status_code == 403
    assert cliente.post(**cierre, headers=_con(decide, **PERSONA)).status_code == 200
    assert _acciones(servicio, sid)[-1][1] == "sgdea/luis"
    assert {p.url.path for p in ms_auth.pedidos} == {RUTA} and len(ms_auth.pedidos) == 2


def test_sin_sesion_valida_no_hay_acceso_y_solo_las_claves_cuentan_como_intento(sesion):
    cliente, _, ms_auth = sesion
    vigente = _token("vigente")
    ms_auth.personas = {vigente: ("ana", TODOS)}
    for _ in range(modulo.CLAVES_INVALIDAS_POR_MINUTO + 2):
        assert cliente.get("/v1/casos", headers=_con(_token("ajeno"))).status_code == 401
    assert cliente.get("/v1/casos", headers=OPERACION).status_code == 200
    for _ in range(modulo.CLAVES_INVALIDAS_POR_MINUTO):
        assert cliente.get("/v1/casos").status_code == 401
    assert cliente.get("/v1/casos").status_code == 429
    assert cliente.get("/v1/casos", headers=_con(vigente)).status_code == 200


@pytest.mark.parametrize("falla", [500, 503, 302, httpx.ConnectError("caído"), httpx.ReadTimeout("lento")])
def test_si_ms_auth_falla_no_hay_acceso(sesion, caplog, falla):
    cliente, _, ms_auth = sesion
    ms_auth.falla, token = falla, _token("x")
    respuesta = cliente.get("/v1/casos", headers=_con(token))
    assert respuesta.status_code == 503 and respuesta.headers["retry-after"] == "5"
    assert token not in caplog.text


def test_un_usuario_con_otros_caracteres_consulta_pero_no_decide(sesion):
    cliente, servicio, ms_auth = sesion
    token, sid = _token("raro"), _en_revision(servicio)
    ms_auth.personas = {token: ("ana maría/x", TODOS)}
    assert cliente.get("/v1/sesion", headers=_con(token, **PERSONA)).status_code == 200
    assert cliente.post(f"/v1/casos/{sid}/cerrar-sin-radicar", json={"motivo": "x"}, headers=_con(token)).status_code == 422


def test_la_respuesta_se_guarda_poco_y_menos_para_lo_que_cambia_algo(monkeypatch):
    ms_auth, reloj = _MsAuth(), [1000.0]
    largo, vencido = _token("largo"), _token("vencido", -1)
    ms_auth.personas = {largo: ("ana", TODOS), vencido: ("ana", TODOS)}
    sgdea = IdentidadSgdea(URL, httpx.MockTransport(ms_auth))
    monkeypatch.setattr("radicacion.servicio.identidad_sgdea.time.monotonic", lambda: reloj[0])
    for espera, maximo, consultas in ((0, CACHE_S, 1), (RECIENTE_S - 1, RECIENTE_S, 1), (2, CACHE_S, 1), (0, RECIENTE_S, 2),
                                      (CACHE_S - 1, CACHE_S, 2), (2, CACHE_S, 3)):
        reloj[0] += espera
        sgdea.de(largo, maximo)
        assert len(ms_auth.pedidos) == consultas
    with pytest.raises(TokenDescartado):
        sgdea.de(vencido)
    assert len(ms_auth.pedidos) == 3 and not any(largo in k for k in sgdea._cache)


def test_las_peticiones_simultaneas_de_una_sesion_hacen_una_sola_consulta():
    ms_auth, abierta, token = _MsAuth(), threading.Event(), _token("ana")
    ms_auth.personas = {token: ("ana", TODOS)}

    def lenta(pedido: httpx.Request) -> httpx.Response:
        abierta.wait(5)
        return ms_auth(pedido)
    sgdea = IdentidadSgdea(URL, httpx.MockTransport(lenta))
    with ThreadPoolExecutor(8) as hilos:
        espera = [hilos.submit(sgdea.de, token) for _ in range(8)]
        time.sleep(0.2)
        abierta.set()
        assert {e.result().persona for e in espera} == {"ana"}
    assert len(ms_auth.pedidos) == 1 and not sgdea._en_curso


def test_si_ms_auth_falla_seguido_se_deja_descansar(monkeypatch):
    ms_auth, reloj, token = _MsAuth(), [1000.0], _token("ana")
    ms_auth.personas, ms_auth.falla = {token: ("ana", TODOS)}, 503
    sgdea = IdentidadSgdea(URL, httpx.MockTransport(ms_auth))
    monkeypatch.setattr("radicacion.servicio.identidad_sgdea.time.monotonic", lambda: reloj[0])
    for _ in range(FALLAS_SEGUIDAS + 5):
        with pytest.raises(MsAuthNoDisponible):
            sgdea.de(token)
    assert len(ms_auth.pedidos) == FALLAS_SEGUIDAS
    ms_auth.falla = None
    reloj[0] += PAUSA_S
    assert sgdea.de(token).persona == "ana"


@pytest.mark.parametrize("falla", [400, 431, 500, httpx.ReadTimeout("lento")])
def test_los_tokens_de_un_desconocido_no_dejan_en_pausa_a_quien_ya_entro(falla):
    ms_auth, ana = _MsAuth(), _token("ana")
    ms_auth.personas = {ana: ("ana", TODOS)}
    sgdea = IdentidadSgdea(URL, httpx.MockTransport(ms_auth))
    sgdea.de(ana)
    ms_auth.falla = falla
    for n in range(FALLAS_SEGUIDAS + 2):
        with pytest.raises((TokenNoValido, MsAuthNoDisponible)):
            sgdea.de(_token(f"dañado{n}"))
    ms_auth.falla = None
    assert sgdea.de(ana, 0).persona == "ana"
    if falla in (400, 431):
        luis = _token("luis")
        ms_auth.personas[luis] = ("luis", TODOS)
        assert sgdea.de(luis).persona == "luis"


def test_al_cerrar_sesion_se_corta_el_avance_en_vivo(sesion, monkeypatch):
    cliente, servicio, ms_auth = sesion
    token, sid = _token("ana"), _en_revision(servicio)
    ms_auth.personas = {token: ("ana", TODOS)}

    async def avance(self, *_):
        yield "data: antes\n\n"
        ms_auth.personas.clear()
        servicio.sgdea._cache.clear()
        yield "data: despues\n\n"
    monkeypatch.setattr("radicacion.servicio.pantalla.Pantalla.avance", avance)
    monkeypatch.setattr(modulo, "CACHE_S", 0)
    recibido = cliente.get(f"/v1/casos/{sid}/avance", headers=_con(token)).text
    assert "antes" in recibido and "despues" not in recibido


def test_la_cookie_de_una_persona_no_viaja_con_el_token_de_otra():
    ms_auth, ana, luis = _MsAuth(), _token("ana"), _token("luis")
    ms_auth.personas = {ana: ("ana", TODOS), luis: ("luis", TODOS)}
    sgdea = IdentidadSgdea(URL, httpx.MockTransport(ms_auth))
    assert [sgdea.de(t).persona for t in (ana, luis)] == ["ana", "luis"]
    assert not any("cookie" in p.headers for p in ms_auth.pedidos)


def test_los_tokens_falsos_de_uno_no_dejan_por_fuera_a_su_oficina(sesion, monkeypatch):
    cliente, servicio, ms_auth = sesion
    vigente, nuevo = _token("vigente"), _token("nuevo")
    ms_auth.personas = {vigente: ("ana", TODOS), nuevo: ("luis", TODOS)}
    assert cliente.get("/v1/casos", headers=_con(vigente)).status_code == 200
    for n in range(modulo.SESIONES_RECHAZADAS_POR_MINUTO):
        assert cliente.get("/v1/casos", headers=_con(_token(f"falso{n}"))).status_code == 401
    assert cliente.get("/v1/casos", headers=_con(nuevo)).status_code == 200
    monkeypatch.setattr(modulo, "SESIONES_NUEVAS_CON_RECHAZOS", 2)
    monkeypatch.setattr(modulo, "SESIONES_RECHAZADAS_POR_MINUTO", 1)
    lleno = TestClient(crear_api(servicio.cfg, servicio))
    assert lleno.get("/v1/casos", headers=_con(_token("falso"))).status_code == 401
    consultas = len(ms_auth.pedidos) + 2
    for n in range(4):
        assert lleno.get("/v1/casos", headers=_con(_token(f"vencido{n}", -1))).status_code == 401
    assert [lleno.get("/v1/casos", headers=_con(_token(f"otro{n}"))).status_code for n in range(4)] == [401, 401, 429, 429]
    assert len(ms_auth.pedidos) == consultas
    servicio.sgdea._cache = {h: (0.0, 0.0, quien) for h, (_, _, quien) in servicio.sgdea._cache.items()}
    assert lleno.get("/v1/casos", headers=_con(vigente)).status_code == 200
    assert len(ms_auth.pedidos) == consultas + 1
    del ms_auth.personas[vigente]
    servicio.sgdea._cache = {h: (0.0, 0.0, quien) for h, (_, _, quien) in servicio.sgdea._cache.items()}
    assert [lleno.get("/v1/casos", headers=_con(vigente)).status_code for _ in range(2)] == [401, 429]


def test_solo_lo_que_tiene_forma_de_token_va_a_ms_auth():
    assert es_token(_token("x"))
    assert not any(es_token(x) for x in ("", "clave", "a.b.c", "..", "e30.e30.x", "ñ.ñ.ñ"))


def test_fuera_de_local_no_arranca_abierto(tmp_path, monkeypatch):
    monkeypatch.setattr("radicacion.app.contenedor.exigir_servicio", lambda cfg: None)
    with pytest.raises(ServicioMalConfigurado, match="RAD_MS_AUTH_URL o RAD_SERVICIO_CLAVES"):
        Servicio(_cfg(tmp_path, ambiente="dev", flujo=False), procesador=_Falso())
    with pytest.raises(ServicioMalConfigurado, match="sgdea"):
        Servicio(_cfg(tmp_path, flujo=False, servicio_claves=_claves("sgdea")), procesador=_Falso())


@pytest.mark.parametrize("url", ["ms-auth:8080", "http://ms-auth/", "http://ms-auth/api", "http://u:c@ms-auth", "ftp://x"])
def test_la_direccion_de_ms_auth_va_sin_ruta(url):
    with pytest.raises(ValidationError):
        Config(_env_file=None, ms_auth_url=url)
