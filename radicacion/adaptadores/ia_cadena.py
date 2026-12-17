"""Varios proveedores de IA en orden: si uno falla o no entrega un JSON utilizable, responde el siguiente."""
from __future__ import annotations

import logging
from collections.abc import Callable, Sequence

from radicacion.p2_analisis.sugerencia import extraer_respuesta
from radicacion.puertos import ProveedorIA, RespuestaIAInutil
from radicacion.transversal import avance
from radicacion.transversal.resiliencia import causa_de_falla

log = logging.getLogger(__name__)


class IACadena:
    def __init__(self, proveedores: Sequence[ProveedorIA]) -> None:
        if not proveedores:
            raise ValueError("la cadena exige al menos un proveedor")
        self._proveedores = tuple(proveedores)
        self.nombre = ",".join(p.nombre for p in proveedores)

    def generar(self, instrucciones_sistema: str, contenido_usuario: str) -> str:
        return self._primera(lambda ia: ia.generar(instrucciones_sistema, contenido_usuario))

    def generar_con_herramientas(self, instrucciones_sistema: str, contenido_usuario: str, herramientas) -> str:
        return self._primera(
            lambda ia: ia.generar_con_herramientas(instrucciones_sistema, contenido_usuario, herramientas))

    def con_semilla(self, indice: int) -> IACadena:
        return IACadena([p.con_semilla(indice) for p in self._proveedores])

    def _primera(self, pedir: Callable[[ProveedorIA], str]) -> str:
        for posicion, ia in enumerate(self._proveedores, 1):
            try:
                texto = pedir(ia)
                if extraer_respuesta(texto) is None:
                    raise RespuestaIAInutil(f"{ia.nombre}: respuesta sin JSON")
                return texto
            except Exception as error:
                causa = causa_de_falla(error)
                log.warning("IA sin respuesta proveedor=%s causa=%s error=%s", ia.nombre, causa, type(error).__name__)
                if posicion == len(self._proveedores):
                    raise
                avance.emitir("ia_respaldo", causa=causa)
        raise AssertionError("inalcanzable")
