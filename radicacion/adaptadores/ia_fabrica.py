from __future__ import annotations

from collections.abc import Callable

from radicacion.adaptadores.protegidos import IAProtegida
from radicacion.config import IA_SIMULADA, Config
from radicacion.puertos import ProveedorIA
from radicacion.transversal.resiliencia import CortaCircuitos

INTENTOS_IA = 4


def construir_ia(cfg: Config, envolver: Callable[[ProveedorIA], ProveedorIA] = lambda ia: ia) -> ProveedorIA:
    cfg.exigir_ia()
    circuito = CortaCircuitos(cfg.fallas_para_abrir_circuito, cfg.segundos_reapertura_circuito, nombre="ia")
    return IAProtegida(envolver(proveedor(cfg)), circuito, intentos=INTENTOS_IA)


def proveedor(cfg: Config) -> ProveedorIA:
    if cfg.proveedor_ia == IA_SIMULADA:
        from radicacion.adaptadores.ia_simulada import IASimulada
        return IASimulada(cfg.dir_catalogos)
    from radicacion.adaptadores.ia_gemini import IAGemini
    return IAGemini(modelo=cfg.modelo_ia, proyecto=cfg.proyecto_gcp, region=cfg.ubicacion_de_ia,
                    timeout_s=cfg.timeout_ia_s, intentos=INTENTOS_IA)
