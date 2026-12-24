"""Identidad y permisos de la persona: los decide ms-auth con el token de sesión del SGDEA."""
from __future__ import annotations

import base64
import hashlib
import json
import threading
import time

import httpx

RUTA = "/api/v1/autorizacion/me/autoridades"
PREFIJO = "radicacionasistida."
SISTEMA = "sgdea"
CACHE_S, MAX_ENTRADAS, MAX_TOKEN = 60, 2000, 8192


class TokenNoValido(Exception):
    pass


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


def es_token(credencial: str) -> bool:
    """Tiene forma de JWT, no dice si es válido: lo demás se trata como una clave."""
    partes = credencial.split(".")
    return len(partes) == 3 and all(partes) and "alg" in _datos(partes[0]) and bool(_datos(partes[1]))


def _vence_en(token: str) -> float:
    # Solo acorta la caché: el token lo valida ms-auth.
    try:
        return float(_datos(token.split(".")[1])["exp"]) - time.time()
    except (ValueError, KeyError, TypeError, IndexError, OverflowError):
        return 0.0


class IdentidadSgdea:
    def __init__(self, base_url: str, http: httpx.Client | None = None) -> None:
        self._http = http or httpx.Client(base_url=base_url, timeout=httpx.Timeout(5, connect=2), trust_env=False)
        self._cache: dict[str, tuple[float, Identidad]] = {}
        self._turno = threading.Lock()

    def de(self, token: str) -> Identidad:
        if len(token) > MAX_TOKEN or not token.isascii():
            raise TokenNoValido
        huella = hashlib.sha256(token.encode()).hexdigest()
        with self._turno:
            guardada = self._cache.get(huella)
        if guardada and guardada[0] > time.monotonic():
            return guardada[1]
        quien = self._consultar(token)
        dura = min(CACHE_S, _vence_en(token))
        if dura > 0:
            with self._turno:
                if len(self._cache) >= MAX_ENTRADAS:
                    self._cache.clear()
                self._cache[huella] = (time.monotonic() + dura, quien)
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
