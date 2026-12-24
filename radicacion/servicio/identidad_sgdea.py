"""Identidad y permisos de la persona: los decide ms-auth con el token de sesión del SGDEA."""
from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from concurrent.futures import Future
from http.cookiejar import CookieJar, DefaultCookiePolicy

import httpx

RUTA = "/api/v1/autorizacion/me/autoridades"
PREFIJO = "radicacionasistida."
SISTEMA = "sgdea"
# Una sesión cerrada deja de servir en estos segundos más los 5 que tarda ms-auth en notarla.
CACHE_S, RECIENTE_S = 15, 5
MAX_ENTRADAS, MAX_TOKEN, CONSULTAS_A_LA_VEZ = 2000, 6144, 10
FALLAS_SEGUIDAS, PAUSA_S = 3, 2


class TokenNoValido(Exception):
    pass


class TokenDescartado(TokenNoValido):
    """Se rechaza sin preguntarle a ms-auth."""


class MsAuthNoDisponible(Exception):
    pass


class MsAuthCaido(MsAuthNoDisponible):
    """La falla es de ms-auth, no de la petición ni de la espera propia."""


class MsAuthEnPausa(MsAuthNoDisponible):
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
        self._http = httpx.Client(base_url=base_url, timeout=httpx.Timeout(3, connect=2, pool=1), trust_env=False,
                                  cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])), transport=transporte,
                                  limits=httpx.Limits(max_connections=CONSULTAS_A_LA_VEZ))
        self._cache: dict[str, tuple[float, float, Identidad]] = {}
        self._en_curso: dict[str, Future[Identidad]] = {}
        # Aparte las sesiones ya comprobadas: los tokens de un desconocido no las pueden dejar en pausa.
        self._fallas, self._pausa_hasta = {True: 0, False: 0}, {True: 0.0, False: 0.0}
        self._turno = threading.Lock()

    def _recordada(self, huella: str, maximo_s: float) -> Identidad | None:
        comprobada, vence, quien = self._cache.get(huella, (0.0, 0.0, None))
        ahora = time.monotonic()
        return quien if ahora < vence and ahora - comprobada < maximo_s else None

    def conocida(self, token: str) -> bool:
        """Ya se comprobó alguna vez, aunque toque preguntar de nuevo."""
        with self._turno:
            return _huella(token) in self._cache

    def de(self, token: str, maximo_s: float = CACHE_S) -> Identidad:
        if se_descarta(token):
            raise TokenDescartado
        huella = _huella(token)
        with self._turno:
            if (quien := self._recordada(huella, maximo_s)) is not None:
                return quien
            # Las peticiones simultáneas de una misma sesión esperan una sola consulta.
            if (consulta := self._en_curso.get(huella)) is None:
                if time.monotonic() < self._pausa_hasta[huella in self._cache]:
                    raise MsAuthEnPausa("en pausa")
                propia = self._en_curso[huella] = Future()
        if consulta is not None:
            return consulta.result()
        try:
            quien = self._consultar(token)
        except BaseException as error:
            self._anotar(huella, error)
            propia.set_exception(error)
            raise
        self._anotar(huella, quien, _vence_en(token))
        propia.set_result(quien)
        return quien

    def _anotar(self, huella: str, resultado: Identidad | BaseException, vence_en: float = 0.0) -> None:
        with self._turno:
            del self._en_curso[huella]
            ahora = time.monotonic()
            if isinstance(resultado, MsAuthNoDisponible):
                if isinstance(resultado, MsAuthCaido):
                    conocida = huella in self._cache
                    self._fallas[conocida] += 1
                    if self._fallas[conocida] >= FALLAS_SEGUIDAS:
                        self._pausa_hasta[conocida] = ahora + PAUSA_S
                return
            self._cache.pop(huella, None)
            if isinstance(resultado, Identidad):
                self._fallas = {True: 0, False: 0}
                if len(self._cache) >= MAX_ENTRADAS:
                    del self._cache[next(iter(self._cache))]
                self._cache[huella] = (ahora, ahora + vence_en, resultado)

    def _consultar(self, token: str) -> Identidad:
        try:
            r = self._http.get(RUTA, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
            if r.status_code in (400, 401, 431):
                raise TokenNoValido
            if r.status_code == 429 or r.status_code >= 500:
                raise MsAuthCaido(f"HTTP {r.status_code}")
            if r.status_code != 200:
                raise MsAuthNoDisponible(f"HTTP {r.status_code}")
            datos = r.json()
            persona = datos["username"]
            permisos = frozenset(a.removeprefix(PREFIJO) for a in datos["autoridades"] if a.startswith(PREFIJO))
        except httpx.TransportError as error:
            propia = isinstance(error, httpx.PoolTimeout)
            raise (MsAuthNoDisponible if propia else MsAuthCaido)(type(error).__name__) from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise MsAuthNoDisponible(type(error).__name__) from None
        if not persona or not isinstance(persona, str):
            raise TokenNoValido
        return Identidad(persona, permisos)
