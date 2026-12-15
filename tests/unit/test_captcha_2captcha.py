from __future__ import annotations

import httpx

from radicacion.adaptadores.captcha_2captcha import (
    URL_ENVIO,
    URL_RESULTADO,
    Captcha2Captcha,
    FallaCaptcha,
)
from radicacion.puertos import ResolutorCaptcha
from radicacion.transversal.resiliencia import CortaCircuitos

CLAVE = "clave-sintetica-0123456789"
PAGINA = "https://registro.ejemplo.test/consulta"


class DosCaptcha:
    """Responde el envío con un id y el resultado según `resultados` (uno por sondeo)."""

    def __init__(self, envio=None, resultados=("CAPCHA_NOT_READY", "token-ok")) -> None:
        self.envio = envio or {"status": 1, "request": "12345"}
        self.resultados = list(resultados)
        self.solicitudes: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.solicitudes.append(request)
        if str(request.url).startswith(URL_ENVIO):
            return httpx.Response(200, json=self.envio)
        valor = self.resultados.pop(0) if self.resultados else "CAPCHA_NOT_READY"
        return httpx.Response(200, json={"status": 0 if valor.isupper() else 1, "request": valor})


def resolutor(servidor, clave=CLAVE, circuito=None, **opciones) -> Captcha2Captcha:
    opciones.setdefault("dormir", lambda s: None)
    return Captcha2Captcha(clave, httpx.Client(transport=httpx.MockTransport(servidor)), circuito, **opciones)


def test_contrato_y_token_tras_esperar(caplog):
    servidor = DosCaptcha()
    r = resolutor(servidor)
    assert isinstance(r, ResolutorCaptcha)
    assert r.resolver("turnstile", "0x4AAA-sitekey", PAGINA) == "token-ok"
    envio = dict(x.split("=", 1) for x in servidor.solicitudes[0].content.decode().split("&"))
    assert (envio["method"], envio["sitekey"], envio["json"]) == ("turnstile", "0x4AAA-sitekey", "1")
    assert str(servidor.solicitudes[0].url) == URL_ENVIO and str(servidor.solicitudes[1].url).startswith(URL_RESULTADO)
    assert all(s.url.scheme == "https" for s in servidor.solicitudes)
    assert CLAVE not in caplog.text and "token-ok" not in caplog.text and "sitekey" not in caplog.text


def test_metodos_por_tipo_de_reto():
    for tipo, metodo, parametro in (("recaptcha_v2", "userrecaptcha", "googlekey"), ("hcaptcha", "hcaptcha", "sitekey")):
        servidor = DosCaptcha(resultados=("token-ok",))
        assert resolutor(servidor).resolver(tipo, "llave", PAGINA) == "token-ok"
        envio = servidor.solicitudes[0].content.decode()
        assert f"method={metodo}" in envio and f"{parametro}=llave" in envio


def test_recaptcha_enterprise_v3_con_accion_y_puntaje():
    servidor = DosCaptcha(resultados=("token-ok",))
    assert resolutor(servidor).resolver("recaptcha_v3_enterprise", "llave", PAGINA, "LOGIN") == "token-ok"
    envio = dict(x.split("=", 1) for x in servidor.solicitudes[0].content.decode().split("&"))
    assert (envio["method"], envio["googlekey"], envio["version"], envio["enterprise"], envio["action"],
            envio["min_score"]) == ("userrecaptcha", "llave", "v3", "1", "LOGIN", "0.9")


def test_sin_clave_o_reto_no_soportado_no_llama():
    servidor = DosCaptcha()
    assert resolutor(servidor, clave=None).resolver("turnstile", "k", PAGINA) is None
    assert resolutor(servidor).resolver("imagen", "k", PAGINA) is None
    assert not servidor.solicitudes


def test_reto_sin_solucion_no_cuenta_como_caida():
    circuito = CortaCircuitos(1, 60, excepciones=(FallaCaptcha,), nombre="captcha")
    r = resolutor(DosCaptcha(resultados=("ERROR_CAPTCHA_UNSOLVABLE",)), circuito=circuito)
    assert r.resolver("turnstile", "k", PAGINA) is None
    assert circuito.estado == CortaCircuitos.CERRADO


def test_clave_invalida_o_sin_saldo_abre_el_circuito(caplog):
    circuito = CortaCircuitos(5, 60, excepciones=(FallaCaptcha,), nombre="captcha")
    servidor = DosCaptcha(envio={"status": 0, "request": "ERROR_ZERO_BALANCE"})
    r = resolutor(servidor, circuito=circuito)
    assert r.resolver("turnstile", "k", PAGINA) is None
    assert circuito.estado == CortaCircuitos.ABIERTO and "ERROR_ZERO_BALANCE" in caplog.text
    assert r.resolver("turnstile", "k", PAGINA) is None and len(servidor.solicitudes) == 1


def test_servicio_caido_o_respuesta_ilegible():
    def caido(request):
        raise httpx.ConnectError("sin conexión", request=request)

    def ilegible(request):
        return httpx.Response(200, text="<html>no es json</html>")

    def error(request):
        return httpx.Response(502, text="bad gateway")

    circuito = CortaCircuitos(3, 60, excepciones=(FallaCaptcha,), nombre="captcha")
    for servidor in (caido, ilegible, error):
        assert resolutor(servidor, circuito=circuito).resolver("turnstile", "k", PAGINA) is None
    assert circuito.estado == CortaCircuitos.ABIERTO


def test_respuesta_hostil_no_llega_a_los_registros(caplog):
    servidor = DosCaptcha(envio={"status": 0, "request": "<script>alert(1)</script> " + CLAVE})
    assert resolutor(servidor).resolver("turnstile", "k", PAGINA) is None
    assert "respuesta_no_reconocida" in caplog.text and CLAVE not in caplog.text and "script" not in caplog.text


def test_tiempo_agotado():
    reloj = [0.0]

    def dormir(segundos):
        reloj[0] += segundos

    servidor = DosCaptcha(resultados=())
    r = resolutor(servidor, espera_maxima_s=20, espera_inicial_s=5, intervalo_s=5, dormir=dormir,
                  reloj=lambda: reloj[0])
    assert r.resolver("turnstile", "k", PAGINA) is None
    assert 2 <= len(servidor.solicitudes) <= 6 and reloj[0] <= 20
