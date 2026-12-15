"""Resolución de retos con 2Captcha (turnstile, reCAPTCHA v2, reCAPTCHA Enterprise v3 y hCaptcha)."""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable

import httpx

from radicacion.transversal.resiliencia import (
    CircuitoAbierto,
    CortaCircuitos,
    Presupuesto,
)

log = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

URL_ENVIO = "https://2captcha.com/in.php"
URL_RESULTADO = "https://2captcha.com/res.php"
PUNTAJE_V3 = 0.9
METODOS = {"turnstile": ("turnstile", "sitekey", {}), "recaptcha_v2": ("userrecaptcha", "googlekey", {}),
           "recaptcha_v3_enterprise": ("userrecaptcha", "googlekey",
                                       {"version": "v3", "enterprise": 1, "min_score": PUNTAJE_V3}),
           "hcaptcha": ("hcaptcha", "sitekey", {})}
_NO_LISTO = "CAPCHA_NOT_READY"
_ERRORES_DE_CUENTA = frozenset({"ERROR_WRONG_USER_KEY", "ERROR_KEY_DOES_NOT_EXIST", "ERROR_ZERO_BALANCE",
                                "ERROR_IP_NOT_ALLOWED", "IP_BANNED"})
_CODIGO = re.compile(r"[A-Z_]{1,40}")


class FallaCaptcha(RuntimeError):
    """2Captcha no respondió algo utilizable: cuenta en el corta-circuitos."""


class _ErrorCuenta(FallaCaptcha):
    """Clave inválida, sin saldo o IP no permitida: no se resuelve reintentando."""


class Captcha2Captcha:
    def __init__(self, clave: str | None, http: httpx.Client | None = None, circuito: CortaCircuitos | None = None,
                 *, timeout_s: float = 20.0, espera_maxima_s: float = 50.0, espera_inicial_s: float = 5.0,
                 intervalo_s: float = 5.0, dormir: Callable[[float], None] = time.sleep,
                 reloj: Callable[[], float] = time.monotonic) -> None:
        self._clave = clave or None
        self._http = http or httpx.Client(timeout=timeout_s, verify=True, follow_redirects=False)
        self._circuito = circuito or CortaCircuitos(nombre="captcha", excepciones=(FallaCaptcha,))
        self._espera_maxima = espera_maxima_s
        self._espera_inicial = espera_inicial_s
        self._intervalo = intervalo_s
        self._dormir = dormir
        self._reloj = reloj

    def resolver(self, tipo_reto: str, sitekey: str, url: str, accion: str | None = None) -> str | None:
        if not self._clave:
            log.warning("captcha sin clave configurada")
            return None
        if tipo_reto not in METODOS or not sitekey or not url:
            log.warning("captcha reto no soportado tipo=%s", tipo_reto if tipo_reto in METODOS else "otro")
            return None
        try:
            return self._circuito.llamar(self._resolver, tipo_reto, sitekey, url, accion)
        except CircuitoAbierto:
            log.warning("captcha circuito abierto")
        except _ErrorCuenta as error:
            self._circuito.abrir()
            log.error("captcha cuenta rechazada codigo=%s", error)
        except FallaCaptcha as falla:
            log.warning("captcha servicio no disponible codigo=%s", falla)
        return None

    def _resolver(self, tipo_reto: str, sitekey: str, url: str, accion: str | None) -> str | None:
        presupuesto = Presupuesto(self._espera_maxima, self._reloj)
        metodo, parametro, fijos = METODOS[tipo_reto]
        envio = {"key": self._clave, "method": metodo, parametro: sitekey, "pageurl": url, "json": 1, **fijos}
        if accion:
            envio["action"] = accion
        estado, valor = self._pedir("POST", URL_ENVIO, envio)
        if estado != 1:
            return self._rechazo(valor)
        identificador = valor
        self._dormir(min(self._espera_inicial, presupuesto.restante()))
        while presupuesto.restante() > 0:
            estado, valor = self._pedir("GET", URL_RESULTADO, {"key": self._clave, "action": "get",
                                                               "id": identificador, "json": 1})
            if estado == 1 and valor:
                return valor
            if valor != _NO_LISTO:
                return self._rechazo(valor)
            self._dormir(min(self._intervalo, presupuesto.restante()))
        log.warning("captcha tiempo agotado")
        return None

    def _pedir(self, metodo: str, url: str, datos: dict) -> tuple[int, str]:
        try:
            if metodo == "POST":
                respuesta = self._http.post(url, data=datos)
            else:
                respuesta = self._http.get(url, params=datos)
            cuerpo = respuesta.json() if respuesta.status_code == 200 else None
        except (httpx.HTTPError, ValueError) as error:
            raise FallaCaptcha(type(error).__name__) from None
        if not isinstance(cuerpo, dict):
            raise FallaCaptcha(f"http_{respuesta.status_code}")
        estado, valor = cuerpo.get("status"), cuerpo.get("request")
        return (estado if isinstance(estado, int) else 0), (valor if isinstance(valor, str) else "")

    def _rechazo(self, valor: str) -> None:
        codigo = valor if _CODIGO.fullmatch(valor or "") else "respuesta_no_reconocida"
        if codigo in _ERRORES_DE_CUENTA:
            raise _ErrorCuenta(codigo)
        log.warning("captcha no resuelto codigo=%s", codigo)
