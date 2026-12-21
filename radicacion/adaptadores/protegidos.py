"""Envoltorios de resiliencia que cumplen los mismos puertos que el adaptador que protegen."""
from __future__ import annotations

import time
from collections.abc import Callable

from radicacion.dominio.modelos import Caso, Desenlace, ResultadoRadicacion, Solicitud
from radicacion.puertos import Embeddings, ProveedorIA, SistemaRadicacion
from radicacion.transversal.resiliencia import (
    CircuitoAbierto,
    CortaCircuitos,
    RadicacionApagada,
    calcular_espera,
    es_falla_transitoria,
    reintentar,
)


class IAProtegida:
    """La generación es idempotente: se reintenta con espera exponencial y se corta si la IA está caída."""

    def __init__(self, ia: ProveedorIA, circuito: CortaCircuitos, intentos: int = 3, espera_base: float = 0.5) -> None:
        self._ia = ia
        self._circuito = circuito
        self._intentos = 1 if getattr(ia, "reintenta", False) else intentos
        self._espera_base = espera_base
        self.nombre = ia.nombre

        if hasattr(ia, "generar_con_herramientas"):
            self.generar_con_herramientas = self._con_herramientas
        if hasattr(ia, "con_semilla"):
            self.con_semilla = self._con_semilla

    def comprobar(self) -> None:
        if self._circuito.estado == CortaCircuitos.ABIERTO:
            raise CircuitoAbierto(f"{self.nombre}: circuito abierto")
        comprobar = getattr(self._ia, "comprobar", None)
        if comprobar is not None:
            comprobar()

    def _con_semilla(self, indice: int) -> IAProtegida:
        """La variante del proveedor (otra semilla) con el mismo circuito y los mismos reintentos."""
        return IAProtegida(self._ia.con_semilla(indice), self._circuito, self._intentos, self._espera_base)

    def generar(self, instrucciones_sistema: str, contenido_usuario: str) -> str:
        return self._circuito.llamar(
            reintentar, lambda: self._ia.generar(instrucciones_sistema, contenido_usuario),
            intentos=self._intentos, espera_base=self._espera_base)

    def _con_herramientas(self, instrucciones_sistema: str, contenido_usuario: str, herramientas) -> str:
        return self._circuito.llamar(
            reintentar, lambda: self._ia.generar_con_herramientas(instrucciones_sistema, contenido_usuario, herramientas),
            intentos=self._intentos, espera_base=self._espera_base)


class EmbeddingsProtegidos:
    def __init__(self, embeddings: Embeddings, intentos: int = 3, espera_base: float = 0.5, *,
                 dormir: Callable[[float], None] = time.sleep) -> None:
        if intentos < 1:
            raise ValueError("intentos debe ser >= 1")
        self._embeddings = embeddings
        self._intentos = intentos
        self._espera_base = espera_base
        self._dormir = dormir
        self.modelo = embeddings.modelo
        self.dimension = embeddings.dimension

    def vectorizar(self, textos: list[str]) -> list[list[float]]:
        for intento in range(self._intentos):
            try:
                return self._embeddings.vectorizar(textos)
            except Exception as error:
                if intento == self._intentos - 1 or not es_falla_transitoria(error):
                    raise
                self._dormir(calcular_espera(intento, self._espera_base, 30.0))
        raise AssertionError("inalcanzable")


class RadicacionProtegida:
    """Sin reintentos: una radicación que respondió con error pudo haber quedado creada en el sistema externo."""

    def __init__(self, sgdea: SistemaRadicacion, circuito: CortaCircuitos) -> None:
        self._sgdea = sgdea
        self._circuito = circuito

    def radicar(self, caso: Caso, solicitud: Solicitud) -> ResultadoRadicacion:
        try:
            return self._circuito.llamar(self._radicar, caso, solicitud)
        except _Fallida as fallida:
            if fallida.resultado.desenlace == Desenlace.ERROR_CONFIGURACION:
                self._circuito.abrir()
            return fallida.resultado

    def _radicar(self, caso: Caso, solicitud: Solicitud) -> ResultadoRadicacion:
        resultado = self._sgdea.radicar(caso, solicitud)
        if resultado.desenlace in (Desenlace.APLAZADO, Desenlace.ERROR_CONFIGURACION):
            raise _Fallida(resultado)
        return resultado


class RadicacionConInterruptor:

    def __init__(self, sgdea: SistemaRadicacion, activo: Callable[[], bool]) -> None:
        self._sgdea = sgdea
        self._activo = activo

    def radicar(self, caso: Caso, solicitud: Solicitud) -> ResultadoRadicacion:
        previo = caso.radicacion
        en_marcha = previo is not None and ((previo.exitoso and previo.numero_radicado) or
                                            previo.desenlace == Desenlace.POR_VERIFICAR)
        if not en_marcha and not self._activo():
            raise RadicacionApagada("radicar_activo")
        return self._sgdea.radicar(caso, solicitud)


class _Fallida(Exception):
    """Resultado que el corta-circuitos debe contar como falla."""

    def __init__(self, resultado: ResultadoRadicacion) -> None:
        super().__init__(resultado.desenlace.value if resultado.desenlace else "")
        self.resultado = resultado
