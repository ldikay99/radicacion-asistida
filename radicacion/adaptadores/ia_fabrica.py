"""Construye la IA según `RAD_PROVEEDOR_IA`: un proveedor, o varios en orden de respaldo."""
from __future__ import annotations

from collections.abc import Callable

from radicacion.adaptadores.ia_cadena import IACadena
from radicacion.adaptadores.protegidos import IAProtegida
from radicacion.config import Config
from radicacion.puertos import ProveedorIA
from radicacion.transversal.resiliencia import CortaCircuitos

INTENTOS_IA = 4


def construir_ia(cfg: Config, envolver: Callable[[ProveedorIA], ProveedorIA] = lambda ia: ia) -> ProveedorIA:
    """La IA configurada, con su corta-circuitos. `envolver` se aplica a cada proveedor antes de protegerlo."""
    cfg.exigir_ia()
    ias = [_protegida(cfg, envolver(proveedor(cfg, nombre)), nombre) for nombre in cfg.cadena_ia]
    return ias[0] if len(ias) == 1 else IACadena(ias)


def _protegida(cfg: Config, ia: ProveedorIA, nombre: str) -> IAProtegida:
    circuito = CortaCircuitos(cfg.fallas_para_abrir_circuito, cfg.segundos_reapertura_circuito,
                              nombre="ia" if nombre == cfg.cadena_ia[0] else f"ia_{nombre}")
    return IAProtegida(ia, circuito, intentos=INTENTOS_IA)


def proveedor(cfg: Config, nombre: str) -> ProveedorIA:
    if nombre == "simulado":
        from radicacion.adaptadores.ia_simulada import IASimulada
        return IASimulada(cfg.dir_catalogos)
    if nombre == "openai":
        from radicacion.adaptadores.ia_openai import IAOpenAI
        return IAOpenAI(cfg.modelo_openai, cfg.clave_openai, cfg.timeout_ia_respaldo_s, intentos=INTENTOS_IA)
    if nombre == "anthropic":
        from radicacion.adaptadores.ia_anthropic import IAAnthropic
        return IAAnthropic(cfg.modelo_anthropic, cfg.clave_anthropic, cfg.timeout_ia_respaldo_s, intentos=INTENTOS_IA)
    from radicacion.adaptadores.ia_gemini import IAGemini
    return IAGemini(modelo=cfg.modelo_ia, proyecto=cfg.proyecto_gcp, region=cfg.region_gcp, timeout_s=cfg.timeout_ia_s,
                    clave_api=None if nombre == "vertex" else cfg.clave_gemini, intentos=INTENTOS_IA)
