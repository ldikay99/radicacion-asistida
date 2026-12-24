"""Identidad y permisos de la persona: los decide ms-auth con el token de sesión del SGDEA."""
from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from http.cookiejar import CookieJar, DefaultCookiePolicy

import httpx

RUTA = "/api/v1/autorizacion/me/autoridades"
PREFIJO = "radicacionasistida."
SISTEMA = "sgdea"
CACHE_S, MAX_ENTRADAS, MAX_TOKEN, CONSULTAS_A_LA_VEZ = 60, 2000, 8192, 20


class TokenNoValido(Exception):
    pass


class TokenDescartado(TokenNoValido):
    """Se rechaza sin preguntarle a ms-auth."""


class MsAuthNoDisponible(Exception):
    pass


class Identidad(str):
    """Vale `sgdea/<persona>` donde una clave vale el nombre del sistema: los cupos van por persona."""
    persona: str
    permisos: frozenset[str]

    def __new__(cls, persona: str, permisos: frozenset[str]) -> Identidad:
        nueva = super().__new__(cls, f"{SISTEMA}/{persona}")
        nueva.persona, nueva.permisos = persona, permisos
        return nueva


def actor_de(quien: str, persona: str) -> str:
    return str(quien) if isinstance(quien, Identidad) else f"{quien}/{persona}"


def _datos(parte: str) -> dict:
    try:
        datos = json.loads(base64.b64decode(parte + "=" * (-len(parte) % 4), altchars=b"-_", validate=True))
    except (ValueError, RecursionError):
        return {}
    return datos if isinstance(datos, dict) else {}


def se_descarta(token: str) -> bool:
    return len(token) > MAX_TOKEN or not token.isascii() or _vence_en(token) <= 0


def _huella(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def es_token(credencial: str) -> bool:
    """Tiene forma de JWT, no dice si es válido: lo demás se trata como una clave."""
    partes = credencial.split(".")
    return len(partes) == 3 and all(partes) and "alg" in _datos(partes[0]) and bool(_datos(partes[1]))


def _vence_en(token: str) -> float:
    # Solo sirve para negar o acortar la caché: el token lo valida ms-auth.
    try:
        return float(_datos(token.split(".")[1])["exp"]) - time.time()
    except (ValueError, KeyError, TypeError, IndexError, OverflowError):
        return 0.0


class IdentidadSgdea:
    def __init__(self, base_url: str, transporte: httpx.BaseTransport | None = None) -> None:
        # Sin cookies: el cliente es de todos y a cada persona la identifica solo su token.
        self._http = httpx.Client(base_url=base_url, timeout=httpx.Timeout(5, connect=2), trust_env=False,
                                  cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])), transport=transporte,
                                  limits=httpx.Limits(max_connections=CONSULTAS_A_LA_VEZ))
        self._cache: dict[str, tuple[float, Identidad]] = {}
        self._turno = threading.Lock()

    def recordada(self, token: str) -> Identidad | None:
        with self._turno:
            guardada = self._cache.get(_huella(token))
        return guardada[1] if guardada and guardada[0] > time.monotonic() else None

    def conocida(self, token: str) -> bool:
        """Ya se comprobó alguna vez, aunque toque preguntar de nuevo."""
        with self._turno:
            return _huella(token) in self._cache

    def de(self, token: str) -> Identidad:
        if (quien := self.recordada(token)) is not None:
            return quien
        if se_descarta(token):
            raise TokenDescartado
        try:
            quien = self._consultar(token)
        except TokenNoValido:
            with self._turno:
                self._cache.pop(_huella(token), None)
            raise
        dura = min(CACHE_S, _vence_en(token))
        if dura > 0:
            with self._turno:
                if len(self._cache) >= MAX_ENTRADAS:
                    self._cache.clear()
                self._cache[_huella(token)] = (time.monotonic() + dura, quien)
        return quien

    def _consultar(self, token: str) -> Identidad:
        try:
            r = self._http.get(RUTA, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
            if r.status_code == 401:
                raise TokenNoValido
            if r.status_code != 200:
                raise MsAuthNoDisponible(f"HTTP {r.status_code}")
            datos = r.json()
            persona = datos["username"]
            permisos = frozenset(a.removeprefix(PREFIJO) for a in datos["autoridades"] if a.startswith(PREFIJO))
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise MsAuthNoDisponible(type(error).__name__) from None
        if not persona or not isinstance(persona, str):
            raise TokenNoValido
        return Identidad(persona, permisos)
